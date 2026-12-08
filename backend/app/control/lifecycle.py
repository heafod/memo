"""租户生命周期：provisioning/active/disabled/deleted/purged 与 purge/对账。

- 停用/恢复：平台 API 可用；状态跳转用条件 UPDATE 串行化，冲突返回 409；
- 删除/purge：仅运维 CLI + 双人复核（operator != reviewer），操作流水留痕；
- deleted 30 天内可恢复至删除前状态；
- purge：先逻辑导出（含每表行数/manifest），主库单事务 child→parent，
  控制库 membership/role/setting 各自事务，最后标 purged；崩溃只允许空租户；
- default（slug 或稳定 UUID）不可停用/删除/purge。
"""

from __future__ import annotations

import json
import logging
import uuid
from datetime import UTC, datetime, timedelta
from pathlib import Path
from typing import Any, cast

from sqlalchemy import delete as sa_delete
from sqlalchemy import text, update
from sqlalchemy.engine import CursorResult
from sqlmodel import Session, col, select

from app.control.db import control_engine
from app.core.db import engine as business_engine
from app.models import Member, User
from app.tenancy.constants import DEFAULT_TENANT_ID, DEFAULT_TENANT_SLUG

from .models import (
    OperationLedger,
    Tenant,
    TenantMembership,
    TenantRole,
    TenantSetting,
)
from .provisioning import is_resumable

logger = logging.getLogger(__name__)

TENANT_DELETE_ORDER = (
    "task_subtask_link",
    "task_dep_link",
    "project_member_link",
    "project_creation_intent",
    "comment",
    "activity",
    "notif",
    "file",
    "saved_view",
    "event",
    "preference",
    "subtask",
    "task",
    "project",
    "member",
    "team",
)

CONTROL_TENANT_TABLES = ("tenant_membership", "tenant_role", "tenant_setting")


class TenantLifecycleError(Exception):
    def __init__(self, message: str, *, status_code: int = 409) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class TenantNotFound(TenantLifecycleError):
    def __init__(self, message: str = "租户不存在") -> None:
        super().__init__(message, status_code=404)


class DefaultTenantProtected(TenantLifecycleError):
    def __init__(self, action: str) -> None:
        super().__init__(f"default 租户不可{action}", status_code=403)


class ReviewerRequired(TenantLifecycleError):
    def __init__(self) -> None:
        super().__init__(
            "该操作需要双人复核：operator 与 reviewer 必须不同", status_code=400
        )


def _now() -> datetime:
    return datetime.now(UTC)


def find_tenant(tenant_ref: str) -> Tenant:
    """按 UUID 或 slug 查租户（返回脱离会话的副本）。"""
    with Session(control_engine) as session:
        tenant: Tenant | None = None
        try:
            tenant = session.get(Tenant, uuid.UUID(tenant_ref))
        except ValueError:
            tenant = session.exec(
                select(Tenant).where(Tenant.slug == tenant_ref)
            ).first()
        if tenant is None:
            raise TenantNotFound()
        session.expunge(tenant)
        return tenant


def _is_default(tenant: Tenant) -> bool:
    return tenant.id == DEFAULT_TENANT_ID or tenant.slug == DEFAULT_TENANT_SLUG


def _assert_two_person(operator: str, reviewer: str | None) -> None:
    if not reviewer or reviewer.strip() == "" or reviewer == operator:
        raise ReviewerRequired()


def _write_ledger(
    *,
    operator: str,
    reviewer: str | None,
    action: str,
    tenant: Tenant | None,
    before_status: str | None,
    after_status: str | None,
    result: str,
    detail: str | None = None,
) -> None:
    with Session(control_engine) as session:
        session.add(
            OperationLedger(
                operator=operator,
                reviewer=reviewer or "",
                action=action,
                tenant_id=tenant.id if tenant else None,
                tenant_slug=tenant.slug if tenant else None,
                before_status=before_status,
                after_status=after_status,
                result=result,
                detail=detail,
            )
        )
        session.commit()


