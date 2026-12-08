"""AC-6 / AC-7 / AC-17 / AC-20 / AC-25：强制作用域、写入 tenant_id、兼容字段与跨租户外键。"""

from __future__ import annotations

import re
import uuid
from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from sqlalchemy import delete, inspect, update
from sqlalchemy.exc import IntegrityError
from sqlmodel import Session, select

from app.api.routes.auth import UserPublic
from app.control.db import control_engine
from app.control.models import PlatformUser, Tenant, TenantMembership
from app.core.config import settings
from app.core.db import engine
from app.main import app, tenant_scope_exception_handler
from app.models import Member, Project, Task, TaskDepLink
from app.tenancy import TenantScopeError, default_tenant_id
from tests.multitenant import create_tenant, default_tenant, tenant_session

BACKEND_APP = Path(__file__).resolve().parents[1] / "app"


@pytest.fixture
def guard_env() -> Generator[dict[str, uuid.UUID]]:
    slug = f"guard-{uuid.uuid4().hex[:8]}"
    tenant = create_tenant(slug=slug, name="Guard")
    with tenant_session(tenant.id) as session:
        member = Member(
            name="Guard member",
            email=f"guard-{uuid.uuid4().hex}@example.com",
            role="Owner",
        )
        session.add(member)
        session.commit()
        session.refresh(member)
        member_id = member.id
        project = Project(key=f"G{uuid.uuid4().hex[:6].upper()}", name="guard project")
        session.add(project)
        session.commit()
        session.refresh(project)
        project_id = project.id
        task = Task(
            key=f"{project.key}-1",
            project_id=project.id,
            title="guard task",
            assignee_id=member.id,
        )
        session.add(task)
        session.commit()
        session.refresh(task)
        task_id = task.id
    with tenant_session() as session:
        default_project = Project(
            key=f"D{uuid.uuid4().hex[:6].upper()}", name="default project"
        )
        session.add(default_project)
        session.commit()
        session.refresh(default_project)
        default_project_id = default_project.id
        default_task = Task(
            key=f"{default_project.key}-1",
            project_id=default_project.id,
            title="default task",
        )
        session.add(default_task)
        session.commit()
        session.refresh(default_task)
        default_task_id = default_task.id
    yield {
        "tenant_id": tenant.id,
        "member_id": member_id,
        "project_id": project_id,
        "task_id": task_id,
        "default_project_id": default_project_id,
        "default_task_id": default_task_id,
    }
    with engine.begin() as connection:
        connection.execute(delete(Task).where(Task.id.in_([task_id, default_task_id])))
        connection.execute(
            delete(Project).where(Project.id.in_([project_id, default_project_id]))
        )
        connection.execute(delete(Member).where(Member.id == member_id))
    with Session(control_engine) as control:
        stored = control.get(Tenant, tenant.id)
        if stored is not None:
            control.delete(stored)
            control.commit()


def test_select_update_delete_are_scoped(guard_env: dict[str, uuid.UUID]) -> None:
    tid = guard_env["tenant_id"]
    with tenant_session(tid) as session:
        rows = session.exec(select(Project)).all()
        assert {row.id for row in rows} == {guard_env["project_id"]}
        assert session.get(Project, guard_env["default_project_id"]) is None

        untouched = session.execute(
            update(Project)
            .where(Project.id == guard_env["default_project_id"])
            .values(name="hijacked")
        )
        assert untouched.rowcount == 0
        removed = session.execute(
            delete(Project).where(Project.id == guard_env["default_project_id"])
        )
        assert removed.rowcount == 0
        session.rollback()

    with tenant_session() as session:
        assert session.get(Project, guard_env["default_project_id"]) is not None
        assert session.get(Project, guard_env["project_id"]) is None


def test_insert_autofills_and_rejects_override(guard_env: dict[str, uuid.UUID]) -> None:
    tid = guard_env["tenant_id"]
    with tenant_session(tid) as session:
        project = Project(key=f"N{uuid.uuid4().hex[:6].upper()}", name="auto")
        session.add(project)
        session.commit()
        session.refresh(project)
        auto_id = project.id
        assert project.tenant_id == tid

        try:
            with pytest.raises(TenantScopeError):
                session.add(
                    Project(
                        key=f"X{uuid.uuid4().hex[:6].upper()}",
                        name="wrong tenant",
                        tenant_id=default_tenant_id(),
                    )
                )
                session.commit()
        finally:
            session.rollback()

        stored = session.get(Project, auto_id)
        assert stored is not None
        stored.tenant_id = default_tenant_id()
        with pytest.raises(TenantScopeError):
            session.commit()
        session.rollback()

        assert session.get(Project, auto_id) is not None
        session.delete(stored)
        session.commit()


