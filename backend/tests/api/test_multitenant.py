"""多租户第一刀验收：两租户夹具、会话切换、隔离与角色矩阵。

第二租户使用独立业务库（``<test_db>_t2``），仅在测试进程内建表/销毁；
控制面登记真实 tenant/membership 行，请求链路与生产一致。
"""

from __future__ import annotations

import uuid
from collections.abc import Generator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, create_engine
from sqlalchemy.engine.url import make_url
from sqlmodel import Session, SQLModel, select

from app.control import crud as control_crud
from app.control.db import control_engine
from app.control.models import PlatformUser, Tenant, TenantMembership
from app.core.config import settings
from app.core.db import engine
from app.core.security import SESSION_COOKIE_NAME, get_password_hash
from app.main import app
from app.models import Member, User
from app.tenancy import registry
from tests.multitenant import (
    create_account,
    create_tenant,
    default_tenant,
    delete_account,
)
from tests.mysql_isolation import drop_isolated_database, ensure_isolated_database

PASSWORD = "Tenant-Test-Passw0rd-1"


@dataclass(frozen=True)
class TenantEnv:
    tenant: Tenant
    engine: Engine
    db_name: str


def _login(client: TestClient, username: str, password: str = PASSWORD) -> None:
    resp = client.post(
        "/api/auth/login", json={"username": username, "password": password}
    )
    assert resp.status_code == 200, resp.text


@pytest.fixture(scope="session")
def tenant_two(_prepare_test_db: None) -> Generator[TenantEnv]:
    base = make_url(str(settings.DATABASE_URL))
    db_name = f"{base.database}_t2"
    drop_isolated_database(str(settings.DATABASE_URL), db_name)
    ensure_isolated_database(str(settings.DATABASE_URL), db_name)
    second = create_engine(
        base.set(database=db_name), pool_pre_ping=True, pool_size=2, max_overflow=1
    )
    SQLModel.metadata.create_all(second)
    tenant = create_tenant(slug="second", name="Second", db_name=db_name)
    yield TenantEnv(tenant=tenant, engine=second, db_name=db_name)
    registry.clear()
    second.dispose()
    with Session(control_engine) as session:
        rows = session.exec(
            select(TenantMembership).where(TenantMembership.tenant_id == tenant.id)
        ).all()
        for row in rows:
            session.delete(row)
        stored = session.get(Tenant, tenant.id)
        if stored is not None:
            session.delete(stored)
        session.commit()
    drop_isolated_database(str(settings.DATABASE_URL), db_name)


@dataclass
class Account:
    user_id: uuid.UUID
    username: str
    tenant: TenantEnv


@pytest.fixture
def make_account(tenant_two: TenantEnv) -> Generator:
    created: list[Account] = []

    def _make(role: str = "Owner") -> Account:
        member = Member(
            name=f"T2 {role}", email=f"t2-{uuid.uuid4().hex}@example.com", role=role
        )
        with Session(tenant_two.engine) as session:
            session.add(member)
            session.commit()
            session.refresh(member)
            member_id = member.id
        username = f"t2-{uuid.uuid4().hex}@example.com"
        user_id = create_account(
            username=username,
            password=PASSWORD,
            member_id=member_id,
            role=role,
            tenant=tenant_two.tenant,
            business_engine=tenant_two.engine,
        )
        account = Account(user_id=user_id, username=username, tenant=tenant_two)
        created.append(account)
        return account

    yield _make
    for account in created:
        delete_account(account.user_id, tenant_two.engine)


def _t1_admin() -> tuple[str, str]:
    return settings.FIRST_SUPERUSER, settings.FIRST_SUPERUSER_PASSWORD


def test_tenant1_migration_mirror_preserves_identity() -> None:  # AC-8
    tenant = default_tenant()
    with Session(control_engine) as control:
        platform = control.exec(
            select(PlatformUser).where(
                PlatformUser.username == settings.FIRST_SUPERUSER
            )
        ).one()
        membership = control.get(TenantMembership, (platform.id, tenant.id))
        assert membership is not None and membership.role == "Owner"
    with Session(engine) as business:
        user = business.get(User, platform.id)
        assert user is not None
        assert user.username == settings.FIRST_SUPERUSER
        assert user.hashed_password == "!"
        assert membership.member_id == user.owner_member_id
        assert business.exec(select(User).where(User.id == user.id)).one() is not None


