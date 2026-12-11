"""P1-2：ORM 删除父行时由 ``before_flush`` 清空 RESTRICT 引用，不触发 1451。"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from dataclasses import dataclass

import pytest
from sqlmodel import Session, select

from app.control.db import control_engine
from app.control.models import Tenant
from app.models import Event, Notif, Project, ProjectCreationIntent, Task
from tests.ac_support import (
    PASSWORD,
    TenantRows,
    business_count,
    delete_tenant_rows,
    drop_platform_account,
    seed_full_tenant,
)
from tests.multitenant import create_account, create_tenant, tenant_session

CLEANED_TABLES = (
    "activity",
    "comment",
    "file",
    "saved_view",
    "task_dep_link",
    "task_subtask_link",
)


@dataclass(frozen=True)
class Tenancy:
    tenant: Tenant
    user_id: uuid.UUID
    rows: TenantRows


@pytest.fixture
def tenancy() -> Generator[Tenancy]:
    tenant = create_tenant(slug=f"del-{uuid.uuid4().hex[:8]}", name="Delete")
    user_id = create_account(password=PASSWORD, role="Owner", tenant=tenant)
    rows = seed_full_tenant(
        tenant.id, user_id=user_id, tag=f"del{uuid.uuid4().hex[:6]}"
    )
    try:
        yield Tenancy(tenant=tenant, user_id=user_id, rows=rows)
    finally:
        delete_tenant_rows(tenant.id)
        drop_platform_account(user_id)
        with Session(control_engine) as control:
            stored = control.get(Tenant, tenant.id)
            if stored is not None:
                control.delete(stored)
            control.commit()


def test_project_delete_clears_restrict_references(tenancy: Tenancy) -> None:
    """项目删除：事件/通知/创建意向的 project_id、项目任务的动态/通知/文件 task_id 置 NULL。"""
    with tenant_session(tenancy.tenant.id) as session:
        project = session.get(Project, tenancy.rows.project_id)
        assert project is not None
        session.delete(project)
        session.commit()

    with tenant_session(tenancy.tenant.id) as session:
        assert session.get(Project, tenancy.rows.project_id) is None
        assert session.get(Task, tenancy.rows.task_id) is None
        notif = session.get(Notif, tenancy.rows.notif_id)
        assert notif is not None
        assert notif.project_id is None
        assert notif.task_id is None
        event = session.get(Event, tenancy.rows.event_id)
        assert event is not None
        assert event.project_id is None
        intents = session.exec(select(ProjectCreationIntent)).all()
        assert len(intents) == 1
        assert intents[0].project_id is None
        for table in CLEANED_TABLES:
            assert business_count(tenancy.tenant.id, table) == 0, table
