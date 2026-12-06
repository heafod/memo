"""MCP 首刀工具验收（R30 / MCP-AC1–AC8 可自动化部分）。

覆盖：工具发现；未认证拒绝；认证后 me/snapshot 与 HTTP 口径一致；经 MCP
意图流建项目并建任务后，同会话 HTTP snapshot 可读到。不含直连库工具。
"""

from __future__ import annotations

import asyncio
import json
import uuid
from collections.abc import Generator

import pytest
from fastapi.testclient import TestClient
from mcp.server.mcpserver.exceptions import ToolError

from app.core.config import settings
from app.core.security import SESSION_COOKIE_NAME
from app.main import app
from app.mcp import server as mcp_server
from app.mcp.session import MemoHttpSession
from app.schemas import ProjectCreationInput, TaskCreate, TaskUpdate

REQUIRED_TOOLS = {
    "memo_auth_login",
    "memo_auth_me",
    "memo_get_snapshot",
    "memo_submit_project_creation",
    "memo_get_project_creation",
    "memo_create_task",
    "memo_update_task",
}

FORBIDDEN_NAME_FRAGMENTS = (
    "sql",
    "database",
    "db_",
    "connection",
    "bypass",
    "raw_query",
    "migrate",
)


@pytest.fixture()
def mcp_http() -> Generator[MemoHttpSession]:
    """每个用例独立 Cookie jar，经 TestClient 打到同一 FastAPI app（不占 TCP）。"""
    with TestClient(app) as client:
        session = MemoHttpSession(test_client=client)
        mcp_server.set_session(session)
        yield session
        mcp_server.set_session(None)


def _call(name: str, arguments: dict) -> object:
    return asyncio.run(mcp_server.mcp.call_tool(name, arguments))


def _tool_text(result: object) -> str:
    content = getattr(result, "content", None) or []
    parts: list[str] = []
    for block in content:
        text = getattr(block, "text", None)
        if text:
            parts.append(text)
    return "\n".join(parts)


def _tool_payload(result: object) -> object:
    if getattr(result, "is_error", False) or getattr(result, "isError", False):
        raise AssertionError(f"tool returned error: {_tool_text(result)}")
    structured = getattr(result, "structured_content", None)
    if structured is not None:
        if isinstance(structured, dict) and set(structured.keys()) == {"result"}:
            return structured["result"]
        return structured
    text = _tool_text(result)
    return json.loads(text) if text else None


def test_lists_required_tools_with_schemas() -> None:  # R30 MCP-AC1
    tools = asyncio.run(mcp_server.mcp.list_tools())
    names = {t.name for t in tools}
    assert REQUIRED_TOOLS <= names
    for tool in tools:
        schema = tool.input_schema
        assert isinstance(schema, dict)
        assert schema.get("type") == "object"
        for frag in FORBIDDEN_NAME_FRAGMENTS:
            assert frag not in tool.name.lower()


def test_tool_list_has_no_db_bypass_tools() -> None:  # R30 MCP-AC6
    tools = asyncio.run(mcp_server.mcp.list_tools())
    blob = " ".join(
        f"{t.name} {t.description or ''} {json.dumps(t.input_schema, ensure_ascii=False)}"
        for t in tools
    ).lower()
    for frag in ("execute_sql", "raw_sql", "connection_string", "bypass_auth"):
        assert frag not in blob


def test_business_tools_reject_unauthenticated(
    mcp_http: MemoHttpSession,
) -> None:  # R30 MCP-AC2
    assert not mcp_http.has_session()
    for name, arguments in (
        ("memo_auth_me", {}),
        ("memo_get_snapshot", {}),
        ("memo_get_project_creation", {"intent_id": "x.y"}),
    ):
        with pytest.raises(ToolError) as excinfo:
            _call(name, arguments)
        msg = str(excinfo.value)
        assert "未认证" in msg
        assert "password" not in msg.lower()
        assert SESSION_COOKIE_NAME not in msg


def test_login_me_snapshot_match_http(mcp_http: MemoHttpSession) -> None:  # R30 MCP-AC3
    login = _call(
        "memo_auth_login",
        {
            "username": settings.FIRST_SUPERUSER,
            "password": settings.FIRST_SUPERUSER_PASSWORD,
        },
    )
    user = _tool_payload(login)
    assert isinstance(user, dict)
    assert user["username"] == settings.FIRST_SUPERUSER
    assert SESSION_COOKIE_NAME not in json.dumps(user)
    assert "password" not in json.dumps(user).lower()
    assert mcp_http.has_session()

    me = _tool_payload(_call("memo_auth_me", {}))
    http_me = mcp_http.request("GET", "/api/auth/users/me")
    assert me == http_me

    snap = _tool_payload(_call("memo_get_snapshot", {}))
    http_snap = mcp_http.request("GET", "/api/snapshot")
    assert snap == http_snap


def test_create_project_and_task_visible_on_http_snapshot(
    mcp_http: MemoHttpSession,
) -> None:  # R30 MCP-AC4 MCP-AC5 MCP-AC8
    _call(
        "memo_auth_login",
        {
            "username": settings.FIRST_SUPERUSER,
            "password": settings.FIRST_SUPERUSER_PASSWORD,
        },
    )
    me = mcp_http.request("GET", "/api/auth/users/me")
    intent_id = f"{me['id']}.{uuid.uuid4()}"
    body = ProjectCreationInput.model_validate(
        {
            "project": {"key": uuid.uuid4().hex[:16], "name": "MCP首刀项目"},
            "template_id": "blank",
            "content_language": "zh",
            "calendar_base_date": "2026-12-06",
        }
    )
    created = _tool_payload(
        _call(
            "memo_submit_project_creation",
            {"intent_id": intent_id, "body": body.model_dump(mode="json")},
        )
    )
    assert isinstance(created, dict)
    assert created.get("state") == "succeeded", created
    project_id = created["project_id"]

    read_back = _tool_payload(
        _call("memo_get_project_creation", {"intent_id": intent_id})
    )
    assert read_back["state"] == "succeeded"
    assert str(read_back["project_id"]) == str(project_id)

    task_body = TaskCreate(
        project_id=uuid.UUID(str(project_id)),
        title="MCP首刀任务",
    )
    task = _tool_payload(
        _call(
            "memo_create_task",
            {"body": task_body.model_dump(mode="json")},
        )
    )
    assert isinstance(task, dict)
    task_id = task["id"]
    assert task["title"] == "MCP首刀任务"

    updated = _tool_payload(
        _call(
            "memo_update_task",
            {
                "task_id": str(task_id),
                "body": TaskUpdate(title="MCP首刀任务已更新").model_dump(
                    mode="json", exclude_unset=True
                ),
            },
        )
    )
    assert updated["title"] == "MCP首刀任务已更新"

    http_snap = mcp_http.request("GET", "/api/snapshot")
    named_projects = [p for p in http_snap["projects"] if p.get("name")]
    assert any(str(p["id"]) == str(project_id) for p in named_projects)
    titles = {
        t["title"]
        for t in http_snap["tasks"]
        if str(t.get("project_id")) == str(project_id)
    }
    assert "MCP首刀任务已更新" in titles


def test_login_failure_is_chinese_without_secrets(
    mcp_http: MemoHttpSession,
) -> None:  # R30 MCP-AC2
    with pytest.raises(ToolError) as excinfo:
        _call(
            "memo_auth_login",
            {"username": settings.FIRST_SUPERUSER, "password": "definitely-wrong-xx"},
        )
    msg = str(excinfo.value)
    assert "用户名或密码错误" in msg
    assert "definitely-wrong" not in msg
    assert not mcp_http.has_session()
