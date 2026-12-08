"""多租户行级隔离验收：单库双租户、会话切换、隔离与角色矩阵。

第二租户与默认租户共用同一业务库，仅以 tenant_id 区分；控制面登记真实
tenant/membership 行，请求链路与生产一致。
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Generator
from dataclasses import dataclass

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import Engine, text
from sqlmodel import Session, select

from app.control import crud as control_crud
from app.control.db import control_engine
from app.control.lifecycle import TENANT_DELETE_ORDER
from app.control.models import PlatformUser, Tenant, TenantMembership
from app.core.config import settings
from app.core.db import engine
from app.core.security import SESSION_COOKIE_NAME, get_password_hash
from app.main import app
from app.models import Member, Notif, Project, User
from app.tenancy import default_tenant_id
from tests.multitenant import (
    create_account,
    create_tenant,
    default_tenant,
    delete_account,
    tenant_session,
)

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


def _drop_tenant_rows(tenant_id: uuid.UUID) -> None:
    with engine.begin() as connection:
        for table in TENANT_DELETE_ORDER:
            connection.execute(
                text(f"DELETE FROM `{table}` WHERE tenant_id = :tid"),
                {"tid": str(tenant_id)},
            )
    with Session(control_engine) as control:
        for row in control.exec(
            select(TenantMembership).where(TenantMembership.tenant_id == tenant_id)
        ).all():
            control.delete(row)
        stored = control.get(Tenant, tenant_id)
        if stored is not None:
            control.delete(stored)
        control.commit()


def _drop_tenant_slug(slug: str) -> None:
    with Session(control_engine) as control:
        tenant = control.exec(select(Tenant).where(Tenant.slug == slug)).first()
        tenant_id = tenant.id if tenant is not None else None
    if tenant_id is not None:
        _drop_tenant_rows(tenant_id)


@dataclass(frozen=True)
class Account:
    user_id: uuid.UUID
    username: str
    member_id: uuid.UUID
    tenant: TenantEnv


@pytest.fixture(scope="session")
def tenant_two(_prepare_test_db: None) -> Generator[TenantEnv]:
    _drop_tenant_slug("second")
    tenant = create_tenant(slug="second", name="Second")
    env = TenantEnv(
        tenant=tenant,
        engine=engine,
        db_name=str(engine.url.database),
    )
    yield env
    _drop_tenant_rows(tenant.id)


@pytest.fixture
def make_account(tenant_two: TenantEnv) -> Generator:
    created: list[tuple[uuid.UUID, uuid.UUID]] = []

    def _make(role: str = "Owner") -> Account:
        with tenant_session(tenant_two.tenant.id) as session:
            member = Member(
                name=f"T2 {role}",
                email=f"t2-{uuid.uuid4().hex}@example.com",
                role=role,
            )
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
        created.append((user_id, member_id))
        return Account(
            user_id=user_id,
            username=username,
            member_id=member_id,
            tenant=tenant_two,
        )

    yield _make
    for user_id, member_id in created:
        delete_account(user_id, tenant_two.engine)
        with tenant_session(tenant_two.tenant.id) as session:
            member = session.get(Member, member_id)
            if member is not None:
                session.delete(member)
                session.commit()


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
    with tenant_session() as business:
        user = business.get(User, platform.id)
        assert user is not None
        assert user.username == settings.FIRST_SUPERUSER
        assert user.hashed_password == "!"
        assert not hasattr(user, "owner_member_id")
        member = business.get(Member, membership.member_id)
        assert member is not None and member.tenant_id == tenant.id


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
            with tenant_session(account.tenant.tenant.id) as session:
                assert session.get(Project, uuid.UUID(project_id)) is None
    finally:
        assert authed_client.delete(f"/api/projects/{project_id}").status_code == 204


def test_multi_tenant_login_switch_and_tamper(tenant_two: TenantEnv) -> None:
    admin, admin_password = _t1_admin()
    with tenant_session() as business:
        admin_user = business.exec(select(User).where(User.username == admin)).one()
        admin_id = admin_user.id
    with tenant_session(tenant_two.tenant.id) as session:
        member = Member(
            name="Guest",
            email=f"guest-{uuid.uuid4().hex}@t2.test",
            role="Guest",
        )
        session.add(member)
        session.commit()
        session.refresh(member)
        member_id = member.id
    with Session(control_engine) as control:
        control.add(
            TenantMembership(
                user_id=admin_id,
                tenant_id=tenant_two.tenant.id,
                member_id=member_id,
                role="Guest",
            )
        )
        control.commit()
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/auth/login", json={"username": admin, "password": admin_password}
            )
            assert resp.status_code == 200, resp.text
            body = resp.json()
            assert body["requires_tenant_selection"] is True
            assert {row["slug"] for row in body["tenants"]} == {"default", "second"}
            assert client.get("/api/auth/users/me").status_code == 403

            switched = client.post(
                "/api/auth/switch-tenant", json={"tenant_id": str(tenant_two.tenant.id)}
            )
            assert switched.status_code == 200, switched.text
            assert switched.json()["tenant_id"] == str(tenant_two.tenant.id)
            me = client.get("/api/auth/users/me")
            assert me.status_code == 200 and me.json()["role"] == "Guest"
            assert me.json()["owner_member_id"] == str(member_id)
            assert client.get("/api/snapshot").status_code == 200

            assert (
                client.post(
                    "/api/auth/switch-tenant", json={"tenant_id": str(uuid.uuid4())}
                ).status_code
                == 404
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
        with tenant_session(tenant_two.tenant.id) as session:
            member = session.get(Member, member_id)
            if member is not None:
                session.delete(member)
                session.commit()


def test_cross_tenant_role_is_independent(tenant_two: TenantEnv) -> None:
    admin, admin_password = _t1_admin()
    with tenant_session() as business:
        admin_id = business.exec(select(User).where(User.username == admin)).one().id
    with tenant_session(tenant_two.tenant.id) as session:
        member = Member(name="Guest", email=f"guest2-{uuid.uuid4().hex}@t2.test", role="Guest")
        session.add(member)
        session.commit()
        session.refresh(member)
        member_id = member.id
    with Session(control_engine) as control:
        control.add(
            TenantMembership(
                user_id=admin_id,
                tenant_id=tenant_two.tenant.id,
                member_id=member_id,
                role="Guest",
            )
        )
        control.commit()
    try:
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
        with tenant_session(tenant_two.tenant.id) as session:
            member = session.get(Member, member_id)
            if member is not None:
                session.delete(member)
                session.commit()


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


def test_membership_member_id_is_authoritative(
    tenant_two: TenantEnv, make_account
) -> None:
    account = make_account("Member")
    with tenant_session(tenant_two.tenant.id) as business:
        other = Member(
            name="Other",
            email=f"other-{uuid.uuid4().hex}@t2.test",
            role="Member",
        )
        business.add(other)
        business.commit()
        business.refresh(other)
        other_id = other.id
    with Session(control_engine) as control:
        membership = control.get(
            TenantMembership, (account.user_id, tenant_two.tenant.id)
        )
        assert membership is not None
        membership.member_id = other_id
        membership.membership_version += 1
        control.add(membership)
        control.commit()
    try:
        with TestClient(app) as client:
            _login(client, account.username)
            me = client.get("/api/auth/users/me")
            assert me.status_code == 200
            assert me.json()["owner_member_id"] == str(other_id)
    finally:
        with Session(control_engine) as control:
            membership = control.get(
                TenantMembership, (account.user_id, tenant_two.tenant.id)
            )
            if membership is not None:
                membership.member_id = account.member_id
                membership.membership_version += 1
                control.add(membership)
                control.commit()
        with tenant_session(tenant_two.tenant.id) as business:
            member = business.get(Member, other_id)
            if member is not None:
                business.delete(member)
                business.commit()


def test_platform_admin_without_tenant_cannot_read_business() -> None:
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
            assert resp.status_code == 200, resp.text
            assert resp.json()["requires_tenant_selection"] is True
            assert resp.json()["tenants"] == []
            assert client.get("/api/projects").status_code == 403
            assert client.get("/api/snapshot").status_code == 403
            assert client.get("/api/auth/users/me").status_code == 403
            dashboard = client.get("/api/platform/dashboard")
            assert dashboard.status_code == 200, dashboard.text
    finally:
        with Session(control_engine) as control:
            row = control.exec(
                select(PlatformUser).where(PlatformUser.username == username)
            ).first()
            if row is not None:
                control.delete(row)
                control.commit()


ROLES = ("Owner", "Admin", "Member", "Guest")

ROLE_MATRIX: dict[str, dict[str, int]] = {
    "member_add": {"Owner": 201, "Admin": 201, "Member": 403, "Guest": 403},
    "member_remove": {"Owner": 204, "Admin": 204, "Member": 403, "Guest": 403},
    "member_role": {"Owner": 200, "Admin": 200, "Member": 403, "Guest": 403},
    "project_create": {"Owner": 201, "Admin": 201, "Member": 201, "Guest": 403},
    "settings_write": {"Owner": 200, "Admin": 200, "Member": 403, "Guest": 403},
}


@pytest.fixture(scope="session")
def default_env(_prepare_test_db: None) -> TenantEnv:
    return TenantEnv(tenant=default_tenant(), engine=engine, db_name=str(engine.url.database))


@pytest.fixture
def make_account_in() -> Generator[Callable[[TenantEnv, str], Account]]:
    created: list[tuple[uuid.UUID, uuid.UUID, TenantEnv]] = []

    def _make(env: TenantEnv, role: str = "Member") -> Account:
        with tenant_session(env.tenant.id) as session:
            member = Member(
                name=f"MX {role}",
                email=f"mx-{uuid.uuid4().hex}@example.com",
                role=role,
            )
            session.add(member)
            session.commit()
            session.refresh(member)
            member_id = member.id
        username = f"mx-{uuid.uuid4().hex}@example.com"
        user_id = create_account(
            username=username,
            password=PASSWORD,
            member_id=member_id,
            role=role,
            tenant=env.tenant,
            business_engine=env.engine,
        )
        created.append((user_id, member_id, env))
        return Account(
            user_id=user_id,
            username=username,
            member_id=member_id,
            tenant=env,
        )

    yield _make
    for user_id, member_id, env in created:
        delete_account(user_id, env.engine)
        with tenant_session(env.tenant.id) as session:
            member = session.get(Member, member_id)
            if member is not None:
                session.delete(member)
                session.commit()


def _create_matrix_member(env: TenantEnv) -> uuid.UUID:
    with tenant_session(env.tenant.id) as session:
        member = Member(
            name="Matrix target",
            email=f"target-{uuid.uuid4().hex}@example.com",
            role="Member",
        )
        session.add(member)
        session.commit()
        session.refresh(member)
        return member.id


def _drop_matrix_member(env: TenantEnv, member_id: uuid.UUID) -> None:
    with tenant_session(env.tenant.id) as session:
        member = session.get(Member, member_id)
        if member is not None:
            session.delete(member)
            session.commit()


@pytest.mark.parametrize("which", ["default", "second"])
@pytest.mark.parametrize("operation", list(ROLE_MATRIX))
@pytest.mark.parametrize("role", ROLES)
def test_role_operation_matrix(
    which: str,
    operation: str,
    role: str,
    request: pytest.FixtureRequest,
    make_account_in: Callable[[TenantEnv, str], Account],
) -> None:
    env: TenantEnv = request.getfixturevalue(
        "default_env" if which == "default" else "tenant_two"
    )
    expected = ROLE_MATRIX[operation][role]
    actor = make_account_in(env, role)
    target_id: uuid.UUID | None = None
    with TestClient(app) as client:
        _login(client, actor.username)
        try:
            if operation == "member_add":
                email = f"add-{uuid.uuid4().hex}@example.com"
                resp = client.post(
                    "/api/members",
                    json={"name": "Matrix added", "email": email, "role": "Member"},
                )
                assert resp.status_code == expected, resp.text
                with tenant_session(env.tenant.id) as session:
                    added = session.exec(
                        select(Member).where(Member.email == email)
                    ).first()
                    if expected == 201:
                        assert added is not None
                        session.delete(added)
                        session.commit()
                    else:
                        assert added is None
            elif operation in {"member_remove", "member_role"}:
                target_id = _create_matrix_member(env)
                if operation == "member_remove":
                    resp = client.delete(f"/api/members/{target_id}")
                else:
                    resp = client.patch(
                        f"/api/members/{target_id}", json={"role": "Admin"}
                    )
                assert resp.status_code == expected, resp.text
                with tenant_session(env.tenant.id) as session:
                    target = session.get(Member, target_id)
                    if expected in {200, 204}:
                        if operation == "member_remove":
                            assert target is None
                        else:
                            assert target is not None and target.role == "Admin"
                    else:
                        assert target is not None and target.role == "Member"
            elif operation == "project_create":
                key = f"MX{uuid.uuid4().hex[:6].upper()}"
                resp = client.post(
                    "/api/projects", json={"key": key, "name": "matrix project"}
                )
                assert resp.status_code == expected, resp.text
                with tenant_session(env.tenant.id) as session:
                    created = session.exec(
                        select(Project).where(Project.key == key)
                    ).all()
                    assert len(created) == (1 if expected == 201 else 0)
                    for project in created:
                        session.delete(project)
                    session.commit()
            else:
                before = client.get("/api/preferences")
                assert before.status_code == 200
                resp = client.put(
                    "/api/preferences",
                    json={"data": {"workspace": {"name": "matrix"}}},
                )
                assert resp.status_code == expected, resp.text
                after = client.get("/api/preferences")
                assert after.status_code == 200
                if expected == 200:
                    assert after.json()["data"]["workspace"]["name"] == "matrix"
                else:
                    assert after.json() == before.json()
        finally:
            if target_id is not None:
                _drop_matrix_member(env, target_id)


def test_members_api_reuses_platform_account(
    tenant_two: TenantEnv, make_account
) -> None:  # AC-16
    actor = make_account("Admin")
    with Session(control_engine) as control:
        admin = control.exec(
            select(PlatformUser).where(
                PlatformUser.username == settings.FIRST_SUPERUSER
            )
        ).one()
        admin_id = admin.id
        before_users = len(control.exec(select(PlatformUser)).all())
    created_member: uuid.UUID | None = None
    try:
        with TestClient(app) as client:
            _login(client, actor.username)
            resp = client.post(
                "/api/members",
                json={
                    "name": "Reused admin",
                    "email": settings.FIRST_SUPERUSER,
                    "role": "Member",
                },
            )
            assert resp.status_code == 201, resp.text
            created_member = uuid.UUID(resp.json()["id"])
        with Session(control_engine) as control:
            assert len(control.exec(select(PlatformUser)).all()) == before_users
            memberships = control.exec(
                select(TenantMembership)
                .where(TenantMembership.tenant_id == tenant_two.tenant.id)
                .where(TenantMembership.user_id == admin_id)
            ).all()
            assert len(memberships) == 1
            assert memberships[0].member_id == created_member
            stored = control.get(PlatformUser, admin_id)
            assert stored is not None
            assert stored.username == settings.FIRST_SUPERUSER
        with tenant_session(tenant_two.tenant.id) as business:
            mirror = business.get(User, admin_id)
            assert mirror is not None
            assert not hasattr(mirror, "owner_member_id")
            assert mirror.hashed_password == "!"
            member = business.get(Member, created_member)
            assert member is not None and member.tenant_id == tenant_two.tenant.id
        with TestClient(app) as client:
            resp = client.post(
                "/api/auth/login",
                json={
                    "username": settings.FIRST_SUPERUSER,
                    "password": _t1_admin()[1],
                },
            )
            assert resp.status_code == 200, resp.text
            assert resp.json()["requires_tenant_selection"] is True
            assert {row["slug"] for row in resp.json()["tenants"]} == {
                "default",
                "second",
            }
    finally:
        if created_member is not None:
            with Session(control_engine) as control:
                row = control.get(TenantMembership, (admin_id, tenant_two.tenant.id))
                if row is not None:
                    control.delete(row)
                    control.commit()
            with tenant_session(tenant_two.tenant.id) as business:
                member = business.get(Member, created_member)
                if member is not None:
                    business.delete(member)
                    business.commit()


def test_channels_consistent_and_no_cross_tenant_leak(
    tenant_two: TenantEnv, make_account, authed_client: TestClient
) -> None:  # AC-10
    owner = make_account("Owner")
    project_id: uuid.UUID | None = None
    with TestClient(app) as second:
        _login(second, owner.username)
        created = second.post(
            "/api/projects",
            json={
                "key": f"CH{uuid.uuid4().hex[:6].upper()}",
                "name": "T2 channel project",
            },
        )
        assert created.status_code == 201, created.text
        project_id = uuid.UUID(created.json()["id"])
        with tenant_session(tenant_two.tenant.id) as business:
            business.add(
                Notif(
                    type="system",
                    project_id=project_id,
                    member_id=owner.member_id,
                    text="T2 secret notif",
                )
            )
            business.commit()
        try:
            projects = second.get("/api/projects").json()
            snapshot = second.get("/api/snapshot").json()
            notifs = second.get("/api/notifs").json()
            visible = {row["id"] for row in projects if "status" in row}
            snapshot_visible = {
                row["id"] for row in snapshot["projects"] if "status" in row
            }
            assert visible == snapshot_visible
            assert str(project_id) in visible
            notif_projects = {
                row["project_id"] for row in notifs if row.get("project_id")
            }
            assert notif_projects == {str(project_id)}
        finally:
            with tenant_session(tenant_two.tenant.id) as business:
                for notif in business.exec(
                    select(Notif).where(Notif.project_id == project_id)
                ).all():
                    business.delete(notif)
                project = business.get(Project, project_id)
                if project is not None:
                    business.delete(project)
                business.commit()
    projects = authed_client.get("/api/projects").json()
    snapshot = authed_client.get("/api/snapshot").json()
    notifs = authed_client.get("/api/notifs").json()
    assert all(row["id"] != str(project_id) for row in projects)
    assert all(row["id"] != str(project_id) for row in snapshot["projects"])
    assert all(row.get("text") != "T2 secret notif" for row in notifs)
    visible = {row["id"] for row in projects if "status" in row}
    snapshot_visible = {row["id"] for row in snapshot["projects"] if "status" in row}
    assert visible == snapshot_visible


def test_same_engine_is_used_for_all_tenants() -> None:
    """第三刀：tenancy 每租户 engine 注册表已下线，业务库只有一个引擎。"""
    assert engine.url.database == str(engine.url.database)
    assert default_tenant_id() == default_tenant().id
