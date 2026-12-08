"""产品内辅助契约测试（IA-AC2–IA-AC7 可自动化部分）。

覆盖：未认证 401；配置读写与密钥脱敏；未配置时规范化/诊断中文说明；
模拟模型端点下规范化建议不写库、诊断不写库；已归档项目写入仍 409。
成功路径的隔离冒烟另见本地未提交脚本（非本文件）。
"""

from __future__ import annotations

import json
import threading
import uuid
from collections.abc import Generator
from http.server import BaseHTTPRequestHandler, HTTPServer

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session, select

from app.core.db import engine
from app.main import app
from app.models import AssistModelConfig, Project, Task
from tests.multitenant import tenant_session


class _Handler(BaseHTTPRequestHandler):
    def log_message(self, format: str, *args: object) -> None:  # noqa: A003
        return

    def do_POST(self) -> None:  # noqa: N802
        length = int(self.headers.get("Content-Length", "0"))
        raw = self.rfile.read(length)
        try:
            body = json.loads(raw.decode("utf-8") or "{}")
        except json.JSONDecodeError:
            body = {}
        user_msg = ""
        for m in body.get("messages") or []:
            if m.get("role") == "user":
                user_msg = str(m.get("content") or "")
        if "事实列表" in user_msg or "写出中文诊断" in user_msg:
            facts = [
                line[2:].strip()
                for line in user_msg.splitlines()
                if line.startswith("- ")
            ]
            content = "诊断：" + "；".join(facts) if facts else "当前未见明显问题。"
        elif "规范化" in user_msg or "entity_type" in user_msg:
            content = json.dumps(
                {
                    "title": "规范化后的任务标题",
                    "desc": "这是规范化后的任务描述。",
                    "summary": "已整理标题与描述。",
                },
                ensure_ascii=False,
            )
        else:
            content = "当前未见明显问题。"
        payload = {
            "id": "mock",
            "choices": [
                {"index": 0, "message": {"role": "assistant", "content": content}}
            ],
        }
        data = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)


@pytest.fixture()
def mock_model() -> Generator[str]:
    server = HTTPServer(("127.0.0.1", 0), _Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}/v1"
    finally:
        server.shutdown()
        thread.join(timeout=5)


def _count_tasks() -> int:
    with tenant_session() as session:
        return len(session.exec(select(Task)).all())


def _count_projects() -> int:
    with tenant_session() as session:
        return len(session.exec(select(Project)).all())


def _clear_assist_config() -> None:
    with tenant_session() as session:
        for row in session.exec(select(AssistModelConfig)).all():
            session.delete(row)
        session.commit()


@pytest.fixture(autouse=True)
def _assist_cleanup() -> Generator[None]:
    _clear_assist_config()
    yield
    _clear_assist_config()


def test_assist_requires_auth() -> None:  # R12
    """未认证须用独立 Cookie jar，不能用与 authed_client 共享的 session 级 client。"""
    with TestClient(app) as fresh:
        assert fresh.get("/api/settings/assist-model").status_code == 401
        assert fresh.get("/api/settings/assist-model").json()["detail"] == "未认证"
        assert (
            fresh.put(
                "/api/settings/assist-model",
                json={
                    "endpoint_url": "http://127.0.0.1:9/v1",
                    "model_id": "m",
                    "api_key": "secret-key-xyz",
                },
            ).status_code
            == 401
        )
        assert (
            fresh.post(
                "/api/assist/normalize",
                json={"entity_type": "task", "title": "t", "desc": "d"},
            ).status_code
            == 401
        )
        assert (
            fresh.post("/api/assist/diagnose", json={"scope": "workbench"}).status_code
            == 401
        )


def test_assist_config_mask_and_unconfigured(
    authed_client: TestClient, mock_model: str
) -> None:  # IA-AC5 / IA-AC6
    empty = authed_client.get("/api/settings/assist-model")
    assert empty.status_code == 200
    assert empty.json()["configured"] is False

    uncfg = authed_client.post(
        "/api/assist/normalize",
        json={"entity_type": "task", "title": "草稿", "desc": "x"},
    )
    assert uncfg.status_code == 503
    assert "尚未配置" in uncfg.json()["detail"]

    secret = "assist-secret-key-9999"
    put = authed_client.put(
        "/api/settings/assist-model",
        json={
            "endpoint_url": mock_model,
            "model_id": "mock-assist",
            "api_key": secret,
        },
    )
    assert put.status_code == 200, put.text
    body = put.json()
    assert body["configured"] is True
    assert body["endpoint_url"] == mock_model
    assert body["model_id"] == "mock-assist"
    assert body["api_key_masked"] == "••••9999"
    assert secret not in json.dumps(body)

    got = authed_client.get("/api/settings/assist-model").json()
    assert got["api_key_masked"] == "••••9999"
    assert secret not in json.dumps(got)


