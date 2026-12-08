"""强制租户作用域：TenantSession、自动 tenant_id 填充与 bypass 审计。

- SELECT/UPDATE/DELETE（ORM）自动追加 ``tenant_id = 当前租户`` 条件；
- ``session.get`` 包装：跨租户主键返回 None；
- 新增对象自动填 tenant_id，显式覆盖或修改已存在行的 tenant_id 抛
  ``TenantScopeError``（API 统一映射 422）；
- 每次 bypass 写 ``tenant_bypass_audit``（操作者/租户/原因/操作/请求 id/时间）。
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import Generator
from contextlib import contextmanager
from typing import Any

from sqlalchemy import event, inspect
from sqlalchemy.orm import Session as SASession
from sqlalchemy.orm import with_loader_criteria
from sqlmodel import Session, select

from app.models import (
    Activity,
    Comment,
    Event,
    File,
    Member,
    Notif,
    Preference,
    Project,
    ProjectCreationIntent,
    ProjectMemberLink,
    SavedView,
    Subtask,
    Task,
    TaskDepLink,
    TaskSubtaskLink,
    Team,
)
from app.tenancy.constants import TENANT_TABLE_NAMES

logger = logging.getLogger(__name__)

TENANT_MODELS: tuple[type[Any], ...] = (
    Team,
    Member,
    Project,
    Task,
    Subtask,
    Comment,
    Activity,
    Notif,
    File,
    Event,
    SavedView,
    Preference,
    ProjectMemberLink,
    TaskDepLink,
    TaskSubtaskLink,
    ProjectCreationIntent,
)
_TENANT_MODEL_SET = frozenset(TENANT_MODELS)


class TenantScopeError(Exception):
    """调用方试图越出租户作用域（写入/修改 tenant_id）。"""


def _write_bypass_audit(
    *,
    operator: str,
    tenant_id: uuid.UUID | None,
    reason: str,
    action: str,
    request_id: str | None,
) -> None:
    from app.control.db import control_engine
    from app.control.models import TenantBypassAudit

    try:
        with Session(control_engine) as session:
            session.add(
                TenantBypassAudit(
                    operator=operator,
                    tenant_id=tenant_id,
                    reason=reason,
                    action=action,
                    request_id=request_id,
                )
            )
            session.commit()
    except Exception:  # 审计不可用不应改变业务结果，但必须留日志
        logger.exception("租户 bypass 审计写入失败：%s / %s", operator, action)


class TenantSession(Session):
    """绑定单一 tenant_id 的 SQLModel Session。"""

    def __init__(
        self,
        bind: Any = None,
        *,
        tenant_id: uuid.UUID,
        operator: str | None = None,
        request_id: str | None = None,
        **kwargs: Any,
    ) -> None:
        super().__init__(bind=bind, **kwargs)
        self.tenant_id = tenant_id
        self.operator = operator or "system"
        self.request_id = request_id
        self._bypass_stack: list[str] = []

    # --- 查询作用域 -------------------------------------------------
    # 作用域注入在模块级 do_orm_execute 事件中完成（见 _do_orm_execute）。

    def get(self, entity: Any, ident: Any, *args: Any, **kwargs: Any) -> Any:
        if entity not in _TENANT_MODEL_SET or args or ident is None:
            return super().get(entity, ident, *args, **kwargs)
        pk_columns = inspect(entity).primary_key
        values = ident if isinstance(ident, tuple) else (ident,)
        if len(values) == len(pk_columns) - 1:
            values = (self.tenant_id, *values)
        elif len(values) != len(pk_columns):
            return super().get(entity, ident, *args, **kwargs)
        if len(pk_columns) > 1 and pk_columns[0].key == "tenant_id":
            if values[0] != self.tenant_id:
                return None
        statement = select(entity).where(
            *[column == value for column, value in zip(pk_columns, values, strict=True)]
        )
        if kwargs.get("with_for_update"):
            statement = statement.with_for_update()
        if kwargs.get("populate_existing"):
            statement = statement.execution_options(populate_existing=True)
        options = kwargs.get("options")
        if options:
            statement = statement.options(*options)
        obj = self.exec(statement).first()
        if obj is not None and getattr(obj, "tenant_id", None) != self.tenant_id:
            return None
        return obj

    # --- bypass -----------------------------------------------------
    @contextmanager
    def bypass(
        self, *, reason: str, action: str, operator: str | None = None
    ) -> Generator[None]:
        self._bypass_stack.append(reason)
        _write_bypass_audit(
            operator=operator or self.operator,
            tenant_id=self.tenant_id,
            reason=reason,
            action=action,
            request_id=self.request_id,
        )
        try:
            yield
        finally:
            self._bypass_stack.pop()


@contextmanager
def bypass_tenant(
    session: TenantSession | None,
    *,
    operator: str,
    reason: str,
    action: str,
    request_id: str | None = None,
    tenant_id: uuid.UUID | None = None,
) -> Generator[None]:
    """显式绕过租户作用域并审计；仅白名单调用点允许。"""
    _write_bypass_audit(
        operator=operator,
        tenant_id=tenant_id or (session.tenant_id if session else None),
        reason=reason,
        action=action,
        request_id=request_id,
    )
    if session is None:
        yield
        return
    session._bypass_stack.append(reason)
    try:
        yield
    finally:
        session._bypass_stack.pop()


def _before_flush(session: SASession, _flush_context: Any, _instances: Any) -> None:
    if not isinstance(session, TenantSession):
        return
    tid = session.tenant_id
    for obj in tuple(session.new):
        if type(obj) not in _TENANT_MODEL_SET:
            continue
        current = getattr(obj, "tenant_id", None)
        if current is None:
            obj.tenant_id = tid
        elif current != tid:
            raise TenantScopeError("不允许写入其他租户的数据")
    for obj in tuple(session.dirty):
        if type(obj) not in _TENANT_MODEL_SET:
            continue
        history = inspect(obj).attrs.tenant_id.history
        if history.has_changes():
            if history.deleted and history.added:
                raise TenantScopeError("不允许修改 tenant_id")
            if not history.deleted and history.added:
                raise TenantScopeError("不允许修改 tenant_id")
    for obj in tuple(session.deleted):
        if type(obj) not in _TENANT_MODEL_SET:
            continue
        if getattr(obj, "tenant_id", None) != tid:
            raise TenantScopeError("不允许删除其他租户的数据")


def _do_orm_execute(state: Any) -> None:
    session = state.session
    if not isinstance(session, TenantSession) or session._bypass_stack:
        return
    if not (state.is_select or state.is_update or state.is_delete):
        return
    tid = session.tenant_id

    def _tenant_criteria(cls: Any) -> Any:
        return cls.tenant_id == tid

    statement = state.statement
    if state.is_update:
        values = getattr(statement, "_values", None) or {}
        for key, value in values.items():
            name = getattr(key, "key", getattr(key, "name", key))
            if name == "tenant_id" and (
                not isinstance(value, uuid.UUID) or value != tid
            ):
                raise TenantScopeError("不允许修改 tenant_id")
    if state.is_update or state.is_delete:
        target = getattr(statement, "table", None)
        if target is None:
            target = getattr(statement, "from_table", None)
        if (
            target is not None
            and target.name in TENANT_TABLE_NAMES
            and "tenant_id" in target.c
        ):
            statement = statement.where(target.c.tenant_id == tid)
    for model in TENANT_MODELS:
        statement = statement.options(
            with_loader_criteria(model, _tenant_criteria, include_aliases=True)
        )
    state.statement = statement


event.listen(TenantSession, "do_orm_execute", _do_orm_execute)

event.listen(TenantSession, "before_flush", _before_flush)
