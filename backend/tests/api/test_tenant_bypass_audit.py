"""AC-8 / AC-15 / AC-18：bypass 白名单与审计、聚合看板字段、平台账号边界。"""

from __future__ import annotations

import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import inspect, text
from sqlmodel import Session, select

from app.api.routes import platform as platform_routes
from app.control.db import control_engine
from app.control.models import (
    Tenant,
    TenantBypassAudit,
    TenantMembership,
)
from app.core.db import engine
from app.main import app
from app.models import Member, Project, User
from app.tenancy.bypass_whitelist import ALLOWED_BYPASS_CALLS
from tests.ac_support import (
    PASSWORD,
    create_platform_account,
    drop_platform_account,
    run_python,
    seed_full_tenant,
)
from tests.multitenant import create_tenant, tenant_session

DASHBOARD_FIELDS = {
    "tenant_id",
    "tenant_slug",
    "project_count",
    "open_task_count",
    "active_member_count",
    "last_activity_at",
    "storage_bytes",
    "as_of",
    "error_code",
}


@pytest.fixture
def metrics_tenant() -> Generator[dict[str, object]]:
    slug = f"metrics-{uuid.uuid4().hex[:8]}"
    tenant = create_tenant(slug=slug, name="Metrics")
    account = create_platform_account(
        username=f"metrics-{uuid.uuid4().hex}@example.com"
    )
    with Session(control_engine) as control:
        control.add(
            TenantMembership(
                user_id=account.id,
                tenant_id=tenant.id,
                member_id=account.id,
                role="Owner",
            )
        )
        control.commit()
    with tenant_session(tenant.id) as business:
        business.add(
            User(
                id=account.id,
                username=account.username,
                hashed_password="!",
            )
        )
        business.commit()
    rows = seed_full_tenant(tenant.id, user_id=account.id, tag="metrics")
    yield {"tenant": tenant, "account": account, "rows": rows}

    with engine.begin() as connection:
        for table in (
            "project_creation_intent",
            "task_dep_link",
            "project_member_link",
            "task_subtask_link",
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
        ):
            connection.execute(
                text(f"DELETE FROM `{table}` WHERE tenant_id = :tid"),
                {"tid": str(tenant.id)},
            )
    drop_platform_account(account.id)
    with Session(control_engine) as control:
        stored = control.get(Tenant, tenant.id)
        if stored is not None:
            control.delete(stored)
            control.commit()


def test_bypass_scanner_is_clean() -> None:
    result = run_python(["tools/check_tenant_scope.py", "--bypass"])
    assert result.returncode == 0, result.stdout + result.stderr
    assert "bypass/原生 SQL 白名单外违规：0" in result.stdout
    assert "通过：白名单外 0" in result.stdout
    assert "api/routes/platform.py" in ALLOWED_BYPASS_CALLS
    assert "control/provisioning.py" in ALLOWED_BYPASS_CALLS
    assert "control/lifecycle.py" in ALLOWED_BYPASS_CALLS


def test_dashboard_audit_fields_and_whitelist(
    metrics_tenant: dict[str, object],
) -> None:
    del metrics_tenant
    admin = create_platform_account(
        username=f"platform-{uuid.uuid4().hex}@example.com",
        is_platform_admin=True,
    )
    request_id = f"ac-{uuid.uuid4().hex}"
    try:
        with TestClient(app) as client:
            login = client.post(
                "/api/auth/login",
                json={"username": admin.username, "password": PASSWORD},
            )
            assert login.status_code == 200, login.text
            response = client.get(
                "/api/platform/dashboard", headers={"X-Request-ID": request_id}
            )
            assert response.status_code == 200, response.text
            body = response.json()
            assert set(body) == {"as_of", "tenants"}
            assert body["tenants"]
            for row in body["tenants"]:
                assert set(row) == DASHBOARD_FIELDS
                assert isinstance(row["tenant_id"], str)
                assert isinstance(row["tenant_slug"], str)
                assert row["as_of"]
                assert not {
                    "name",
                    "email",
                    "member_name",
                    "project_name",
                    "task_name",
                    "file_name",
                    "content",
                } & set(row)
    finally:
        pass
    with Session(control_engine) as control:
        audits = control.exec(
            select(TenantBypassAudit).where(TenantBypassAudit.request_id == request_id)
        ).all()
        assert len(audits) == 1
        audit = audits[0]
        assert audit.operator == admin.username
        assert audit.reason == "platform dashboard aggregate_only"
        assert audit.action == "platform_dashboard"
        assert audit.tenant_id is None
        assert audit.created_at is not None
    drop_platform_account(admin.id)