def test_normalize_suggests_without_write(
    authed_client: TestClient, mock_model: str
) -> None:  # IA-AC2
    authed_client.put(
        "/api/settings/assist-model",
        json={
            "endpoint_url": mock_model,
            "model_id": "mock-assist",
            "api_key": "k-normalize",
        },
    )
    before_t = _count_tasks()
    before_p = _count_projects()
    resp = authed_client.post(
        "/api/assist/normalize",
        json={
            "entity_type": "task",
            "title": "  乱标题  ",
            "desc": "随便写的描述",
        },
    )
    assert resp.status_code == 200, resp.text
    sug = resp.json()["suggestion"]
    assert sug["title"] == "规范化后的任务标题"
    assert "规范化" in (sug["desc"] or "")
    assert _count_tasks() == before_t
    assert _count_projects() == before_p


def test_diagnose_read_only(
    authed_client: TestClient, mock_model: str
) -> None:  # IA-AC3
    authed_client.put(
        "/api/settings/assist-model",
        json={
            "endpoint_url": mock_model,
            "model_id": "mock-assist",
            "api_key": "k-diagnose",
        },
    )
    snap = authed_client.get("/api/snapshot").json()
    # 隐藏项目只下发裁剪行（无 status 字段），诊断会按不可见返回 404，
    # 这里必须挑完整可见且未归档的项目。
    project = next(
        p for p in snap["projects"] if "status" in p and not p.get("archived")
    )
    before_t = _count_tasks()
    before_p = _count_projects()
    resp = authed_client.post(
        "/api/assist/diagnose",
        json={"scope": "project", "project_id": project["id"]},
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert isinstance(body["diagnosis"], str) and body["diagnosis"]
    assert project["name"] in body["diagnosis"] or any(
        project["name"] in f for f in body["facts"]
    )
    assert _count_tasks() == before_t
    assert _count_projects() == before_p


def test_invisible_project_diagnose_404(
    authed_client: TestClient, mock_model: str
) -> None:  # R29
    authed_client.put(
        "/api/settings/assist-model",
        json={
            "endpoint_url": mock_model,
            "model_id": "mock-assist",
            "api_key": "k-inv",
        },
    )
    missing = "00000000-0000-4000-8000-00000000dead"
    resp = authed_client.post(
        "/api/assist/diagnose",
        json={"scope": "project", "project_id": missing},
    )
    assert resp.status_code == 404
    assert resp.json()["detail"] == "项目不存在"


def test_archived_task_write_still_409(
    authed_client: TestClient,
) -> None:  # IA-AC7 / R29
    created: str | None = None
    try:
        tag = uuid.uuid4().hex[:8].upper()
        created_resp = authed_client.post(
            "/api/projects", json={"key": "Z" + tag[:7], "name": "assist-archive-tmp"}
        )
        assert created_resp.status_code == 201, created_resp.text
        created = created_resp.json()["id"]
        archived = authed_client.patch(
            f"/api/projects/{created}", json={"archived": True}
        )
        assert archived.status_code == 200, archived.text
        resp = authed_client.post(
            "/api/tasks",
            json={
                "project_id": created,
                "title": "归档下不应创建",
                "desc": "",
                "fav": False,
                "status": "todo",
                "priority": "medium",
            },
        )
        assert resp.status_code == 409
        assert resp.json()["detail"] == "项目已归档，无法修改"
    finally:
        if created is not None:
            authed_client.patch(f"/api/projects/{created}", json={"archived": False})
            authed_client.delete(f"/api/projects/{created}")


def test_openapi_assist_surface(client: TestClient) -> None:
    from app.main import app

    _ = client
    paths = app.openapi()["paths"]
    assert "get" in paths["/api/settings/assist-model"]
    assert "put" in paths["/api/settings/assist-model"]
    assert "post" in paths["/api/assist/normalize"]
    assert "post" in paths["/api/assist/diagnose"]