def _transition(
    tenant_id: uuid.UUID,
    *,
    expected: str,
    new_status: str | None = None,
    set_fields: dict[str, Any] | None = None,
    extra_filter: Any = None,
) -> Tenant:
    with Session(control_engine) as session:
        tenant = session.get(Tenant, tenant_id)
        if tenant is None:
            raise TenantNotFound()
        if _is_default(tenant):
            raise DefaultTenantProtected("停用、删除或修改")
        values: dict[str, Any] = {"updated_at": _now()}
        if new_status is not None:
            values["status"] = new_status
            values["current_step"] = None
        if set_fields:
            values.update(set_fields)
        statement = update(Tenant).where(
            col(Tenant.id) == tenant_id, col(Tenant.status) == expected
        )
        if extra_filter is not None:
            statement = statement.where(extra_filter)
        result = cast(
            CursorResult[Any],
            session.connection().execute(
                statement.values(**values).execution_options(synchronize_session=False)
            ),
        )
        if result.rowcount != 1:
            session.rollback()
            raise TenantLifecycleError("租户状态已变化，请刷新后重试")
        session.commit()
        session.refresh(tenant)
        session.expunge(tenant)
        return tenant


def disable_tenant(tenant_id: uuid.UUID, *, operator: str) -> Tenant:
    before = _load_status(tenant_id)
    tenant = _transition(tenant_id, expected="active", new_status="disabled")
    _write_ledger(
        operator=operator,
        reviewer=None,
        action="disable",
        tenant=tenant,
        before_status=before,
        after_status=tenant.status,
        result="success",
    )
    return tenant


def enable_tenant(tenant_id: uuid.UUID, *, operator: str) -> Tenant:
    before = _load_status(tenant_id)
    tenant = _transition(tenant_id, expected="disabled", new_status="active")
    _write_ledger(
        operator=operator,
        reviewer=None,
        action="enable",
        tenant=tenant,
        before_status=before,
        after_status=tenant.status,
        result="success",
    )
    return tenant


def delete_tenant(
    tenant_id: uuid.UUID, *, operator: str, reviewer: str | None
) -> Tenant:
    _assert_two_person(operator, reviewer)
    tenant = find_tenant(str(tenant_id))
    if _is_default(tenant):
        _write_ledger(
            operator=operator,
            reviewer=reviewer,
            action="delete",
            tenant=tenant,
            before_status=tenant.status,
            after_status=tenant.status,
            result="rejected",
            detail="default 租户不可删除",
        )
        raise DefaultTenantProtected("删除")
    if tenant.status not in {"active", "disabled"}:
        raise TenantLifecycleError(f"当前状态不可删除：{tenant.status}")
    now = _now()
    result = _transition(
        tenant_id,
        expected=tenant.status,
        new_status="deleted",
        set_fields={
            "deleted_at": now,
            "pre_delete_status": tenant.status,
        },
    )
    _write_ledger(
        operator=operator,
        reviewer=reviewer,
        action="delete",
        tenant=result,
        before_status=tenant.status,
        after_status=result.status,
        result="success",
    )
    return result


def restore_tenant(
    tenant_id: uuid.UUID, *, operator: str, reviewer: str | None = None
) -> Tenant:
    tenant = find_tenant(str(tenant_id))
    if _is_default(tenant):
        raise DefaultTenantProtected("恢复")
    if tenant.status != "deleted":
        raise TenantLifecycleError(f"当前状态不可恢复：{tenant.status}")
    if tenant.deleted_at is None:
        raise TenantLifecycleError("缺少删除时间，无法判断恢复期")
    deleted_at = tenant.deleted_at
    cutoff = _now() - timedelta(days=tenant.retention_days)
    if deleted_at < cutoff:
        raise TenantLifecycleError("已超过 30 天恢复期")
    target = tenant.pre_delete_status or "active"
    if target not in {"active", "disabled"}:
        raise TenantLifecycleError("删除前状态无效，拒绝恢复")
    result = _transition(
        tenant_id,
        expected="deleted",
        new_status=target,
        set_fields={"deleted_at": None, "pre_delete_status": None},
        extra_filter=col(Tenant.deleted_at) >= cutoff,
    )
    _write_ledger(
        operator=operator,
        reviewer=reviewer,
        action="restore",
        tenant=result,
        before_status="deleted",
        after_status=result.status,
        result="success",
    )
    return result


