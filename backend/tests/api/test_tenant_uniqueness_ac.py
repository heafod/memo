"""AC-3/25：同租户唯一性 409、跨租户可重复、旧全局约束已失效。"""

from __future__ import annotations

import threading
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from fastapi.testclient import TestClient
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app import crud_domain
from app.control.db import control_engine
from app.control.models import Tenant
from app.main import app
from app.models import (
    Member,
    Notif,
    Preference,
    Project,
    ProjectCreationIntent,
    Task,
    TaskDepLink,
    TaskSubtaskLink,
)
from app.services import notify_assign
from tests.ac_support import (
    PASSWORD,
    business_count,
    delete_tenant_rows,
    drop_platform_account,
    seed_full_tenant,
)
from tests.multitenant import create_account, create_tenant, tenant_session


def _login_default() -> TestClient:
    from app.core.config import settings

    client = TestClient(app)
    response = client.post(
        "/api/auth/login",
        json={
            "username": settings.FIRST_SUPERUSER,
            "password": settings.FIRST_SUPERUSER_PASSWORD,
        },
    )
    assert response.status_code == 200, response.text
    return client


def test_same_tenant_uniqueness_and_cross_tenant_duplicates() -> None:
    other = create_tenant(slug=f"uniq-{uuid.uuid4().hex[:8]}", name="Uniq")
    client = _login_default()
    project_id = member_id = None
    try:
        key = f"UQ{uuid.uuid4().hex[:6].upper()}"
        email = f"uq-{uuid.uuid4().hex}@example.com"

        first = client.post("/api/projects", json={"key": key, "name": "one"})
        assert first.status_code == 201, first.text
        project_id = first.json()["id"]
        duplicate = client.post("/api/projects", json={"key": key, "name": "two"})
        assert duplicate.status_code == 409, duplicate.text

        member = client.post(
            "/api/members", json={"name": "Uq", "email": email, "role": "Member"}
        )
        assert member.status_code == 201, member.text
        member_id = member.json()["id"]
        duplicate_member = client.post(
            "/api/members", json={"name": "Uq2", "email": email, "role": "Member"}
        )
        assert duplicate_member.status_code == 409, duplicate_member.text

        with tenant_session(other.id) as business:
            business.add(Project(key=key, name="other tenant"))
            business.add(Member(name="Other", email=email, role="Member"))
            business.commit()

        with tenant_session(other.id) as business:
            rows = business.exec(select(Project).where(Project.key == key)).all()
            assert len(rows) == 1
            members = business.exec(select(Member).where(Member.email == email)).all()
            assert len(members) == 1

        cross_project = client.post(
            "/api/projects", json={"key": key, "name": "default duplicate"}
        )
        assert cross_project.status_code == 409
        cross_member = client.post(
            "/api/members", json={"name": "x", "email": email, "role": "Member"}
        )
        assert cross_member.status_code == 409

        with tenant_session() as business:
            link = business.exec(
                select(Project).where(Project.id == uuid.UUID(project_id))
            ).one()
            member_row = business.exec(
                select(Member).where(Member.id == uuid.UUID(member_id))
            ).one()
            business.add(
                __import__(
                    "app.models", fromlist=["ProjectMemberLink"]
                ).ProjectMemberLink(project_id=link.id, member_id=member_row.id)
            )
            business.commit()
            business.add(
                __import__(
                    "app.models", fromlist=["ProjectMemberLink"]
                ).ProjectMemberLink(project_id=link.id, member_id=member_row.id)
            )
            try:
                business.commit()
            except IntegrityError:
                business.rollback()
            else:
                raise AssertionError("同租户重复 link 应被主键拒绝")
    finally:
        if project_id:
            client.delete(f"/api/projects/{project_id}")
        if member_id:
            client.delete(f"/api/members/{member_id}")
        delete_tenant_rows(other.id)
        with Session(control_engine) as control:
            stored = control.get(Tenant, other.id)
            if stored is not None:
                control.delete(stored)
                control.commit()
        client.close()