def test_read_write_isolation_between_tenants(
    make_account, authed_client: TestClient
) -> None:
    account = make_account("Owner")
    key = f"MT{uuid.uuid4().hex[:6].upper()}"
    created = authed_client.post(
        "/api/projects", json={"key": key, "name": "Tenant one project"}
    )
    assert created.status_code == 201, created.text
    project_id = created.json()["id"]
    try:
        with TestClient(app) as other:
            _login(other, account.username)
            projects = other.get("/api/projects")
            assert projects.status_code == 200
            assert all(row["id"] != project_id for row in projects.json())
            patched = other.patch(
                f"/api/projects/{project_id}", json={"name": "stolen"}
            )
            assert patched.status_code == 404
            assert patched.json() == {"detail": "项目不存在"}
            snapshot = other.get("/api/snapshot")
            assert snapshot.status_code == 200
            assert all(row["id"] != project_id for row in snapshot.json()["projects"])

            missing = uuid.uuid4()
            assert (
                other.patch(f"/api/projects/{missing}", json={"name": "x"}).status_code,
                other.patch(f"/api/projects/{missing}", json={"name": "x"}).json(),
            ) == (patched.status_code, patched.json())
    finally:
        assert authed_client.delete(f"/api/projects/{project_id}").status_code == 204


