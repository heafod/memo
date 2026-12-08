"""AC-9/11/12/13/19：开通、停用、删除/恢复、purge 与并发。"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import threading
import uuid
from datetime import UTC, datetime, timedelta
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event, text
from sqlmodel import Session, select

from app.control import lifecycle, provisioning
from app.control.db import control_engine
from app.control.models import (
    OperationLedger,
    PlatformUser,
    Tenant,
    TenantMembership,
    TenantRole,
    TenantSetting,
)
from app.core.config import settings
from app.core.db import engine
from app.main import app
from app.models import Member, Project, User
from tests.ac_support import (
    PASSWORD,
    business_count,
    control_count,
    create_platform_account,
    delete_tenant_rows,
    drop_platform_account,
)
from tests.multitenant import tenant_session

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = Path(__file__).resolve().parents[1]


def _cleanup_tenant(tenant_id: uuid.UUID, owner_id: uuid.UUID | None) -> None:
    with Session(control_engine) as control:
        tenant = control.get(Tenant, tenant_id)
        if tenant is not None and tenant.status != "purged":
            delete_tenant_rows(tenant_id)
    if owner_id is not None:
        drop_platform_account(owner_id)
    with Session(control_engine) as control:
        stored = control.get(Tenant, tenant_id)
        if stored is not None:
            control.delete(stored)
            control.commit()


def _platform_client() -> tuple[TestClient, PlatformUser]:
    admin = create_platform_account(
        username=f"ops-{uuid.uuid4().hex}@example.com",
        is_platform_admin=True,
    )
    client = TestClient(app)
    response = client.post(
        "/api/auth/login",
        json={"username": admin.username, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return client, admin


def _provision(
    client: TestClient, owner: PlatformUser, *, slug: str | None = None
) -> dict:
    response = client.post(
        "/api/tenants",
        json={
            "slug": slug or f"life-{uuid.uuid4().hex[:8]}",
            "name": "Lifecycle",
            "owner_username": owner.username,
            "retention_days": 30,
        },
    )
    assert response.status_code == 201, response.text
    return response.json()


def _owner_client(username: str) -> TestClient:
    client = TestClient(app)
    response = client.post(
        "/api/auth/login",
        json={"username": username, "password": PASSWORD},
    )
    assert response.status_code == 200, response.text
    return client


def test_provisioning_creates_data_only_tenant() -> None:
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    tenant: dict | None = None
    try:
        tenant = _provision(client, owner)
        assert tenant["status"] == "active"
        assert tenant["current_step"] is None
        tenant_id = uuid.UUID(tenant["id"])

        with Session(control_engine) as control:
            roles = {
                row.role
                for row in control.exec(
                    select(TenantRole).where(TenantRole.tenant_id == tenant_id)
                ).all()
            }
            setting = control.get(TenantSetting, (tenant_id, "workspace"))
            membership = control.exec(
                select(TenantMembership).where(TenantMembership.tenant_id == tenant_id)
            ).one()
            assert roles == {"Owner", "Admin", "Member", "Guest"}
            assert setting is not None and setting.value["name"] == "Lifecycle"
            assert membership.role == "Owner" and membership.status == "active"

        with tenant_session(tenant_id) as business:
            member = business.exec(
                select(Member).where(Member.tenant_id == tenant_id)
            ).one()
            user = business.get(User, owner.id)
            assert user is not None and user.username == owner.username
            assert membership.member_id == member.id

        owner_client = _owner_client(owner.username)
        me = owner_client.get("/api/auth/users/me")
        assert me.status_code == 200 and me.json()["tenant_id"] == tenant["id"]
        owner_client.close()

        duplicate = client.post(
            "/api/tenants",
            json={
                "slug": tenant["slug"],
                "name": "dup",
                "owner_username": owner.username,
            },
        )
        assert duplicate.status_code == 409, duplicate.text
        bad_slug = client.post(
            "/api/tenants",
            json={"slug": "Bad Slug!", "name": "x", "owner_username": owner.username},
        )
        assert bad_slug.status_code == 422, bad_slug.text
        bad_owner = client.post(
            "/api/tenants",
            json={
                "slug": f"life-{uuid.uuid4().hex[:8]}",
                "name": "x",
                "owner_username": f"missing-{uuid.uuid4().hex}@example.com",
            },
        )
        assert bad_owner.status_code == 422, bad_owner.text

        with engine.connect() as connection:
            named_databases = connection.execute(
                text(
                    "SELECT COUNT(*) FROM information_schema.SCHEMATA "
                    "WHERE SCHEMA_NAME LIKE :pattern"
                ),
                {"pattern": f"%{tenant['slug']}%"},
            ).scalar_one()
        assert named_databases == 0
    finally:
        if tenant is not None:
            _cleanup_tenant(uuid.UUID(tenant["id"]), owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def test_concurrent_provision_and_disable_are_serialized() -> None:
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    slug = f"race-{uuid.uuid4().hex[:8]}"

    def _attempt() -> bool:
        try:
            provisioning.provision_tenant(
                slug=slug,
                name="Race",
                owner_username=owner.username,
                operator=admin.username,
            )
            return True
        except provisioning.TenantProvisionError:
            return False

    try:
        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: _attempt(), range(2)))
        assert outcomes.count(True) == 1, outcomes

        with Session(control_engine) as control:
            tenant = control.exec(select(Tenant).where(Tenant.slug == slug)).one()
            tenant_id = tenant.id

        def _disable() -> bool:
            try:
                lifecycle.disable_tenant(tenant_id, operator=admin.username)
                return True
            except lifecycle.TenantLifecycleError:
                return False

        with ThreadPoolExecutor(max_workers=2) as pool:
            outcomes = list(pool.map(lambda _: _disable(), range(2)))
        assert outcomes.count(True) == 1, outcomes
        with Session(control_engine) as control:
            assert control.get(Tenant, tenant_id).status == "disabled"
    finally:
        with Session(control_engine) as control:
            tenant = control.exec(select(Tenant).where(Tenant.slug == slug)).first()
            tenant_id = tenant.id if tenant is not None else None
        if tenant_id is not None:
            _cleanup_tenant(tenant_id, owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def test_disable_blocks_membership_and_keeps_data() -> None:
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    tenant: dict | None = None
    try:
        tenant = _provision(client, owner)
        tenant_id = uuid.UUID(tenant["id"])
        with tenant_session(tenant_id) as business:
            project = Project(key=f"LIFE{uuid.uuid4().hex[:4].upper()}", name="keep")
            business.add(project)
            business.commit()
        owner_client = _owner_client(owner.username)
        assert owner_client.get("/api/auth/users/me").status_code == 200

        response = client.post(f"/api/tenants/{tenant_id}/disable")
        assert response.status_code == 200, response.text
        assert response.json()["status"] == "disabled"

        assert owner_client.get("/api/projects").status_code == 403
        assert (
            owner_client.post(
                "/api/auth/switch-tenant", json={"tenant_id": str(tenant_id)}
            ).status_code
            == 403
        )
        fresh = TestClient(app)
        assert (
            fresh.post(
                "/api/auth/login",
                json={"username": owner.username, "password": PASSWORD},
            ).status_code
            == 403
        )
        fresh.close()
        owner_client.close()

        assert business_count(tenant_id, "project") == 1
        with TestClient(app) as other:
            login = other.post(
                "/api/auth/login",
                json={
                    "username": settings.FIRST_SUPERUSER,
                    "password": settings.FIRST_SUPERUSER_PASSWORD,
                },
            )
            assert login.status_code == 200
            assert other.get("/api/projects").status_code == 200

        default_tenant = client.get("/api/tenants").json()
        default_id = next(
            item["id"] for item in default_tenant if item["slug"] == "default"
        )
        assert client.post(f"/api/tenants/{default_id}/disable").status_code == 403

        assert client.post(f"/api/tenants/{tenant_id}/enable").status_code == 200
        assert (
            _owner_client(owner.username).get("/api/auth/users/me").status_code == 200
        )
    finally:
        if tenant is not None:
            _cleanup_tenant(uuid.UUID(tenant["id"]), owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def test_delete_restore_and_purge_are_ops_only() -> None:
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    tenant: dict | None = None
    try:
        tenant = _provision(client, owner)
        tenant_id = uuid.UUID(tenant["id"])
        with tenant_session(tenant_id) as business:
            business.add(
                Project(key=f"PUR{uuid.uuid4().hex[:4].upper()}", name="purge")
            )
            business.commit()

        assert client.delete(f"/api/tenants/{tenant_id}").status_code == 403
        owner_client = _owner_client(owner.username)

        env = os.environ.copy()
        plan = subprocess.run(
            [
                sys.executable,
                "scripts/tenant_ops.py",
                "delete",
                "--tenant",
                str(tenant_id),
                "--operator",
                "alice",
                "--apply",
            ],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        assert plan.returncode != 0
        with Session(control_engine) as control:
            assert control.get(Tenant, tenant_id).status == "active"

        applied = subprocess.run(
            [
                sys.executable,
                "scripts/tenant_ops.py",
                "delete",
                "--tenant",
                str(tenant_id),
                "--operator",
                "alice",
                "--reviewer",
                "bob",
                "--apply",
            ],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        assert applied.returncode == 0, applied.stderr
        with Session(control_engine) as control:
            deleted = control.get(Tenant, tenant_id)
            assert deleted.status == "deleted"
            assert deleted.pre_delete_status == "active"
            membership = control.exec(
                select(TenantMembership).where(TenantMembership.tenant_id == tenant_id)
            ).one()
            assert membership.status in {"active", "revoked"}

        with TestClient(app) as blocked:
            assert (
                blocked.post(
                    "/api/auth/login",
                    json={"username": owner.username, "password": PASSWORD},
                ).status_code
                == 403
            )
        assert (
            owner_client.post(
                "/api/auth/switch-tenant", json={"tenant_id": str(tenant_id)}
            ).status_code
            == 404
        )
        owner_client.close()

        with Session(control_engine) as control:
            default_id = control.exec(
                select(Tenant.id).where(Tenant.slug == "default")
            ).one()
            with pytest.raises(lifecycle.DefaultTenantProtected):
                lifecycle.delete_tenant(default_id, operator="alice", reviewer="bob")

        restored = subprocess.run(
            [
                sys.executable,
                "scripts/tenant_ops.py",
                "restore",
                "--tenant",
                str(tenant_id),
                "--operator",
                "alice",
                "--reviewer",
                "bob",
                "--apply",
            ],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        assert restored.returncode == 0, restored.stderr
        with Session(control_engine) as control:
            row = control.get(Tenant, tenant_id)
            assert row.status == "active"
            assert row.deleted_at is None and row.pre_delete_status is None
        assert (
            _owner_client(owner.username).get("/api/auth/users/me").status_code == 200
        )

        lifecycle.delete_tenant(tenant_id, operator="alice", reviewer="bob")
        export_dir = REPO_ROOT / ".tmp" / f"purge-{uuid.uuid4().hex[:8]}"
        lifecycle.purge_tenant(
            tenant_id,
            operator="alice",
            reviewer="bob",
            export_dir=export_dir,
        )
        manifest_path = export_dir / str(tenant_id) / "manifest.json"
        assert manifest_path.exists()
        manifest_body = json.loads(manifest_path.read_text())
        assert manifest_body["tenant_id"] == str(tenant_id)
        for table in lifecycle.TENANT_DELETE_ORDER:
            assert business_count(tenant_id, table) == 0, table
        for table in lifecycle.CONTROL_TENANT_TABLES:
            assert control_count(tenant_id, table) == 0, table
        with Session(control_engine) as control:
            assert control.get(Tenant, tenant_id).status == "purged"
        with pytest.raises(lifecycle.TenantLifecycleError):
            lifecycle.purge_tenant(
                tenant_id, operator="alice", reviewer="bob", export_dir=export_dir
            )

        default_client = TestClient(app)
        assert (
            default_client.post(
                "/api/auth/login",
                json={
                    "username": settings.FIRST_SUPERUSER,
                    "password": settings.FIRST_SUPERUSER_PASSWORD,
                },
            ).status_code
            == 200
        )
        seeded_project = default_client.post(
            "/api/projects",
            json={"key": f"DEF{uuid.uuid4().hex[:5].upper()}", "name": "default seed"},
        )
        assert seeded_project.status_code == 201, seeded_project.text
        seeded_task = default_client.post(
            "/api/tasks",
            json={
                "project_id": seeded_project.json()["id"],
                "title": "default seed task",
            },
        )
        assert seeded_task.status_code == 201, seeded_task.text

        with Session(control_engine) as control:
            default_id = control.exec(
                select(Tenant.id).where(Tenant.slug == "default")
            ).one()
            before_business = {
                table: business_count(default_id, table)
                for table in lifecycle.TENANT_DELETE_ORDER
            }
            before_control = {
                table: control_count(default_id, table)
                for table in lifecycle.CONTROL_TENANT_TABLES
            }
            assert any(before_business.values())
            with pytest.raises(lifecycle.DefaultTenantProtected):
                lifecycle.purge_tenant(
                    default_id,
                    operator="alice",
                    reviewer="bob",
                    export_dir=export_dir,
                )
            for table, count in before_business.items():
                assert business_count(default_id, table) == count, table
            for table, count in before_control.items():
                assert control_count(default_id, table) == count, table

        rejected = subprocess.run(
            [
                sys.executable,
                "scripts/tenant_ops.py",
                "purge",
                "--tenant",
                str(default_id),
                "--operator",
                "alice",
                "--reviewer",
                "bob",
                "--apply",
            ],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        assert rejected.returncode != 0
        assert "default" in (rejected.stdout + rejected.stderr)
        with Session(control_engine) as control:
            rejected_ledger = control.exec(
                select(OperationLedger).where(
                    OperationLedger.tenant_id == default_id,
                    OperationLedger.action == "purge",
                    OperationLedger.result == "rejected",
                )
            ).all()
            assert rejected_ledger
            for table, count in before_business.items():
                assert business_count(default_id, table) == count, table
            for table, count in before_control.items():
                assert control_count(default_id, table) == count, table
        default_client.delete(f"/api/projects/{seeded_project.json()['id']}")
        default_client.close()

        with Session(control_engine) as control:
            ledger = control.exec(
                select(OperationLedger).where(OperationLedger.tenant_id == tenant_id)
            ).all()
            assert ledger
            for row in ledger:
                assert owner.username not in (row.detail or "")
                assert "Lifecycle" not in (row.detail or "")
    finally:
        if tenant is not None:
            _cleanup_tenant(uuid.UUID(tenant["id"]), owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def test_restore_keeps_disabled_pre_delete_status() -> None:
    """AC-12：删除前为 disabled 的租户恢复后仍是 disabled，不自动复活。"""
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    tenant: dict | None = None
    try:
        tenant = _provision(client, owner)
        tenant_id = uuid.UUID(tenant["id"])
        lifecycle.disable_tenant(tenant_id, operator="alice")
        deleted = lifecycle.delete_tenant(
            tenant_id, operator="alice", reviewer="bob"
        )
        assert deleted.status == "deleted"
        assert deleted.pre_delete_status == "disabled"

        restored = lifecycle.restore_tenant(
            tenant_id, operator="alice", reviewer="bob"
        )
        assert restored.status == "disabled"
        with Session(control_engine) as control:
            row = control.get(Tenant, tenant_id)
            assert row.status == "disabled"
            assert row.deleted_at is None and row.pre_delete_status is None
            role_count = control_count(tenant_id, "tenant_role")
        assert role_count > 0

        with TestClient(app) as blocked:
            assert (
                blocked.post(
                    "/api/auth/login",
                    json={"username": owner.username, "password": PASSWORD},
                ).status_code
                == 403
            )
        assert lifecycle.enable_tenant(tenant_id, operator="alice").status == "active"
        refreshed = _owner_client(owner.username)
        assert refreshed.get("/api/auth/users/me").status_code == 200
        refreshed.close()
    finally:
        if tenant is not None:
            _cleanup_tenant(uuid.UUID(tenant["id"]), owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def test_purge_step_failure_is_retryable() -> None:
    """AC-13：业务行已删、控制库中途失败时状态仍 deleted，重试可完成 purge。"""
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    tenant: dict | None = None
    try:
        tenant = _provision(client, owner)
        tenant_id = uuid.UUID(tenant["id"])
        with tenant_session(tenant_id) as business:
            business.add(Project(key=f"RTY{uuid.uuid4().hex[:4].upper()}", name="retry"))
            business.commit()
        lifecycle.disable_tenant(tenant_id, operator="alice")
        lifecycle.delete_tenant(tenant_id, operator="alice", reviewer="bob")
        before = {
            table: business_count(tenant_id, table)
            for table in lifecycle.TENANT_DELETE_ORDER
        }
        assert any(before.values()), before
        assert control_count(tenant_id, "tenant_setting") > 0

        export_dir = REPO_ROOT / ".tmp" / f"purge-retry-{uuid.uuid4().hex[:8]}"
        state = {"raised": False}

        def _fail_on_control_setting(
            conn, cursor, statement, parameters, context, executemany
        ) -> None:
            if not state["raised"] and "delete from tenant_setting" in statement.lower():
                state["raised"] = True
                raise RuntimeError("injected purge failure")

        event.listen(control_engine, "before_cursor_execute", _fail_on_control_setting)
        try:
            with pytest.raises(RuntimeError):
                lifecycle.purge_tenant(
                    tenant_id,
                    operator="alice",
                    reviewer="bob",
                    export_dir=export_dir,
                )
        finally:
            event.remove(
                control_engine, "before_cursor_execute", _fail_on_control_setting
            )
        assert state["raised"]
        with Session(control_engine) as control:
            assert control.get(Tenant, tenant_id).status == "deleted"
        for table in lifecycle.TENANT_DELETE_ORDER:
            assert business_count(tenant_id, table) == 0, table
        assert control_count(tenant_id, "tenant_setting") > 0
        with Session(control_engine) as control:
            failed_ledger = control.exec(
                select(OperationLedger).where(
                    OperationLedger.tenant_id == tenant_id,
                    OperationLedger.action == "purge",
                    OperationLedger.result == "failed",
                )
            ).all()
            assert failed_ledger

        lifecycle.purge_tenant(
            tenant_id, operator="alice", reviewer="bob", export_dir=export_dir
        )
        for table in lifecycle.TENANT_DELETE_ORDER:
            assert business_count(tenant_id, table) == 0, table
        for table in lifecycle.CONTROL_TENANT_TABLES:
            assert control_count(tenant_id, table) == 0, table
        with Session(control_engine) as control:
            assert control.get(Tenant, tenant_id).status == "purged"
            success_ledger = control.exec(
                select(OperationLedger).where(
                    OperationLedger.tenant_id == tenant_id,
                    OperationLedger.action == "purge",
                    OperationLedger.result == "success",
                )
            ).all()
            assert success_ledger
    finally:
        if tenant is not None:
            _cleanup_tenant(uuid.UUID(tenant["id"]), owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def test_provision_main_db_failure_rolls_back_and_retries() -> None:
    """AC-9：主库 member 写入失败整体回滚、不进 active，补偿后同 slug 重试成功。"""
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    slug = f"fail-{uuid.uuid4().hex[:8]}"
    tenant_id: uuid.UUID | None = None

    def _fail_member_insert(
        conn, cursor, statement, parameters, context, executemany
    ) -> None:
        lowered = statement.lstrip().lower()
        if lowered.startswith(("insert into member", "insert into `member`")):
            raise RuntimeError("injected member insert failure")

    event.listen(engine, "before_cursor_execute", _fail_member_insert)
    try:
        with pytest.raises(provisioning.TenantProvisionError):
            provisioning.provision_tenant(
                slug=slug,
                name="Fail",
                owner_username=owner.username,
                operator=admin.username,
            )
    finally:
        event.remove(engine, "before_cursor_execute", _fail_member_insert)

    try:
        with Session(control_engine) as control:
            tenant = control.exec(select(Tenant).where(Tenant.slug == slug)).one()
            tenant_id = tenant.id
            assert tenant.status == "provisioning"
            assert tenant.current_step == "unexpected"
        assert control_count(tenant_id, "tenant_role") == 4
        assert control_count(tenant_id, "tenant_setting") == 1
        assert control_count(tenant_id, "tenant_membership") == 0
        with Session(engine) as business:
            assert business.get(User, owner.id) is None
            assert (
                business.exec(
                    select(Member).where(Member.tenant_id == tenant_id)
                ).all()
                == []
            )

        retried = provisioning.provision_tenant(
            slug=slug,
            name="Fail",
            owner_username=owner.username,
            operator=admin.username,
        )
        assert retried.status == "active"
        assert retried.current_step is None
        with Session(control_engine) as control:
            membership = control.exec(
                select(TenantMembership).where(TenantMembership.tenant_id == tenant_id)
            ).one()
            assert membership.status == "active" and membership.role == "Owner"
        with tenant_session(tenant_id) as business:
            assert business.get(User, owner.id) is not None
            member = business.exec(
                select(Member).where(Member.tenant_id == tenant_id)
            ).one()
            assert member.email == owner.username
    finally:
        if tenant_id is not None:
            _cleanup_tenant(tenant_id, owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def _make_crashed_tenant(
    monkeypatch: pytest.MonkeyPatch,
    *,
    slug: str,
    owner: PlatformUser,
    admin: PlatformUser,
) -> uuid.UUID:
    """模拟 tenant_row 已提交后硬崩：不写失败标记。"""
    original_seed = provisioning._seed_roles
    original_mark = provisioning._mark_failure

    def _boom(_tenant_id: uuid.UUID) -> None:
        raise RuntimeError("crash after tenant_row commit")

    monkeypatch.setattr(provisioning, "_seed_roles", _boom)
    monkeypatch.setattr(provisioning, "_mark_failure", lambda *_a, **_k: None)
    try:
        with pytest.raises(provisioning.TenantProvisionError):
            provisioning.provision_tenant(
                slug=slug,
                name="Crash",
                owner_username=owner.username,
                operator=admin.username,
            )
    finally:
        monkeypatch.setattr(provisioning, "_seed_roles", original_seed)
        monkeypatch.setattr(provisioning, "_mark_failure", original_mark)
    with Session(control_engine) as control:
        tenant = control.exec(select(Tenant).where(Tenant.slug == slug)).one()
        assert tenant.status == "provisioning"
        assert tenant.current_step == "tenant_row"
        return tenant.id


def _make_stale(tenant_id: uuid.UUID) -> None:
    with Session(control_engine) as control:
        tenant = control.get(Tenant, tenant_id)
        assert tenant is not None
        tenant.updated_at = datetime.now(UTC) - timedelta(
            seconds=provisioning.PROVISIONING_STALE_SECONDS + 5
        )
        control.add(tenant)
        control.commit()


def test_crashed_tenant_row_provisioning_can_resume(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-9 崩溃窗口：tenant_row 提交后崩溃，超时后同 slug 重试可续跑。"""
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    slug = f"crash-{uuid.uuid4().hex[:8]}"
    tenant_id: uuid.UUID | None = None
    try:
        tenant_id = _make_crashed_tenant(
            monkeypatch, slug=slug, owner=owner, admin=admin
        )

        with pytest.raises(provisioning.TenantProvisionError):
            provisioning.provision_tenant(
                slug=slug,
                name="Crash",
                owner_username=owner.username,
                operator=admin.username,
            )

        _make_stale(tenant_id)
        resumed = provisioning.provision_tenant(
            slug=slug,
            name="Crash",
            owner_username=owner.username,
            operator=admin.username,
        )
        assert resumed.status == "active" and resumed.current_step is None
        assert control_count(tenant_id, "tenant_role") == 4
        assert control_count(tenant_id, "tenant_setting") == 1
        assert control_count(tenant_id, "tenant_membership") == 1
        with tenant_session(tenant_id) as business:
            assert business.get(User, owner.id) is not None
            assert (
                business.exec(
                    select(Member).where(Member.tenant_id == tenant_id)
                ).one()
            ).email == owner.username
    finally:
        if tenant_id is not None:
            _cleanup_tenant(tenant_id, owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def test_crashed_tenant_row_provisioning_can_be_abandoned(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-9 崩溃窗口：tenant_row 崩溃可用 CLI 双人复核清理（审计留痕）。"""
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    slug = f"crash-{uuid.uuid4().hex[:8]}"
    tenant_id: uuid.UUID | None = None
    env = os.environ.copy()
    try:
        tenant_id = _make_crashed_tenant(
            monkeypatch, slug=slug, owner=owner, admin=admin
        )

        refused = subprocess.run(
            [
                sys.executable,
                "scripts/tenant_ops.py",
                "abandon",
                "--tenant",
                str(tenant_id),
                "--operator",
                "alice",
                "--reviewer",
                "bob",
                "--apply",
            ],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        assert refused.returncode != 0
        assert "进行中" in refused.stderr
        with Session(control_engine) as control:
            assert control.get(Tenant, tenant_id).status == "provisioning"

        _make_stale(tenant_id)
        abandoned = subprocess.run(
            [
                sys.executable,
                "scripts/tenant_ops.py",
                "abandon",
                "--tenant",
                str(tenant_id),
                "--operator",
                "alice",
                "--reviewer",
                "bob",
                "--apply",
            ],
            cwd=BACKEND_DIR,
            env=env,
            capture_output=True,
            text=True,
        )
        assert abandoned.returncode == 0, abandoned.stderr
        payload = json.loads(abandoned.stdout[abandoned.stdout.index("{") :])
        assert payload["deleted"] is True
        with Session(control_engine) as control:
            assert control.get(Tenant, tenant_id) is None
            ledger = control.exec(
                select(OperationLedger).where(
                    OperationLedger.tenant_id == tenant_id,
                    OperationLedger.action == "abandon",
                    OperationLedger.result == "success",
                )
            ).all()
            assert ledger
        for table in lifecycle.TENANT_DELETE_ORDER:
            assert business_count(tenant_id, table) == 0, table
        for table in lifecycle.CONTROL_TENANT_TABLES:
            assert control_count(tenant_id, table) == 0, table
    finally:
        if tenant_id is not None:
            with Session(control_engine) as control:
                stored = control.get(Tenant, tenant_id)
                if stored is not None:
                    delete_tenant_rows(tenant_id)
                    control.delete(stored)
                    control.commit()
        drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def test_concurrent_resume_claim_rejects_stale_snapshot(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-9 并发：两个请求同持 stale 快照，仅一个接管，另一个 409 且不重复 seed。"""
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    slug = f"crash-{uuid.uuid4().hex[:8]}"
    tenant_id: uuid.UUID | None = None
    barrier = threading.Barrier(2)
    results: list[object] = []
    try:
        tenant_id = _make_crashed_tenant(
            monkeypatch, slug=slug, owner=owner, admin=admin
        )
        _make_stale(tenant_id)
        original_resumable = provisioning.is_resumable

        def _sync_resumable(tenant: Tenant, *, now: object = None) -> bool:
            resumable = original_resumable(tenant, now=now)  # type: ignore[arg-type]
            try:
                barrier.wait(20)
            except threading.BrokenBarrierError:
                pass
            return resumable

        monkeypatch.setattr(provisioning, "is_resumable", _sync_resumable)

        def _resume() -> None:
            try:
                results.append(
                    provisioning.provision_tenant(
                        slug=slug,
                        name="Crash",
                        owner_username=owner.username,
                        operator=admin.username,
                    )
                )
            except provisioning.TenantProvisionError as exc:
                results.append(exc)

        workers = [
            threading.Thread(target=_resume, daemon=True) for _ in range(2)
        ]
        for worker in workers:
            worker.start()
        for worker in workers:
            worker.join(30)
            assert not worker.is_alive()

        conflicts = [item for item in results if isinstance(item, Exception)]
        tenants = [item for item in results if isinstance(item, Tenant)]
        assert len(conflicts) == 1, results
        assert isinstance(conflicts[0], provisioning.TenantProvisionError)
        assert conflicts[0].status_code == 409
        assert "状态已变化" in conflicts[0].message
        assert len(tenants) == 1 and tenants[0].status == "active"

        assert control_count(tenant_id, "tenant_role") == 4
        assert control_count(tenant_id, "tenant_setting") == 1
        assert control_count(tenant_id, "tenant_membership") == 1
        with tenant_session(tenant_id) as business:
            assert business.get(User, owner.id) is not None
            assert len(business.exec(select(Member)).all()) == 1
    finally:
        if tenant_id is not None:
            _cleanup_tenant(tenant_id, owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()


def test_abandon_rechecks_locked_row_and_refuses_after_activation(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """AC-9 并发：续跑 claim/activate 后，持 stale 快照的 abandon 必拒。"""
    client, admin = _platform_client()
    owner = create_platform_account(username=f"owner-{uuid.uuid4().hex}@example.com")
    slug = f"crash-{uuid.uuid4().hex[:8]}"
    tenant_id: uuid.UUID | None = None
    entered = threading.Event()
    release = threading.Event()
    outcome: dict[str, object] = {}
    try:
        tenant_id = _make_crashed_tenant(
            monkeypatch, slug=slug, owner=owner, admin=admin
        )
        _make_stale(tenant_id)
        with Session(control_engine) as control:
            stale = control.get(Tenant, tenant_id)
            assert stale is not None
            control.expunge(stale)
        monkeypatch.setattr(lifecycle, "find_tenant", lambda _ref: stale)
        before_resume = {
            table: business_count(tenant_id, table)
            for table in lifecycle.TENANT_DELETE_ORDER
        }

        original_seed = provisioning._seed_roles

        def _blocking_seed(tid: uuid.UUID) -> None:
            entered.set()
            assert release.wait(20), "并发用例等待续跑释放超时"
            original_seed(tid)

        monkeypatch.setattr(provisioning, "_seed_roles", _blocking_seed)

        def _resume() -> None:
            try:
                outcome["tenant"] = provisioning.provision_tenant(
                    slug=slug,
                    name="Crash",
                    owner_username=owner.username,
                    operator=admin.username,
                )
            except Exception as exc:
                outcome["error"] = exc

        worker = threading.Thread(target=_resume, daemon=True)
        worker.start()
        assert entered.wait(20), "续跑未进入 seed 阶段"

        with pytest.raises(lifecycle.TenantLifecycleError):
            lifecycle.abandon_tenant(tenant_id, operator="alice", reviewer="bob")
        with Session(control_engine) as control:
            assert control.get(Tenant, tenant_id).status == "provisioning"
        for table in lifecycle.TENANT_DELETE_ORDER:
            assert business_count(tenant_id, table) == before_resume[table], table

        release.set()
        worker.join(30)
        assert not worker.is_alive()
        assert "error" not in outcome, outcome.get("error")

        after_activate = {
            table: business_count(tenant_id, table)
            for table in lifecycle.TENANT_DELETE_ORDER
        }
        with pytest.raises(lifecycle.TenantLifecycleError):
            lifecycle.abandon_tenant(tenant_id, operator="alice", reviewer="bob")
        with Session(control_engine) as control:
            stored = control.get(Tenant, tenant_id)
            assert stored is not None and stored.status == "active"
            rejected = control.exec(
                select(OperationLedger).where(
                    OperationLedger.tenant_id == tenant_id,
                    OperationLedger.action == "abandon",
                    OperationLedger.result == "rejected",
                )
            ).all()
            assert len(rejected) == 2
        for table in lifecycle.TENANT_DELETE_ORDER:
            assert business_count(tenant_id, table) == after_activate[table], table
        assert control_count(tenant_id, "tenant_role") == 4
        assert control_count(tenant_id, "tenant_setting") == 1
        assert control_count(tenant_id, "tenant_membership") == 1
        with tenant_session(tenant_id) as business:
            assert business.get(User, owner.id) is not None
            assert len(business.exec(select(Member)).all()) == 1
    finally:
        release.set()
        if tenant_id is not None:
            _cleanup_tenant(tenant_id, owner.id)
        else:
            drop_platform_account(owner.id)
        drop_platform_account(admin.id)
        client.close()