def _expect_integrity_error(tenant_id: uuid.UUID, *rows: object) -> None:
    with tenant_session(tenant_id) as business:
        business.add_all(rows)
        with pytest.raises(IntegrityError):
            business.commit()
        business.rollback()


def test_remaining_unique_keys_are_per_tenant() -> None:
    """task.key / preference.user_id / intent / notif / 两张 link 表的唯一口径。"""
    tenants = [
        create_tenant(slug=f"uniq2-{uuid.uuid4().hex[:8]}", name=f"Uniq2 {i}")
        for i in range(2)
    ]
    usernames = [f"uniq2-{i}-{uuid.uuid4().hex}@example.com" for i in range(2)]
    user_ids: list[uuid.UUID] = []
    try:
        user_ids = [
            create_account(
                password=PASSWORD, role="Owner", username=username, tenant=tenant
            )
            for username, tenant in zip(usernames, tenants, strict=True)
        ]
        rows = [
            seed_full_tenant(tenant.id, user_id=user_id, tag=f"u{i}")
            for i, (tenant, user_id) in enumerate(zip(tenants, user_ids, strict=True))
        ]
        t0, t1 = tenants
        r0, r1 = rows

        with tenant_session(t0.id) as business:
            task = business.get(Task, r0.task_id)
            preference = business.exec(
                select(Preference).where(Preference.tenant_id == t0.id)
            ).one()
            intent = business.exec(
                select(ProjectCreationIntent).where(
                    ProjectCreationIntent.tenant_id == t0.id
                )
            ).one()
            notif = business.exec(
                select(Notif).where(Notif.tenant_id == t0.id)
            ).one()
            dep = business.exec(
                select(TaskDepLink).where(TaskDepLink.tenant_id == t0.id)
            ).one()
            sub_link = business.exec(
                select(TaskSubtaskLink).where(TaskSubtaskLink.tenant_id == t0.id)
            ).one()
            assert task is not None and preference is not None
            task_key = task.key
            project_id = task.project_id
            user_id = preference.user_id
            nonce = intent.nonce
            intent_request = dict(intent.request)
            intent_resolved = dict(intent.resolved)

        _expect_integrity_error(
            t0.id, Task(key=task_key, project_id=project_id, title="dup key")
        )
        _expect_integrity_error(t0.id, Preference(user_id=user_id, data={"dup": True}))
        _expect_integrity_error(
            t0.id,
            ProjectCreationIntent(
                user_id=user_id,
                nonce=nonce,
                request=intent_request,
                resolved=intent_resolved,
                state="succeeded",
                project_id=project_id,
                original_project_id=project_id,
            ),
        )
        _expect_integrity_error(
            t0.id,
            Notif(
                type=notif.type,
                by_id=notif.by_id,
                task_id=notif.task_id,
                project_id=notif.project_id,
                member_id=notif.member_id,
                text="dup",
                snippet="dup",
            ),
        )
        _expect_integrity_error(
            t0.id,
            TaskDepLink(
                task_id=dep.task_id, depends_on_task_id=dep.depends_on_task_id
            ),
        )
        _expect_integrity_error(
            t0.id,
            TaskSubtaskLink(
                parent_task_id=sub_link.parent_task_id,
                subtask_id=sub_link.subtask_id,
                order=2.0,
            ),
        )

        with tenant_session(t1.id) as business:
            other_project = business.get(Project, r1.project_id)
            assert other_project is not None
            business.add(Task(key=task_key, project_id=other_project.id, title="cross"))
            business.add(Preference(user_id=user_id, data={"cross": True}))
            business.add(
                ProjectCreationIntent(
                    user_id=user_id,
                    nonce=nonce,
                    request={},
                    resolved={},
                    state="failed",
                )
            )
            business.commit()

        assert business_count(t1.id, "task") == 3
        assert business_count(t1.id, "preference") == 2
        assert business_count(t1.id, "project_creation_intent") == 2

        client = _login_default()
        try:
            first = client.put("/api/preferences", json={"data": {"theme": "a"}})
            second = client.put("/api/preferences", json={"data": {"theme": "b"}})
            assert first.status_code == 200 and second.status_code == 200
            me = client.get("/api/auth/users/me").json()
            with tenant_session() as business:
                preferences = business.exec(
                    select(Preference).where(Preference.user_id == uuid.UUID(me["id"]))
                ).all()
                assert len(preferences) == 1
                assert preferences[0].data == {"theme": "b"}

            with tenant_session(t0.id) as business:
                task = business.get(Task, r0.task_id)
                assert task is not None
                before = business_count(t0.id, "notif")
                notify_assign(business, task, None)
                business.commit()
                assert business_count(t0.id, "notif") == before
        finally:
            client.close()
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