def test_single_tenant_failure_is_isolated(
    metrics_tenant: dict[str, object], monkeypatch: pytest.MonkeyPatch
) -> None:
    admin = create_platform_account(
        username=f"platform-{uuid.uuid4().hex}@example.com",
        is_platform_admin=True,
    )
    failing_tenant_id = metrics_tenant["tenant"].id
    original = platform_routes._tenant_metrics

    def flaky(tenant_id: uuid.UUID):
        if tenant_id == failing_tenant_id:
            raise RuntimeError("injected metric failure")
        return original(tenant_id)

    monkeypatch.setattr(platform_routes, "_tenant_metrics", flaky)
    try:
        with TestClient(app) as client:
            assert (
                client.post(
                    "/api/auth/login",
                    json={"username": admin.username, "password": PASSWORD},
                ).status_code
                == 200
            )
            response = client.get("/api/platform/dashboard")
            assert response.status_code == 200, response.text
            rows = {row["tenant_id"]: row for row in response.json()["tenants"]}
            failed = rows[str(failing_tenant_id)]
            assert failed["error_code"] == "query_failed"
            assert failed["project_count"] is None
            others = [row for tid, row in rows.items() if tid != str(failing_tenant_id)]
            assert others
            assert all(row["error_code"] is None for row in others)
            assert all(isinstance(row["project_count"], int) for row in others)
    finally:
        monkeypatch.setattr(platform_routes, "_tenant_metrics", original)
        drop_platform_account(admin.id)


def test_platform_session_cannot_read_business_detail() -> None:
    admin = create_platform_account(
        username=f"platform-{uuid.uuid4().hex}@example.com",
        is_platform_admin=True,
    )
    try:
        with engine.connect() as connection:
            project_id = connection.execute(
                text("SELECT id FROM project LIMIT 1")
            ).scalar_one()
        with TestClient(app) as client:
            login = client.post(
                "/api/auth/login",
                json={"username": admin.username, "password": PASSWORD},
            )
            assert login.status_code == 200, login.text
            assert login.json()["requires_tenant_selection"] is True
            assert login.json()["tenants"] == []
            assert client.get("/api/projects").status_code == 403
            assert client.get(f"/api/projects/{project_id}").status_code == 403
            assert client.get("/api/snapshot").status_code == 403
            assert client.get("/api/tasks").status_code == 403
            assert client.get("/api/platform/dashboard").status_code == 200
    finally:
        drop_platform_account(admin.id)


def test_platform_user_is_not_tenant_member() -> None:
    admin = create_platform_account(
        username=f"platform-{uuid.uuid4().hex}@example.com",
        is_platform_admin=True,
    )
    try:
        with Session(control_engine) as control:
            assert (
                control.exec(
                    select(TenantMembership).where(TenantMembership.user_id == admin.id)
                ).first()
                is None
            )
        with engine.connect() as connection:
            columns = {col["name"] for col in inspect(connection).get_columns("user")}
        assert "is_platform_admin" not in columns
        assert "session_version" not in columns
        assert "status" not in columns
        with Session(control_engine) as control:
            columns = {
                col["name"]
                for col in inspect(control.bind).get_columns("platform_user")
            }
        assert {"is_platform_admin", "session_version", "status"} <= columns
    finally:
        drop_platform_account(admin.id)


def test_bypass_audit_table_has_required_columns() -> None:
    with Session(control_engine) as control:
        columns = {
            col["name"]
            for col in inspect(control.bind).get_columns("tenant_bypass_audit")
        }
    assert {
        "operator",
        "tenant_id",
        "reason",
        "action",
        "request_id",
        "created_at",
    } <= columns
    with Session(engine) as business:
        assert business.exec(select(Project)).first() is not None  # 默认租户种子仍在
        assert business.exec(select(Member)).first() is not None
