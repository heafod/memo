"""Memo 官方 MCP 服务（stdio）：工具经本实例 HTTP API 操作产品（R30）。"""

from __future__ import annotations

import logging
import uuid
from typing import Any, cast

from mcp.server import MCPServer
from mcp.server.mcpserver.exceptions import ToolError

from app.mcp.session import MemoApiError, MemoHttpSession
from app.schemas import ProjectCreationInput, TaskCreate, TaskUpdate

logger = logging.getLogger("memo.mcp")

mcp = MCPServer(
    name="memo",
    version="0.1.0",
    instructions=(
        "Memo 官方 MCP：以现有 memo 账号经会话 Cookie 调用本实例 HTTP API。"
        "先 memo_auth_login，再调用业务工具。不提供直连数据库或绕过鉴权的能力。"
    ),
)

# 进程内单例会话；stdio 进程生命周期内有效。
_session: MemoHttpSession | None = None


def get_session() -> MemoHttpSession:
    global _session
    if _session is None:
        _session = MemoHttpSession()
    return _session


def set_session(session: MemoHttpSession | None) -> None:
    """测试钩子：注入 / 清空进程内会话。"""
    global _session
    if _session is not None and session is not _session:
        _session.close()
    _session = session


def _call(
    method: str, path: str, *, json: Any | None = None, require_auth: bool = True
) -> dict[str, Any]:
    try:
        return cast(
            dict[str, Any],
            get_session().request(method, path, json=json, require_auth=require_auth),
        )
    except MemoApiError as exc:
        raise ToolError(exc.message) from exc


def _public_user(data: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": data.get("id"),
        "username": data.get("username"),
        "owner_member_id": data.get("owner_member_id"),
        "tenant_id": data.get("tenant_id"),
        "tenant_slug": data.get("tenant_slug"),
        "tenant_name": data.get("tenant_name"),
        "role": data.get("role"),
    }


@mcp.tool(name="memo_auth_login")
def memo_auth_login(username: str, password: str) -> dict[str, Any]:
    """登录并建立进程内会话（对标 POST /api/auth/login）。不返回会话材料。"""
    session = get_session()
    session.clear_session()
    try:
        data = session.request(
            "POST",
            "/api/auth/login",
            json={"username": username, "password": password},
            require_auth=False,
        )
    except MemoApiError as exc:
        session.clear_session()
        raise ToolError(exc.message) from exc
    if not session.has_session():
        raise ToolError("登录失败：未建立会话")
    return _public_user(data)


@mcp.tool(name="memo_auth_me")
def memo_auth_me() -> dict[str, Any]:
    """查询当前登录用户（对标 GET /api/auth/users/me）。"""
    return _public_user(_call("GET", "/api/auth/users/me"))


@mcp.tool(name="memo_get_snapshot")
def memo_get_snapshot() -> dict[str, Any]:
    """读取全量快照（对标 GET /api/snapshot，含 R24 可见性裁剪）。"""
    return _call("GET", "/api/snapshot")


@mcp.tool(name="memo_submit_project_creation")
def memo_submit_project_creation(
    intent_id: str, body: ProjectCreationInput
) -> dict[str, Any]:
    """提交项目创建意图（对标 POST /api/project-creations/{intent_id}）。须走既有意图流。"""
    return _call(
        "POST",
        f"/api/project-creations/{intent_id}",
        json=body.model_dump(mode="json"),
    )


@mcp.tool(name="memo_get_project_creation")
def memo_get_project_creation(intent_id: str) -> dict[str, Any]:
    """查询项目创建意图（对标 GET /api/project-creations/{intent_id}）。"""
    return _call("GET", f"/api/project-creations/{intent_id}")


@mcp.tool(name="memo_create_task")
def memo_create_task(body: TaskCreate) -> dict[str, Any]:
    """创建任务（对标 POST /api/tasks）。"""
    return _call("POST", "/api/tasks", json=body.model_dump(mode="json"))


@mcp.tool(name="memo_update_task")
def memo_update_task(task_id: uuid.UUID, body: TaskUpdate) -> dict[str, Any]:
    """更新任务（对标 PATCH /api/tasks/{task_id}）。"""
    payload = body.model_dump(mode="json", exclude_unset=True)
    return _call("PATCH", f"/api/tasks/{task_id}", json=payload)


def run() -> None:
    """以官方 stdio 传输启动（不另占 TCP 端口）。"""
    logging.basicConfig(level=logging.INFO)
    get_session()
    logger.info("Memo MCP stdio server starting; api_base=%s", get_session().base_url)
    mcp.run(transport="stdio")