def test_next_task_key_and_order_are_project_and_tenant_scoped() -> None:
    """AC-25：key LIKE 与 max(order) 都限定在本项目 / 本租户。"""
    tenants = [
        create_tenant(slug=f"scope-{uuid.uuid4().hex[:8]}", name=f"Scope {i}")
        for i in range(2)
    ]
    try:
        with tenant_session(tenants[0].id) as business:
            alpha = Project(key="ALPHA", name="Alpha")
            nested = Project(key="ALPHA-X", name="Nested")
            business.add_all([alpha, nested])
            business.commit()
            business.refresh(alpha)
            business.refresh(nested)
            business.add(Task(key="ALPHA-3", project_id=alpha.id, title="a3", order=10.0))
            business.add(Task(key="ALPHA-X-9", project_id=nested.id, title="b9", order=9000.0))
            business.commit()
            assert crud_domain.next_task_key(business, alpha) == "ALPHA-4"
            assert crud_domain.next_task_key(business, nested) == "ALPHA-X-10"
            assert crud_domain.next_task_order(business, alpha.id) == 10.0 + 1024.0
            assert crud_domain.next_task_order(business, nested.id) == 9000.0 + 1024.0

        with tenant_session(tenants[1].id) as business:
            other_alpha = Project(key="ALPHA", name="Other alpha")
            business.add(other_alpha)
            business.commit()
            business.refresh(other_alpha)
            business.add(
                Task(key="ALPHA-99", project_id=other_alpha.id, title="o99", order=5.0)
            )
            business.commit()

        with tenant_session(tenants[0].id) as business:
            alpha = business.exec(select(Project).where(Project.key == "ALPHA")).one()
            assert crud_domain.next_task_key(business, alpha) == "ALPHA-4"
            assert crud_domain.next_task_order(business, alpha.id) == 10.0 + 1024.0
    finally:
        for tenant in tenants:
            delete_tenant_rows(tenant.id)
        with Session(control_engine) as control:
            for tenant in tenants:
                stored = control.get(Tenant, tenant.id)
                if stored is not None:
                    control.delete(stored)
            control.commit()


def test_concurrent_same_project_key_only_one_succeeds() -> None:
    """AC-25 并发：同租户并发创建同 key 只有一个 201，另一个 409。"""
    key = f"CC{uuid.uuid4().hex[:6].upper()}"
    barrier = threading.Barrier(2)

    def _attempt() -> int:
        client = _login_default()
        try:
            barrier.wait(timeout=10)
            response = client.post(
                "/api/projects", json={"key": key, "name": "concurrent"}
            )
            return response.status_code
        finally:
            client.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        statuses = list(pool.map(lambda _: _attempt(), range(2)))
    assert sorted(statuses) == [201, 409], statuses

    client = _login_default()
    try:
        for project in client.get("/api/projects").json():
            if project.get("key") == key:
                assert client.delete(f"/api/projects/{project['id']}").status_code in {
                    200,
                    204,
                }
    finally:
        client.close()
