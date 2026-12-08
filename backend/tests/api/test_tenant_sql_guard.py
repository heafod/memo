"""AC-23：完整路由矩阵下运行时 SQL 必须带 tenant_id 条件 / 绑定。"""

from __future__ import annotations

import io
import re
import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlmodel import Session, select

from app.control.db import control_engine
from app.control.models import Tenant, TenantMembership
from app.core.config import settings
from app.core.db import engine
from app.main import app
from app.models import Member, Notif
from app.tenancy.constants import TENANT_TABLE_NAMES
from tests.ac_support import PASSWORD, create_platform_account, drop_platform_account
from tests.multitenant import create_tenant, tenant_session

_TABLE_RE = re.compile(
    r"\b(" + "|".join(sorted(TENANT_TABLE_NAMES, key=len, reverse=True)) + r")\b",
    re.IGNORECASE,
)


def _tables(statement: str) -> set[str]:
    return {match.group(1).lower() for match in _TABLE_RE.finditer(statement)}


def _verb(statement: str) -> str:
    stripped = statement.strip()
    while stripped.startswith("/*"):
        end = stripped.find("*/")
        if end == -1:
            break
        stripped = stripped[end + 2 :].lstrip()
    return stripped.split(None, 1)[0].upper() if stripped else ""


_BIND_RE = r"(?:%s|%\([A-Za-z0-9_]+\)s)"
_TENANT_EQ_RE = re.compile(rf"\btenant_id\b`?\s*=\s*{_BIND_RE}", re.IGNORECASE)
_INSERT_RE = re.compile(
    r"INSERT\s+(?:IGNORE\s+)?INTO\s+`?(\w+)`?\s*\(([^)]*)\)\s*VALUES\s*(.+)",
    re.IGNORECASE | re.DOTALL,
)


def _where_tail(statement: str) -> str:
    parts = re.split(r"\bWHERE\b", statement, maxsplit=1, flags=re.IGNORECASE)
    return parts[1] if len(parts) == 2 else ""


def _strip_subqueries(statement: str) -> str:
    """移除括号内的子查询，避免 EXISTS/IN 子查询里的 tenant_id 冒充外层谓词。"""
    pieces: list[str] = []
    index = 0
    while index < len(statement):
        char = statement[index]
        if char != "(":
            pieces.append(char)
            index += 1
            continue
        depth = 1
        end = index + 1
        while end < len(statement) and depth:
            if statement[end] == "(":
                depth += 1
            elif statement[end] == ")":
                depth -= 1
            end += 1
        inner = statement[index + 1 : end - 1]
        if re.search(r"\bSELECT\b", inner, re.IGNORECASE):
            pieces.append(" ")
            index = end
        else:
            pieces.append(char)
            index += 1
    return "".join(pieces)


def _insert_has_tenant_bind(statement: str, parameters: object) -> bool:
    match = _INSERT_RE.search(statement)
    if match is None:
        return False
    columns = [column.strip().strip("`") for column in match.group(2).split(",")]
    if "tenant_id" not in columns:
        return False
    index = columns.index("tenant_id")
    binds = re.findall(_BIND_RE, match.group(3))
    if index >= len(binds) or parameters is None:
        return False
    placeholder = binds[index]
    rows: list[object]
    if (
        isinstance(parameters, (list, tuple))
        and parameters
        and isinstance(parameters[0], (list, tuple, dict))
    ):
        rows = list(parameters)
    else:
        rows = [parameters]
    for row in rows:
        if isinstance(row, dict):
            name = re.match(r"%\((\w+)\)s", placeholder)
            if name is None:
                return False
            value = row.get(name.group(1))
        else:
            values = list(row) if isinstance(row, (list, tuple)) else []
            if index >= len(values):
                return False
            value = values[index]
        if value is None:
            return False
    return True


def _has_tenant_condition(statement: str, verb: str, parameters: object) -> bool:
    if verb in {"INSERT", "REPLACE"}:
        return _insert_has_tenant_bind(statement, parameters)
    if verb in {"SELECT", "WITH", "UPDATE", "DELETE"}:
        outer = _strip_subqueries(_where_tail(statement))
        if re.search(r"\bOR\b", outer, re.IGNORECASE):
            return False
        return bool(_TENANT_EQ_RE.search(outer))
    return True