def test_tenant_scope_error_maps_to_422() -> None:
    path = f"/__ac_scope_{uuid.uuid4().hex}"
    local = FastAPI()

    @local.get(path)
    def _raise() -> None:
        raise TenantScopeError("不允许修改 tenant_id")

    local.add_exception_handler(TenantScopeError, tenant_scope_exception_handler)
    with TestClient(local) as local_client:
        response = local_client.get(path)
    assert response.status_code == 422
    assert response.json() == {"detail": "不允许修改 tenant_id"}


def test_core_update_cannot_change_tenant_id(
    guard_env: dict[str, uuid.UUID],
) -> None:
    with tenant_session(guard_env["tenant_id"]) as session:
        with pytest.raises(TenantScopeError):
            session.execute(
                update(Project)
                .where(Project.id == guard_env["project_id"])
                .values(tenant_id=default_tenant_id())
            )
        session.rollback()


def test_unwrapped_session_get_is_zero() -> None:
    from tests.ac_support import run_python

    result = run_python(["tools/check_tenant_scope.py", "--get"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "session.get 白名单外违规：0" in result.stdout


def test_cross_tenant_links_are_rejected(guard_env: dict[str, uuid.UUID]) -> None:
    tid = guard_env["tenant_id"]
    with tenant_session(tid) as session:
        with pytest.raises(IntegrityError):
            session.add(
                Task(
                    key=f"L{uuid.uuid4().hex[:6].upper()}-1",
                    project_id=guard_env["default_project_id"],
                    title="cross tenant project",
                )
            )
            session.commit()
        session.rollback()

        with pytest.raises(IntegrityError):
            session.add(
                TaskDepLink(
                    task_id=guard_env["task_id"],
                    depends_on_task_id=guard_env["default_task_id"],
                )
            )
            session.commit()
        session.rollback()


def test_owner_member_id_runtime_reads_and_api_compat() -> None:
    pattern = re.compile(r"\.owner_member_id\b")
    hits: list[str] = []
    for path in BACKEND_APP.rglob("*.py"):
        rel = path.relative_to(BACKEND_APP).as_posix()
        if rel.startswith(("alembic/versions/", "alembic_control/versions/")):
            continue
        if pattern.search(path.read_text(encoding="utf-8")):
            hits.append(rel)
    assert hits == []

    with engine.connect() as connection:
        columns = {col["name"] for col in inspect(connection).get_columns("user")}
    assert "owner_member_id" not in columns

    tenant = default_tenant()
    with Session(control_engine) as control:
        platform = control.exec(
            select(PlatformUser).where(
                PlatformUser.username == settings.FIRST_SUPERUSER
            )
        ).one()
        membership = control.get(TenantMembership, (platform.id, tenant.id))
        assert membership is not None
        expected_member = membership.member_id
    with TestClient(app) as client:
        response = client.post(
            "/api/auth/login",
            json={
                "username": settings.FIRST_SUPERUSER,
                "password": settings.FIRST_SUPERUSER_PASSWORD,
            },
        )
        assert response.status_code == 200, response.text
        body = response.json()
        if body.get("requires_tenant_selection"):
            assert (
                client.post(
                    "/api/auth/switch-tenant", json={"tenant_id": str(tenant.id)}
                ).status_code
                == 200
            )
            body = client.get("/api/auth/users/me").json()
        assert body["owner_member_id"] == str(expected_member)
        assert UserPublic.model_fields["owner_member_id"] is not None


def test_code_level_tenant_scoped_helpers(guard_env: dict[str, uuid.UUID]) -> None:
    from app import crud_domain, project_creation
    from app.models import Task as TaskModel

    tid = guard_env["tenant_id"]
    with tenant_session(tid) as session:
        project = session.get(Project, guard_env["project_id"])
        assert project is not None
        project_key = project.key
        assert crud_domain.project_key_taken(session, project_key) is True
        assert crud_domain.project_key_taken(session, "NEVER-TAKEN") is False
        generated = crud_domain.make_project_key(session, project.name)
        assert generated is not None and generated != project_key
        first = crud_domain.next_task_key(session, project)
        assert first.startswith(f"{project_key}-")
        assert crud_domain.next_task_order(session, project.id) > 0
        task = TaskModel(key=first, project_id=project.id, title="scoped", order=1024)
        session.add(task)
        session.commit()
        assert crud_domain.next_task_key(session, project) != first
        session.delete(task)
        session.commit()

    with tenant_session() as session:
        assert crud_domain.project_key_taken(session, project_key) is False
        assert (
            session.exec(select(TaskModel).where(TaskModel.key == first)).first()
            is None
        )

    member_id = guard_env["member_id"]
    assert (
        project_creation.nonce_for(member_id, f"{member_id}.{uuid.uuid4()}") is not None
    )
