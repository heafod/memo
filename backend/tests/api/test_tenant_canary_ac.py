"""AC-4/5/10/14：双租户 canary（读隔离、跨租户写拒绝、硬删除无回收站）。"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import text
from sqlmodel import Session, select, update

from app.control.db import control_engine
from app.control.models import Tenant, TenantMembership
from app.core.db import engine
from app.main import app
from app.models import Project, Task
from tests.ac_support import (
    PASSWORD,
    TenantRows,
    business_count,
    delete_tenant_rows,
    drop_platform_account,
    seed_full_tenant,
)
from tests.multitenant import create_account, create_tenant, tenant_session


@dataclass(frozen=True)
class Canary:
    tenants: tuple[Tenant, Tenant]
    usernames: tuple[str, str]
    user_ids: tuple[uuid.UUID, uuid.UUID]
    rows: tuple[TenantRows, TenantRows]


@pytest.fixture
def canary() -> Generator[Canary]:
    tenants = tuple(
        create_tenant(slug=f"canary-{uuid.uuid4().hex[:8]}", name=f"Canary {i}")
        for i in range(2)
    )
    usernames = tuple(f"canary-{i}-{uuid.uuid4().hex}@example.com" for i in range(2))
    user_ids = tuple(
        create_account(
            password=PASSWORD,
            role="Owner",
            username=username,
            tenant=tenant,
        )
        for username, tenant in zip(usernames, tenants, strict=True)
    )
    rows = tuple(
        seed_full_tenant(tenant.id, user_id=user_id, tag=f"t{i}")
        for i, (tenant, user_id) in enumerate(zip(tenants, user_ids, strict=True))
    )
    with Session(control_engine) as control:
        for tenant, rows_i in zip(tenants, rows, strict=True):
            membership = control.exec(
                select(TenantMembership).where(TenantMembership.tenant_id == tenant.id)
            ).one()
            membership.member_id = rows_i.member_id
            membership.role = "Owner"
        control.commit()
    try:
        yield Canary(
            tenants=tenants,
            usernames=usernames,
            user_ids=user_ids,
            rows=rows,
        )
    finally:
        for tenant in tenants:
            delete_tenant_rows(tenant.id)
        for user_id in user_ids:
            drop_platform_account(user_id)
        with Session(control_engine) as control:
            for tenant in tenants:
                stored = control.get(Tenant, tenant.id)
                if stored is not None:
                    control.delete(stored)
            control.commit()


def _login(client: TestClient, username: str) -> None:
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text


def _ids(rows: TenantRows) -> set[str]:
    return {
        str(value)
        for value in (
            rows.team_id,
            rows.member_id,
            rows.project_id,
            rows.task_id,
            rows.subtask_id,
            rows.comment_id,
            rows.file_id,
            rows.event_id,
            rows.view_id,
            rows.notif_id,
        )
    }


def test_canary_isolation_and_hard_delete(canary: Canary) -> None:
    t1, t2 = canary.tenants
    username1, _username2 = canary.usernames
    rows1, rows2 = canary.rows

    with TestClient(app) as client:
        _login(client, username1)
        me = client.get("/api/auth/users/me").json()
        assert me["tenant_id"] == str(t1.id)

        for path in (
            "/api/projects",
            "/api/tasks",
            "/api/teams",
            "/api/members",
            "/api/notifs",
        ):
            response = client.get(path)
            assert response.status_code == 200, (path, response.text)
            leaked = _ids(rows2) & set(response.text.split('"'))
            assert not leaked, (path, leaked)

        snapshot = client.get("/api/snapshot")
        assert snapshot.status_code == 200, snapshot.text
        body = snapshot.text
        assert str(rows1.project_id) in body
        for identifier in _ids(rows2):
            assert identifier not in body

        detail_paths = (
            f"/api/projects/{rows2.project_id}",
            f"/api/tasks/{rows2.task_id}",
            f"/api/members/{rows2.member_id}",
            f"/api/files/{rows2.file_id}/content",
            f"/api/notifs/{rows2.notif_id}",
        )
        for path in detail_paths:
            response = client.get(path)
            assert response.status_code == 404, (
                path,
                response.status_code,
                response.text,
            )

        writes = (
            client.patch(f"/api/projects/{rows2.project_id}", json={"name": "x"}),
            client.patch(f"/api/tasks/{rows2.task_id}", json={"title": "x"}),
            client.patch(f"/api/members/{rows2.member_id}", json={"title": "x"}),
            client.patch(f"/api/comments/{rows2.comment_id}", json={"text": "x"}),
            client.patch(f"/api/subtasks/{rows2.subtask_id}", json={"done": True}),
            client.patch(f"/api/files/{rows2.file_id}", json={"name": "x.txt"}),
            client.patch(f"/api/notifs/{rows2.notif_id}", json={"read": True}),
            client.put(
                f"/api/events/{rows2.event_id}",
                json={
                    "title": "x",
                    "date": "2026-12-24",
                    "project_id": str(rows2.project_id),
                },
            ),
            client.put(
                f"/api/saved-views/{rows2.view_id}",
                json={"name": "x", "layout": "list", "filters": []},
            ),
        )
        for response in writes:
            assert response.status_code == 404, response.text

        deletes = (
            client.delete(f"/api/projects/{rows2.project_id}"),
            client.delete(f"/api/tasks/{rows2.task_id}"),
            client.delete(f"/api/members/{rows2.member_id}"),
            client.delete(f"/api/teams/{rows2.team_id}"),
            client.delete(f"/api/comments/{rows2.comment_id}"),
            client.delete(f"/api/subtasks/{rows2.subtask_id}"),
            client.delete(f"/api/files/{rows2.file_id}"),
            client.delete(f"/api/events/{rows2.event_id}"),
            client.delete(f"/api/saved-views/{rows2.view_id}"),
        )
        for response in deletes:
            assert response.status_code == 404, response.text

        cross_task = client.post(
            "/api/tasks",
            json={
                "project_id": str(rows2.project_id),
                "title": "cross tenant",
                "status": "todo",
            },
        )
        assert cross_task.status_code in {404, 422}, cross_task.text
        cross_comment = client.post(
            "/api/comments",
            json={"task_id": str(rows2.task_id), "text": "cross tenant"},
        )
        assert cross_comment.status_code in {404, 422}, cross_comment.text
        cross_upload = client.post(
            "/api/files",
            data={"project_id": str(rows2.project_id)},
            files={"file": ("x.txt", b"x", "text/plain")},
        )
        assert cross_upload.status_code in {404, 422}, cross_upload.text

        with tenant_session(t1.id) as business:
            updated = business.exec(
                update(Task)
                .where(Task.id == rows2.task_id)
                .values(title="hacked")
                .execution_options(synchronize_session=False)
            )
            assert updated.rowcount == 0
            deleted = business.exec(
                Project.__table__.delete().where(
                    Project.__table__.c.id == rows2.project_id
                )
            )
            assert deleted.rowcount == 0
            business.commit()

        own = client.post(
            "/api/projects",
            json={"key": f"DEL{uuid.uuid4().hex[:5].upper()}", "name": "hard delete"},
        )
        assert own.status_code == 201, own.text
        own_id = own.json()["id"]
        assert client.delete(f"/api/projects/{own_id}").status_code in {200, 204}
        with engine.connect() as connection:
            remaining = connection.execute(
                text("SELECT COUNT(*) FROM project WHERE id = :pid"),
                {"pid": own_id},
            ).scalar_one()
        assert remaining == 0

    for table, expected in (
        ("project", 1),
        ("task", 2),
        ("member", 1),
        ("team", 1),
        ("file", 1),
        ("notif", 1),
        ("comment", 1),
    ):
        assert business_count(t2.id, table) == expected, table