def abandon_tenant(
    tenant_id: uuid.UUID, *, operator: str, reviewer: str | None
) -> dict[str, Any]:
    """安全清理崩溃/失败的开通中租户（仅 provisioning，双人复核 + 审计）。

    删除前在控制库对 tenant 行加锁并按锁内快照重校验 status + updated_at，
    避免与续跑竞态：续跑已 claim/activate 时条件不再成立，清理拒绝。
    """
    _assert_two_person(operator, reviewer)
    tenant = find_tenant(str(tenant_id))
    if _is_default(tenant):
        _write_ledger(
            operator=operator,
            reviewer=reviewer,
            action="abandon",
            tenant=tenant,
            before_status=tenant.status,
            after_status=tenant.status,
            result="rejected",
            detail="default 租户不可清理",
        )
        raise DefaultTenantProtected("清理")
    if tenant.status != "provisioning":
        raise TenantLifecycleError(f"仅 provisioning 租户可清理：{tenant.status}")
    if not is_resumable(tenant):
        raise TenantLifecycleError("开通仍在进行中，拒绝清理；请稍后重试")

    with Session(control_engine) as guard:
        locked = guard.exec(
            select(Tenant).where(Tenant.id == tenant_id).with_for_update()
        ).first()
        if (
            locked is None
            or locked.status != "provisioning"
            or not is_resumable(locked)
            or locked.updated_at != tenant.updated_at
        ):
            guard.rollback()
            _write_ledger(
                operator=operator,
                reviewer=reviewer,
                action="abandon",
                tenant=tenant,
                before_status=tenant.status,
                after_status=tenant.status,
                result="rejected",
                detail="开通状态已变化（续跑接管或已激活），拒绝清理",
            )
            raise TenantLifecycleError("开通状态已变化，拒绝清理；请重试")
        try:
            with Session(business_engine) as session:
                for table in TENANT_DELETE_ORDER:
                    session.connection().execute(
                        text(f"DELETE FROM `{table}` WHERE tenant_id = :tid"),
                        {"tid": str(tenant_id)},
                    )
                session.commit()
            for model in (TenantMembership, TenantRole, TenantSetting):
                guard.connection().execute(
                    sa_delete(model).where(col(model.tenant_id) == tenant_id)
                )
            guard.delete(locked)
            guard.commit()
        except Exception:
            guard.rollback()
            _write_ledger(
                operator=operator,
                reviewer=reviewer,
                action="abandon",
                tenant=tenant,
                before_status="provisioning",
                after_status="provisioning",
                result="failed",
                detail="清理中断，可重试",
            )
            raise

    _write_ledger(
        operator=operator,
        reviewer=reviewer,
        action="abandon",
        tenant=tenant,
        before_status="provisioning",
        after_status=None,
        result="success",
    )
    return {"tenant_id": str(tenant_id), "deleted": True}


def _load_status(tenant_id: uuid.UUID) -> str:
    with Session(control_engine) as session:
        tenant = session.get(Tenant, tenant_id)
        if tenant is None:
            raise TenantNotFound()
        return tenant.status


def _business_row_counts(tenant_id: uuid.UUID) -> dict[str, int]:
    counts: dict[str, int] = {}
    with Session(business_engine) as session:
        for table in TENANT_DELETE_ORDER:
            counts[table] = int(
                session.connection()
                .execute(
                    text(f"SELECT COUNT(*) FROM `{table}` WHERE tenant_id = :tid"),
                    {"tid": str(tenant_id)},
                )
                .scalar_one()
            )
    return counts


def _control_row_counts(tenant_id: uuid.UUID) -> dict[str, int]:
    counts: dict[str, int] = {}
    with Session(control_engine) as session:
        for table in CONTROL_TENANT_TABLES:
            counts[table] = int(
                session.connection()
                .execute(
                    text(f"SELECT COUNT(*) FROM `{table}` WHERE tenant_id = :tid"),
                    {"tid": str(tenant_id)},
                )
                .scalar_one()
            )
    return counts


def tenant_row_counts(tenant_id: uuid.UUID) -> dict[str, dict[str, int]]:
    return {
        "business": _business_row_counts(tenant_id),
        "control": _control_row_counts(tenant_id),
    }


def _json_safe(value: Any) -> Any:
    if isinstance(value, datetime):
        return value.isoformat()
    if isinstance(value, (uuid.UUID,)):
        return str(value)
    if isinstance(value, bytes):
        import base64

        return base64.b64encode(value).decode("ascii")
    if isinstance(value, (int, float, str, bool)) or value is None:
        return value
    return str(value)