@pytest.fixture
def guard_matrix() -> Generator[dict[str, object]]:
    """准备会员/租户切换，并执行覆盖全部租户表的 HTTP 矩阵。"""
    template_tenant = create_tenant(
        slug=f"sqlguard-{uuid.uuid4().hex[:8]}", name="SQL Guard"
    )
    with tenant_session(template_tenant.id) as business:
        guest_member = Member(
            name="SQL Guard Guest",
            email=f"sqlguard-{uuid.uuid4().hex}@example.com",
            role="Guest",
        )
        business.add(guest_member)
        business.commit()
        business.refresh(guest_member)
        guest_member_id = guest_member.id
    with Session(control_engine) as control:
        admin = control.exec(
            select(
                __import__("app.control.models", fromlist=["PlatformUser"]).PlatformUser
            ).where(
                __import__(
                    "app.control.models", fromlist=["PlatformUser"]
                ).PlatformUser.username
                == settings.FIRST_SUPERUSER
            )
        ).one()
        control.add(
            TenantMembership(
                user_id=admin.id,
                tenant_id=template_tenant.id,
                member_id=guest_member_id,
                role="Guest",
            )
        )
        control.commit()
        admin_id = admin.id

    default_tenant_row = __import__(
        "tests.multitenant", fromlist=["default_tenant"]
    ).default_tenant()
    with Session(control_engine) as control:
        default_membership = control.get(
            TenantMembership, (admin_id, default_tenant_row.id)
        )
        assert default_membership is not None
        notif_member_id = default_membership.member_id

    violations: list[dict[str, object]] = []
    captured = {"statements": 0, "tables": set()}

    def listener(
        conn: object,
        cursor: object,
        statement: str,
        parameters: object,
        context: object,
        executemany: bool,
    ) -> None:
        del conn, cursor, context, executemany
        touched = _tables(statement)
        if not touched:
            return
        captured["statements"] = int(captured["statements"]) + 1
        captured["tables"] = set(captured["tables"]) | touched
        verb = _verb(statement)
        if verb not in {"SELECT", "WITH", "UPDATE", "DELETE", "INSERT", "REPLACE"}:
            return
        if not _has_tenant_condition(statement, verb, parameters):
            violations.append(
                {
                    "verb": verb,
                    "tables": sorted(touched),
                    "statement": statement[:600],
                    "parameters": repr(parameters)[:300],
                }
            )

    event.listen(engine, "before_cursor_execute", listener)
    created: dict[str, uuid.UUID] = {}
    try:
        with TestClient(app) as client:
            login = client.post(
                "/api/auth/login",
                json={
                    "username": settings.FIRST_SUPERUSER,
                    "password": settings.FIRST_SUPERUSER_PASSWORD,
                },
            )
            assert login.status_code == 200, login.text
            assert login.json()["requires_tenant_selection"] is True
            assert (
                client.post(
                    "/api/auth/switch-tenant",
                    json={"tenant_id": str(template_tenant.id)},
                ).status_code
                == 200
            )
            assert client.get("/api/auth/users/me").status_code == 200
            assert (
                client.post(
                    "/api/auth/switch-tenant",
                    json={"tenant_id": str(default_tenant_row.id)},
                ).status_code
                == 200
            )
            me = client.get("/api/auth/users/me").json()
            assert me["tenant_id"] == str(default_tenant_row.id)

            with tenant_session(default_tenant_row.id) as business:
                notif = Notif(
                    type="system",
                    member_id=notif_member_id,
                    text="sql guard notif",
                )
                business.add(notif)
                business.commit()
                business.refresh(notif)
                created["notif"] = notif.id

            assert client.get("/api/projects").status_code == 200
            project = client.post(
                "/api/projects",
                json={"key": f"SG{uuid.uuid4().hex[:6].upper()}", "name": "SQL Guard"},
            )
            assert project.status_code == 201, project.text
            created["project"] = uuid.UUID(project.json()["id"])
            assert client.get(f"/api/projects/{created['project']}").status_code == 200
            assert (
                client.patch(
                    f"/api/projects/{created['project']}", json={"name": "SQL Guard 2"}
                ).status_code
                == 200
            )

            task = client.post(
                "/api/tasks",
                json={
                    "project_id": str(created["project"]),
                    "title": "SQL Guard task",
                    "status": "todo",
                },
            )
            assert task.status_code == 201, task.text
            created["task"] = uuid.UUID(task.json()["id"])
            assert client.get(f"/api/tasks/{created['task']}").status_code == 200
            assert client.get("/api/tasks").status_code == 200
            assert (
                client.patch(
                    f"/api/tasks/{created['task']}",
                    json={"status": "progress"},
                ).status_code
                == 200
            )

            team = client.post("/api/teams", json={"name": "SQL Guard team"})
            assert team.status_code == 201, team.text
            created["team"] = uuid.UUID(team.json()["id"])
            assert client.get("/api/teams").status_code == 200
            assert (
                client.patch(
                    f"/api/teams/{created['team']}", json={"name": "SQL Guard team 2"}
                ).status_code
                == 200
            )

            member = client.post(
                "/api/members",
                json={
                    "name": "SQL Guard member",
                    "email": f"sqlguard-member-{uuid.uuid4().hex}@example.com",
                    "role": "Member",
                },
            )
            assert member.status_code == 201, member.text
            created["member"] = uuid.UUID(member.json()["id"])
            assert client.get(f"/api/members/{created['member']}").status_code == 200
            assert client.get("/api/members").status_code == 200
            assert (
                client.patch(
                    f"/api/members/{created['member']}", json={"title": "QA"}
                ).status_code
                == 200
            )

            comment = client.post(
                "/api/comments",
                json={"task_id": str(created["task"]), "text": "SQL Guard comment"},
            )
            assert comment.status_code == 201, comment.text
            created["comment"] = uuid.UUID(comment.json()["id"])
            assert (
                client.get(f"/api/comments?task_id={created['task']}").status_code
                == 200
            )
            assert (
                client.patch(
                    f"/api/comments/{created['comment']}", json={"text": "edited"}
                ).status_code
                == 200
            )
            assert (
                client.post(
                    f"/api/comments/{created['comment']}/reactions",
                    json={"emoji": "👍"},
                ).status_code
                == 200
            )
            assert (
                client.delete(f"/api/comments/{created['comment']}").status_code == 204
            )

            subtask = client.post(
                "/api/subtasks",
                json={"task_id": str(created["task"]), "title": "SQL Guard subtask"},
            )
            assert subtask.status_code == 201, subtask.text
            created["subtask"] = uuid.UUID(subtask.json()["id"])
            assert (
                client.patch(
                    f"/api/subtasks/{created['subtask']}", json={"done": True}
                ).status_code
                == 200
            )

            calendar_event = client.post(
                "/api/events",
                json={
                    "title": "SQL Guard event",
                    "date": "2026-12-22",
                    "project_id": str(created["project"]),
                },
            )
            assert calendar_event.status_code == 201, calendar_event.text
            created["event"] = uuid.UUID(calendar_event.json()["id"])
            assert (
                client.put(
                    f"/api/events/{created['event']}",
                    json={
                        "title": "SQL Guard event 2",
                        "date": "2026-12-23",
                        "project_id": str(created["project"]),
                    },
                ).status_code
                == 200
            )

            view = client.post(
                "/api/saved-views",
                json={
                    "project_id": str(created["project"]),
                    "name": "SQL Guard view",
                    "layout": "list",
                    "filters": [],
                },
            )
            assert view.status_code == 201, view.text
            created["view"] = uuid.UUID(view.json()["id"])
            assert (
                client.put(
                    f"/api/saved-views/{created['view']}",
                    json={
                        "name": "SQL Guard view 2",
                        "layout": "board",
                        "filters": [],
                    },
                ).status_code
                == 200
            )

            assert client.get("/api/preferences").status_code == 200
            assert (
                client.put(
                    "/api/preferences",
                    json={"data": {"sql_guard": True}},
                ).status_code
                == 200
            )

            upload = client.post(
                "/api/files",
                data={"project_id": str(created["project"])},
                files={"file": ("guard.txt", io.BytesIO(b"hello"), "text/plain")},
            )
            assert upload.status_code == 201, upload.text
            created["file"] = uuid.UUID(upload.json()["id"])
            assert (
                client.get(f"/api/files/{created['file']}/content").status_code == 200
            )
            assert (
                client.patch(
                    f"/api/files/{created['file']}", json={"name": "guard2.txt"}
                ).status_code
                == 200
            )

            assert client.get("/api/notifs").status_code == 200
            assert client.get(f"/api/notifs/{created['notif']}").status_code == 200
            assert (
                client.patch(
                    f"/api/notifs/{created['notif']}", json={"read": True}
                ).status_code
                == 200
            )
            assert client.post("/api/notifs/read-all").status_code == 200
            assert client.get("/api/snapshot").status_code == 200

            intent_id = f"{admin_id}.{uuid.uuid4()}"
            creation = client.post(
                f"/api/project-creations/{intent_id}",
                json={
                    "project": {
                        "key": f"SC{uuid.uuid4().hex[:6].upper()}",
                        "name": "SQL Guard creation",
                    },
                    "template_id": "blank",
                    "content_language": "zh",
                    "calendar_base_date": "2026-12-08",
                },
            )
            assert creation.status_code == 200, creation.text
            assert creation.json()["state"] == "succeeded"
            created["creation_project"] = uuid.UUID(creation.json()["project_id"])
            assert client.get(f"/api/project-creations/{intent_id}").status_code == 200
            assert (
                client.patch(
                    f"/api/project-creations/{intent_id}/order",
                    json={"order": 1.5, "mode": "explicit"},
                ).status_code
                == 204
            )

        platform_admin = create_platform_account(
            username=f"sqlguard-platform-{uuid.uuid4().hex}@example.com",
            is_platform_admin=True,
        )
        try:
            with TestClient(app) as platform_client:
                assert (
                    platform_client.post(
                        "/api/auth/login",
                        json={
                            "username": platform_admin.username,
                            "password": PASSWORD,
                        },
                    ).status_code
                    == 200
                )
                assert platform_client.get("/api/platform/dashboard").status_code == 200
        finally:
            drop_platform_account(platform_admin.id)
    finally:
        event.remove(engine, "before_cursor_execute", listener)
        with TestClient(app) as cleanup:
            cleanup.post(
                "/api/auth/login",
                json={
                    "username": settings.FIRST_SUPERUSER,
                    "password": settings.FIRST_SUPERUSER_PASSWORD,
                },
            )
            cleanup.post(
                "/api/auth/switch-tenant",
                json={"tenant_id": str(default_tenant_row.id)},
            )
            for key in ("creation_project", "project"):
                if key in created:
                    cleanup.delete(f"/api/projects/{created[key]}")
            if "member" in created:
                cleanup.delete(f"/api/members/{created['member']}")
            if "team" in created:
                cleanup.delete(f"/api/teams/{created['team']}")
            if "notif" in created:
                cleanup.delete(f"/api/notifs/{created['notif']}")
        with tenant_session(default_tenant_row.id) as business:
            for model, key in ((Notif, "notif"),):
                row = business.get(model, created.get(key))
                if row is not None:
                    business.delete(row)
                    business.commit()
        with Session(control_engine) as control:
            membership = control.get(TenantMembership, (admin_id, template_tenant.id))
            if membership is not None:
                control.delete(membership)
            tenant_row = control.get(Tenant, template_tenant.id)
            if tenant_row is not None:
                control.delete(tenant_row)
            control.commit()
        with tenant_session(template_tenant.id) as business:
            member = business.get(Member, guest_member_id)
            if member is not None:
                business.delete(member)
                business.commit()

    yield {"violations": violations, "captured": captured}


