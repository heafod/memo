"""租户开通（纯数据操作，不建库、不跑 Alembic）。

事务口径（spec v3.3 §三.7 / AC-9）：

- 控制库 tenant（先 provisioning）、tenant_role、tenant_setting、tenant_membership
  各自独立事务；
- 主库 user / member 在单事务内完成；
- 主库成功后写 membership 并把 tenant 置 active；
- 任一步失败不进入 active，保持 provisioning 可补偿/重试；
- Owner 必须是平台管理员指定的已有账号（不创建账号）。
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any, cast

from sqlalchemy import update
from sqlalchemy.engine import CursorResult
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, col, select

from app.control.bootstrap import SENTINEL_PASSWORD_HASH
from app.control.db import control_engine
from app.core.db import engine as business_engine
from app.models import Member, User
from app.tenancy import DEFAULT_RETENTION_DAYS, bypass_tenant
from app.tenancy.constants import BUILTIN_ROLES

from .models import PlatformUser, Tenant, TenantMembership, TenantRole, TenantSetting

logger = logging.getLogger(__name__)

_SLUG_RE = re.compile(r"^[a-z0-9][a-z0-9-]{1,62}[a-z0-9]$")

# 开通第一步（tenant 行已提交、角色/设置/主库行尚未完成）的崩溃窗口：
# 超过该时长仍停在 tenant_row 视为可续跑/可清理，避免永久 409。
PROVISIONING_STALE_SECONDS = 300
FAILURE_STEPS = frozenset({"control_or_business", "unexpected"})


class TenantProvisionError(Exception):
    """开通失败（可重试）；``status_code`` 供 API 映射。"""

    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


def _now() -> datetime:
    return datetime.now(UTC)


def _get_tenant_by_slug(session: Session, slug: str) -> Tenant | None:
    return session.exec(select(Tenant).where(Tenant.slug == slug)).first()


def _start_tenant(slug: str, name: str, retention_days: int) -> Tenant:
    with Session(control_engine) as session:
        existing = _get_tenant_by_slug(session, slug)
        if existing is not None:
            session.expunge(existing)
            return existing
        tenant = Tenant(
            id=uuid.uuid4(),
            slug=slug,
            name=name,
            status="provisioning",
            current_step="tenant_row",
            retention_days=retention_days,
        )
        session.add(tenant)
        try:
            session.commit()
        except IntegrityError as exc:
            raise TenantProvisionError(f"租户标识已存在：{slug}") from exc
        session.refresh(tenant)
        session.expunge(tenant)
        return tenant


def _seed_roles(tenant_id: uuid.UUID) -> None:
    """tenant_role 独立事务；已存在行保持不动。"""
    with Session(control_engine) as session:
        for role in BUILTIN_ROLES:
            if session.get(TenantRole, (tenant_id, role)) is None:
                session.add(TenantRole(tenant_id=tenant_id, role=role))
        session.commit()


def _seed_workspace(tenant: Tenant, workspace_url: str | None) -> None:
    """tenant_setting key='workspace' 独立事务；已存在不覆盖。"""
    from app.core.config import settings

    with Session(control_engine) as session:
        if session.get(TenantSetting, (tenant.id, "workspace")) is not None:
            return
        session.add(
            TenantSetting(
                tenant_id=tenant.id,
                key="workspace",
                value={
                    "name": tenant.name,
                    "url": workspace_url or settings.FRONTEND_HOST,
                    "color": "#3B82C4",
                },
            )
        )
        session.commit()


def _platform_owner(username: str) -> PlatformUser:
    with Session(control_engine) as session:
        owner = session.exec(
            select(PlatformUser).where(PlatformUser.username == username)
        ).first()
        if owner is None or owner.status != "active":
            raise TenantProvisionError(
                f"Owner 账号不存在或已停用：{username}", status_code=422
            )
        session.expunge(owner)
        return owner


def _business_rows(tenant_id: uuid.UUID, owner: PlatformUser) -> tuple[User, Member]:
    """主库 user / member 单事务；member 或 membership 已存在时幂等复用。"""
    with Session(business_engine) as session:
        user = session.get(User, owner.id)
        if user is None:
            user = User(
                id=owner.id,
                username=owner.username,
                hashed_password=SENTINEL_PASSWORD_HASH,
            )
            session.add(user)
            session.flush()
        member = session.exec(
            select(Member).where(
                Member.tenant_id == tenant_id, Member.email == owner.username
            )
        ).first()
        if member is None:
            member = Member(
                tenant_id=tenant_id,
                name=owner.username,
                email=owner.username,
                role="Owner",
            )
            session.add(member)
            session.flush()
        session.commit()
        session.refresh(user)
        session.refresh(member)
        session.expunge(user)
        session.expunge(member)
        return user, member


def _attach_membership(
    tenant_id: uuid.UUID, user_id: uuid.UUID, member_id: uuid.UUID
) -> None:
    """串行化写入控制库 membership；唯一冲突视为并发重复开通。"""
    with Session(control_engine) as session:
        existing = session.get(TenantMembership, (user_id, tenant_id))
        if existing is not None:
            return
        session.add(
            TenantMembership(
                user_id=user_id,
                tenant_id=tenant_id,
                member_id=member_id,
                role="Owner",
                status="active",
            )
        )
        try:
            session.commit()
        except IntegrityError as exc:
            raise TenantProvisionError("该账号已属于此租户") from exc


def _activate(tenant_id: uuid.UUID) -> Tenant:
    with Session(control_engine) as session:
        tenant = session.get(Tenant, tenant_id)
        if tenant is None:
            raise TenantProvisionError("租户记录不存在")
        tenant.status = "active"
        tenant.current_step = None
        tenant.updated_at = _now()
        session.add(tenant)
        session.commit()
        session.refresh(tenant)
        session.expunge(tenant)
        return tenant


def _mark_failure(tenant_id: uuid.UUID, step: str) -> None:
    try:
        with Session(control_engine) as session:
            tenant = session.get(Tenant, tenant_id)
            if tenant is not None and tenant.status == "provisioning":
                tenant.current_step = step
                tenant.updated_at = _now()
                session.add(tenant)
                session.commit()
    except Exception:  # 失败标记不掩盖原始错误
        logger.exception("开通失败状态写入失败：%s", tenant_id)


def is_resumable(tenant: Tenant, *, now: datetime | None = None) -> bool:
    """失败标记或超时的 ``tenant_row`` 可续跑/清理；进行中的开通仍返回 409。"""
    if tenant.status != "provisioning":
        return False
    if tenant.current_step in FAILURE_STEPS:
        return True
    if tenant.current_step != "tenant_row":
        return False
    reference = tenant.updated_at or tenant.created_at
    return (now or _now()) - reference >= timedelta(seconds=PROVISIONING_STALE_SECONDS)


def _claim_resume(tenant: Tenant) -> None:
    """条件 UPDATE 抢占续跑：快照的 ``updated_at`` 必须未被他人改写。"""
    with Session(control_engine) as session:
        result = cast(
            CursorResult[Any],
            session.connection().execute(
                update(Tenant)
                .where(
                    col(Tenant.id) == tenant.id,
                    col(Tenant.status) == "provisioning",
                    col(Tenant.current_step) == tenant.current_step,
                    col(Tenant.updated_at) == tenant.updated_at,
                )
                .values(current_step="tenant_row", updated_at=_now())
                .execution_options(synchronize_session=False)
            ),
        )
        if result.rowcount != 1:
            session.rollback()
            raise TenantProvisionError("租户开通状态已变化，请重试")
        session.commit()


def provision_tenant(
    *,
    slug: str,
    name: str,
    owner_username: str,
    retention_days: int = DEFAULT_RETENTION_DAYS,
    workspace_url: str | None = None,
    operator: str = "system",
    request_id: str | None = None,
) -> Tenant:
    """开通租户；重复 slug / 非法 Owner 抛 ``TenantProvisionError``。"""
    slug = slug.strip().lower()
    if not _SLUG_RE.fullmatch(slug):
        raise TenantProvisionError(
            "租户标识须为 2–64 位小写字母、数字或连字符", status_code=422
        )
    if name.strip() == "":
        raise TenantProvisionError("租户名称不能为空", status_code=422)
    if retention_days <= 0:
        raise TenantProvisionError("保留天数必须为正整数", status_code=422)

    owner = _platform_owner(owner_username)
    existing = None
    with Session(control_engine) as session:
        existing = _get_tenant_by_slug(session, slug)
        if existing is not None:
            session.expunge(existing)
    resumable = existing is not None and is_resumable(existing)
    if existing is not None and not resumable:
        raise TenantProvisionError(f"租户标识已存在或开通进行中：{slug}")
    if existing is not None:
        _claim_resume(existing)

    tenant = _start_tenant(slug, name.strip(), retention_days)
    try:
        _seed_roles(tenant.id)
        _seed_workspace(tenant, workspace_url)
        with bypass_tenant(
            None,
            operator=operator,
            reason="tenant provisioning",
            action=f"provision:{tenant.slug}",
            request_id=request_id,
            tenant_id=tenant.id,
        ):
            user, member = _business_rows(tenant.id, owner)
        _attach_membership(tenant.id, user.id, member.id)
        return _activate(tenant.id)
    except TenantProvisionError:
        _mark_failure(tenant.id, "control_or_business")
        raise
    except Exception as exc:
        _mark_failure(tenant.id, "unexpected")
        logger.exception("租户开通失败：%s", slug)
        raise TenantProvisionError(f"租户开通失败：{exc}", status_code=500) from exc


def tenant_public_dict(tenant: Tenant) -> dict[str, Any]:
    """开通/生命周期响应的显式字段（不复用业务序列化器）。"""
    return {
        "id": str(tenant.id),
        "slug": tenant.slug,
        "name": tenant.name,
        "status": tenant.status,
        "current_step": tenant.current_step,
        "retention_days": tenant.retention_days,
        "created_at": tenant.created_at.isoformat(),
    }