def export_tenant_data(tenant_id: uuid.UUID, export_dir: Path) -> dict[str, Any]:
    """purge 前逻辑导出：16 张业务表逐表 JSON + 控制库计数 + manifest。"""
    target = export_dir / str(tenant_id)
    target.mkdir(parents=True, exist_ok=True)
    counts = _business_row_counts(tenant_id)
    for table in TENANT_DELETE_ORDER:
        rows = []
        with Session(business_engine) as session:
            result = session.connection().execute(
                text(f"SELECT * FROM `{table}` WHERE tenant_id = :tid"),
                {"tid": str(tenant_id)},
            )
            columns = list(result.keys())
            for row in result.mappings():
                rows.append({column: _json_safe(row[column]) for column in columns})
        (target / f"{table}.json").write_text(
            json.dumps(rows, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    manifest = {
        "tenant_id": str(tenant_id),
        "exported_at": _now().isoformat(),
        "business_counts": counts,
        "control_counts": _control_row_counts(tenant_id),
    }
    (target / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
        encoding="utf-8",
    )
    return manifest


def purge_tenant(
    tenant_id: uuid.UUID,
    *,
    operator: str,
    reviewer: str | None,
    export_dir: Path | None = None,
) -> dict[str, Any]:
    """删除或标记 purged；返回导出 manifest 与 purge 后计数。"""
    _assert_two_person(operator, reviewer)
    tenant = find_tenant(str(tenant_id))
    if _is_default(tenant):
        _write_ledger(
            operator=operator,
            reviewer=reviewer,
            action="purge",
            tenant=tenant,
            before_status=tenant.status,
            after_status=tenant.status,
            result="rejected",
            detail="default 租户不可 purge",
        )
        raise DefaultTenantProtected("purge")
    if tenant.status != "deleted":
        raise TenantLifecycleError(f"仅 deleted 租户可 purge：{tenant.status}")

    manifest = export_tenant_data(
        tenant_id,
        export_dir or (Path(__file__).resolve().parents[3] / ".tmp" / "tenant-purge"),
    )

    try:
        with Session(business_engine) as session:
            for table in TENANT_DELETE_ORDER:
                session.connection().execute(
                    text(f"DELETE FROM `{table}` WHERE tenant_id = :tid"),
                    {"tid": str(tenant_id)},
                )
            session.commit()
        for model in (TenantMembership, TenantRole, TenantSetting):
            with Session(control_engine) as session:
                session.connection().execute(
                    sa_delete(model).where(col(model.tenant_id) == tenant_id)
                )
                session.commit()
        with Session(control_engine) as session:
            result = cast(
                CursorResult[Any],
                session.connection().execute(
                    update(Tenant)
                    .where(col(Tenant.id) == tenant_id, col(Tenant.status) == "deleted")
                    .values(status="purged", current_step=None, updated_at=_now())
                    .execution_options(synchronize_session=False)
                ),
            )
            if result.rowcount != 1:
                session.rollback()
                raise TenantLifecycleError("租户状态已变化，请重试 purge")
            session.commit()
    except Exception:
        _write_ledger(
            operator=operator,
            reviewer=reviewer,
            action="purge",
            tenant=tenant,
            before_status="deleted",
            after_status="deleted",
            result="failed",
            detail="purge 中断，可重试；崩溃窗口只允许空租户",
        )
        raise

    after = tenant_row_counts(tenant_id)
    residue = {
        **{f"business.{k}": v for k, v in after["business"].items()},
        **{f"control.{k}": v for k, v in after["control"].items()},
    }
    if any(residue.values()):
        _write_ledger(
            operator=operator,
            reviewer=reviewer,
            action="purge",
            tenant=tenant,
            before_status="deleted",
            after_status="purged",
            result="failed",
            detail=f"purge 后仍有残留：{residue}",
        )
        raise TenantLifecycleError(f"purge 后仍有残留：{residue}")
    _write_ledger(
        operator=operator,
        reviewer=reviewer,
        action="purge",
        tenant=tenant,
        before_status="deleted",
        after_status="purged",
        result="success",
    )
    return {"manifest": manifest, "after": after}


def reconcile_memberships(*, revoke_orphans: bool = False) -> list[dict[str, Any]]:
    """对账 active membership 的 user/member 存在性与同租户；返回异常清单。"""
    anomalies: list[dict[str, Any]] = []
    with Session(business_engine) as business:
        users = {user.id for user in business.exec(select(User)).all()}
        members = {
            (member.id, member.tenant_id)
            for member in business.exec(select(Member)).all()
        }
    with Session(control_engine) as control:
        memberships = control.exec(
            select(TenantMembership).where(TenantMembership.status == "active")
        ).all()
        for membership in memberships:
            reason = None
            if membership.user_id not in users:
                reason = "user_missing"
            elif (membership.member_id, membership.tenant_id) not in members:
                reason = "member_missing_or_cross_tenant"
            if reason is None:
                continue
            anomalies.append(
                {
                    "user_id": str(membership.user_id),
                    "tenant_id": str(membership.tenant_id),
                    "member_id": str(membership.member_id),
                    "reason": reason,
                }
            )
            if revoke_orphans:
                membership.status = "revoked"
                membership.membership_version += 1
                control.add(membership)
        if revoke_orphans:
            control.commit()
    return anomalies