def test_guard_rejects_weak_tenant_predicates() -> None:
    tenant_id = str(uuid.uuid4())
    weak = [
        ("SELECT * FROM project WHERE tenant_id IS NOT NULL", "SELECT"),
        ("SELECT * FROM project WHERE tenant_id IS NULL", "SELECT"),
        ("SELECT * FROM project WHERE tenant_id = 1", "SELECT"),
        ("SELECT * FROM project WHERE 1=1 OR tenant_id = %s", "SELECT"),
        ("SELECT * FROM project WHERE tenant_id = %s OR 1=1", "SELECT"),
        (
            "SELECT * FROM project WHERE EXISTS "
            "(SELECT 1 FROM task WHERE task.tenant_id = %s)",
            "SELECT",
        ),
        ("UPDATE project SET name=%s WHERE tenant_id IS NOT NULL", "UPDATE"),
        ("DELETE FROM project WHERE tenant_id IN (%s)", "DELETE"),
        ("INSERT INTO project (id, name) VALUES (%s, %s)", "INSERT"),
    ]
    parameters: tuple[object, ...] = (tenant_id, tenant_id, tenant_id)
    for statement, verb in weak:
        assert not _has_tenant_condition(statement, verb, parameters), statement

    assert _has_tenant_condition(
        "SELECT * FROM project WHERE (project.tenant_id = %s)", "SELECT", (tenant_id,)
    )
    assert _has_tenant_condition(
        "SELECT * FROM project WHERE EXISTS "
        "(SELECT 1 FROM task WHERE task.project_id = project.id) "
        "AND tenant_id = %s",
        "SELECT",
        (tenant_id,),
    )
    assert _has_tenant_condition(
        "UPDATE project SET name=%s WHERE `tenant_id` = %(tenant_id_1)s",
        "UPDATE",
        {"name": "x", "tenant_id_1": tenant_id},
    )
    assert _has_tenant_condition(
        "INSERT INTO project (id, tenant_id, name) VALUES (%s, %s, %s)",
        "INSERT",
        ("id", tenant_id, "name"),
    )
    assert not _has_tenant_condition(
        "INSERT INTO project (id, tenant_id, name) VALUES (%s, %s, %s)",
        "INSERT",
        ("id", None, "name"),
    )


def test_runtime_sql_is_tenant_scoped(guard_matrix: dict[str, object]) -> None:
    violations = guard_matrix["violations"]
    captured = guard_matrix["captured"]
    assert violations == [], violations
    assert captured["statements"] > 20
    assert {
        "project",
        "task",
        "member",
        "notif",
        "file",
        "comment",
        "activity",
        "event",
        "saved_view",
        "preference",
        "team",
        "subtask",
        "task_subtask_link",
        "task_dep_link",
        "project_member_link",
        "project_creation_intent",
    } <= set(captured["tables"])
