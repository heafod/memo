"""平台看板：只看租户级聚合，显式 bypass + 审计，不复用租户序列化器（AC-15）。"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import APIRouter
from sqlalchemy import func
from sqlmodel import Session, col, select

from app.api.deps import PlatformContextDep
from app.control.db import control_engine
from app.control.models import Tenant
from app.core.db import engine as business_engine
from app.models import File, Member, Project, Task
from app.tenancy import bypass_tenant

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/platform", tags=["platform"])

DASHBOARD_FIELDS = (
    "tenant_id",
    "tenant_slug",
    "project_count",
    "open_task_count",
    "active_member_count",
    "last_activity_at",
    "storage_bytes",
    "as_of",
    "error_code",
)


def _tenant_metrics(tenant_id: uuid.UUID) -> dict[str, Any]:
    """显式按 tenant_id 过滤的聚合查询（不读明细、不读 PII）。"""
    with Session(business_engine) as session:
        project_count = session.exec(
            select(func.count())
            .select_from(Project)
            .where(Project.tenant_id == tenant_id)
        ).one()
        open_task_count = session.exec(
            select(func.count())
            .select_from(Task)
            .where(Task.tenant_id == tenant_id, Task.status != "done")
        ).one()
        active_member_count = session.exec(
            select(func.count())
            .select_from(Member)
            .where(Member.tenant_id == tenant_id, Member.status == "active")
        ).one()
        last_activity_at = session.exec(
            select(func.max(Project.last_active_at)).where(
                Project.tenant_id == tenant_id
            )
        ).one()
        storage_bytes = session.exec(
            select(func.coalesce(func.sum(File.size_bytes), 0)).where(
                File.tenant_id == tenant_id
            )
        ).one()
    return {
        "project_count": int(project_count),
        "open_task_count": int(open_task_count),
        "active_member_count": int(active_member_count),
        "last_activity_at": (
            last_activity_at.isoformat() if last_activity_at is not None else None
        ),
        "storage_bytes": int(storage_bytes),
    }


@router.get("/dashboard")
def dashboard(context: PlatformContextDep) -> dict[str, Any]:
    as_of = datetime.now(UTC)
    with Session(control_engine) as session:
        tenants = session.exec(
            select(Tenant)
            .where(col(Tenant.status).in_(("active", "disabled")))
            .order_by(Tenant.slug)
        ).all()
        tenant_rows = [(tenant.id, tenant.slug) for tenant in tenants]

    rows: list[dict[str, Any]] = []
    with bypass_tenant(
        None,
        operator=context.platform_user.username,
        reason="platform dashboard aggregate_only",
        action="platform_dashboard",
        request_id=context.request_id,
    ):
        for tenant_id, slug in tenant_rows:
            row: dict[str, Any] = {
                "tenant_id": str(tenant_id),
                "tenant_slug": slug,
                "project_count": None,
                "open_task_count": None,
                "active_member_count": None,
                "last_activity_at": None,
                "storage_bytes": None,
                "as_of": as_of.isoformat(),
                "error_code": None,
            }
            try:
                row.update(_tenant_metrics(tenant_id))
            except Exception:
                logger.exception("看板取数失败：%s", slug)
                row["error_code"] = "query_failed"
            rows.append(row)

    return {
        "as_of": as_of.isoformat(),
        "tenants": [{field: row[field] for field in DASHBOARD_FIELDS} for row in rows],
    }
