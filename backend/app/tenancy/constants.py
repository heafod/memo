"""租户常量与默认租户解析（业务库单库 + 独立控制库）。"""

from __future__ import annotations

import uuid

from sqlalchemy.exc import SQLAlchemyError
from sqlmodel import Session, select

DEFAULT_TENANT_SLUG = "default"
DEFAULT_TENANT_ID = uuid.UUID("00000000-0000-0000-0000-000000000001")
DEFAULT_TENANT_NAME = "Default"
DEFAULT_RETENTION_DAYS = 30
BUILTIN_ROLES = ("Owner", "Admin", "Member", "Guest")

TENANT_TABLE_NAMES = frozenset(
    {
        "team",
        "member",
        "project",
        "task",
        "subtask",
        "comment",
        "activity",
        "notif",
        "file",
        "event",
        "saved_view",
        "preference",
        "project_member_link",
        "task_dep_link",
        "task_subtask_link",
        "project_creation_intent",
    }
)


def default_tenant_id() -> uuid.UUID:
    """控制库存在 default 租户时取其 id，否则返回稳定的默认租户 UUID。"""
    from app.control.db import control_engine
    from app.control.models import Tenant

    try:
        with Session(control_engine) as session:
            tenant = session.exec(
                select(Tenant).where(Tenant.slug == DEFAULT_TENANT_SLUG)
            ).first()
            if tenant is not None:
                return tenant.id
    except SQLAlchemyError:
        pass
    return DEFAULT_TENANT_ID