def test_multi_tenant_login_switch_and_tamper(tenant_two: TenantEnv) -> None:
    admin, admin_password = _t1_admin()
    with Session(engine) as business, Session(control_engine) as control:
        admin_user = business.exec(select(User).where(User.username == admin)).one()
        admin_id = admin_user.id
        membership_two = TenantMembership(
            user_id=admin_id,
            tenant_id=tenant_two.tenant.id,
            member_id=uuid.uuid4(),
            role="Guest",
        )
        control.add(membership_two)
        control.commit()
        guest_member_id = membership_two.member_id
    try:
        with Session(tenant_two.engine) as second:
            second.add(
                Member(
                    id=guest_member_id,
                    name="Guest",
                    email="guest@t2.test",
                    role="Guest",
                )
            )
            second.add(
                User(
                    id=admin_id,
                    username=admin,
                    hashed_password="!",
                    owner_member_id=guest_member_id,
                )
            )
            second.commit()
        with TestClient(app) as client:
            resp = client.post(
                "/api/auth/login", json={"username": admin, "password": admin_password}
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["requires_tenant_selection"] is True
            assert {row["slug"] for row in body["tenants"]} == {"default", "second"}
            assert client.get("/api/auth/users/me").status_code == 401

            switched = client.post(
                "/api/auth/switch-tenant", json={"tenant_id": str(tenant_two.tenant.id)}
            )
            assert switched.status_code == 200, switched.text
            assert switched.json()["tenant_id"] == str(tenant_two.tenant.id)
            me = client.get("/api/auth/users/me")
            assert me.status_code == 200 and me.json()["role"] == "Guest"
            assert client.get("/api/snapshot").status_code == 200

            assert (
                client.post(
                    "/api/auth/switch-tenant", json={"tenant_id": str(uuid.uuid4())}
                ).status_code
                == 403
            )
            client.cookies.clear()
            client.cookies.set(SESSION_COOKIE_NAME, "tampered-cookie")
            assert client.get("/api/auth/users/me").status_code == 401
    finally:
        with Session(control_engine) as control:
            row = control.get(TenantMembership, (admin_id, tenant_two.tenant.id))
            if row is not None:
                control.delete(row)
                control.commit()
        with Session(tenant_two.engine) as second:
            mirror = second.get(User, admin_id)
            if mirror is not None:
                second.delete(mirror)
                second.commit()
            member = second.get(Member, guest_member_id)
            if member is not None:
                second.delete(member)
                second.commit()


def test_cross_tenant_role_is_independent(tenant_two: TenantEnv) -> None:
    admin, admin_password = _t1_admin()
    with Session(engine) as business, Session(control_engine) as control:
        admin_id = business.exec(select(User).where(User.username == admin)).one().id
        member_id = uuid.uuid4()
        control.add(
            TenantMembership(
                user_id=admin_id,
                tenant_id=tenant_two.tenant.id,
                member_id=member_id,
                role="Guest",
            )
        )
        control.commit()
        member_id = control.get(
            TenantMembership, (admin_id, tenant_two.tenant.id)
        ).member_id
    try:
        with Session(tenant_two.engine) as second:
            second.add(
                Member(id=member_id, name="Guest", email="guest2@t2.test", role="Guest")
            )
            second.add(
                User(
                    id=admin_id,
                    username=admin,
                    hashed_password="!",
                    owner_member_id=member_id,
                )
            )
            second.commit()
        with TestClient(app) as client:
            assert (
                client.post(
                    "/api/auth/login",
                    json={"username": admin, "password": admin_password},
                ).json()["requires_tenant_selection"]
                is True
            )
            assert (
                client.post(
                    "/api/auth/switch-tenant",
                    json={"tenant_id": str(tenant_two.tenant.id)},
                ).status_code
                == 200
            )
            denied = client.post(
                "/api/projects",
                json={"key": f"G{uuid.uuid4().hex[:6].upper()}", "name": "guest"},
            )
            assert denied.status_code == 403, denied.text

            assert (
                client.post(
                    "/api/auth/switch-tenant",
                    json={"tenant_id": str(default_tenant().id)},
                ).status_code
                == 200
            )
            created = client.post(
                "/api/projects",
                json={"key": f"O{uuid.uuid4().hex[:6].upper()}", "name": "owner"},
            )
            assert created.status_code == 201, created.text
            client.delete(f"/api/projects/{created.json()['id']}")
    finally:
        with Session(control_engine) as control:
            row = control.get(TenantMembership, (admin_id, tenant_two.tenant.id))
            if row is not None:
                control.delete(row)
                control.commit()
        with Session(tenant_two.engine) as second:
            mirror = second.get(User, admin_id)
            if mirror is not None:
                second.delete(mirror)
                second.commit()
            member = second.get(Member, member_id)
            if member is not None:
                second.delete(member)
                second.commit()


def test_guest_and_member_role_matrix(make_account) -> None:
    guest = make_account("Guest")
    member = make_account("Member")
    admin = make_account("Admin")
    with TestClient(app) as client:
        _login(client, guest.username)
        assert client.get("/api/projects").status_code == 200
        assert (
            client.post(
                "/api/projects",
                json={"key": f"X{uuid.uuid4().hex[:6].upper()}", "name": "x"},
            ).status_code
            == 403
        )
    with TestClient(app) as client:
        _login(client, member.username)
        created = client.post(
            "/api/projects",
            json={"key": f"M{uuid.uuid4().hex[:6].upper()}", "name": "member"},
        )
        assert created.status_code == 201, created.text
        assert client.delete(f"/api/projects/{created.json()['id']}").status_code == 403
    with TestClient(app) as client:
        _login(client, admin.username)
        created = client.post(
            "/api/projects",
            json={"key": f"A{uuid.uuid4().hex[:6].upper()}", "name": "admin"},
        )
        assert created.status_code == 201, created.text
        assert client.delete(f"/api/projects/{created.json()['id']}").status_code == 204


def test_membership_revocation_invalidates_session(
    tenant_two: TenantEnv, make_account
) -> None:
    account = make_account("Member")
    with TestClient(app) as client:
        _login(client, account.username)
        assert client.get("/api/auth/users/me").status_code == 200
        with Session(control_engine) as control:
            membership = control.get(
                TenantMembership, (account.user_id, tenant_two.tenant.id)
            )
            assert membership is not None
            control_crud.revoke_membership(control, membership)
        assert client.get("/api/auth/users/me").status_code == 401


def test_password_change_invalidates_old_cookie(make_account) -> None:
    account = make_account("Member")
    new_password = "Tenant-New-Passw0rd-2"
    with TestClient(app) as client:
        _login(client, account.username)
        resp = client.post(
            "/api/auth/password",
            json={"old_password": PASSWORD, "new_password": new_password},
        )
        assert resp.status_code == 200, resp.text
        assert client.get("/api/auth/users/me").status_code == 401
    with TestClient(app) as fresh:
        _login(fresh, account.username, new_password)
        assert fresh.get("/api/auth/users/me").status_code == 200


def test_mirror_membership_mismatch_is_rejected(
    tenant_two: TenantEnv, make_account
) -> None:
    account = make_account("Member")
    with Session(tenant_two.engine) as business:
        other = Member(name="Other", email="other@t2.test", role="Member")
        business.add(other)
        business.commit()
        business.refresh(other)
        user = business.get(User, account.user_id)
        assert user is not None
        user.owner_member_id = other.id
        business.add(user)
        business.commit()
    with TestClient(app) as client:
        _login(client, account.username)
        assert client.get("/api/auth/users/me").status_code == 401


def test_platform_admin_without_membership_is_denied() -> None:
    username = f"platform-{uuid.uuid4().hex}@example.com"
    with Session(control_engine) as control:
        control.add(
            PlatformUser(
                username=username,
                hashed_password=get_password_hash(PASSWORD),
                is_platform_admin=True,
            )
        )
        control.commit()
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/auth/login", json={"username": username, "password": PASSWORD}
            )
            assert resp.status_code == 403
            assert resp.json()["detail"] == "该账号未加入任何租户"
    finally:
        with Session(control_engine) as control:
            row = control.exec(
                select(PlatformUser).where(PlatformUser.username == username)
            ).first()
            if row is not None:
                control.delete(row)
                control.commit()
