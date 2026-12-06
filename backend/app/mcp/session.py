"""MCP 进程内 HTTP 会话：只调本实例已有 REST，会话 Cookie 仅留内存。"""

from __future__ import annotations

import os
from typing import Any

import httpx

# 与 app.core.security.SESSION_COOKIE_NAME 保持一致（R12）；此处不导入
# security，以免 ``python -m app.mcp`` 在未配置完整 Settings 时被拖死。
SESSION_COOKIE_NAME = "memo_session"

DEFAULT_API_BASE = "http://127.0.0.1:8000"
ENV_API_BASE = "MEMO_MCP_API_BASE"


class MemoApiError(Exception):
    """已映射的 HTTP 失败：对用户可见中文说明，不含业务数据。"""

    def __init__(self, message: str, *, status_code: int | None = None) -> None:
        super().__init__(message)
        self.message = message
        self.status_code = status_code


class MemoHttpSession:
    """绑定单一 memo 账号的进程内会话（R12 Cookie）。

    不进仓、不进工具清单、不出现在工具返回值。未登录时业务调用失败。
    """

    def __init__(
        self,
        base_url: str | None = None,
        *,
        client: httpx.Client | None = None,
        test_client: Any | None = None,
    ) -> None:
        if test_client is not None and client is not None:
            raise ValueError("client 与 test_client 只能其一")
        self._test_client = test_client
        self._client = client
        self._owns_client = False
        if test_client is None and client is None:
            resolved = (
                base_url or os.environ.get(ENV_API_BASE) or DEFAULT_API_BASE
            ).rstrip("/")
            self._client = httpx.Client(
                base_url=resolved,
                timeout=60.0,
                follow_redirects=False,
            )
            self._owns_client = True
        elif client is not None:
            self._client = client

    @property
    def base_url(self) -> str:
        if self._test_client is not None:
            return "testclient"
        assert self._client is not None
        return str(self._client.base_url).rstrip("/")

    def close(self) -> None:
        if self._owns_client and self._client is not None:
            self._client.close()

    def __enter__(self) -> MemoHttpSession:
        return self

    def __exit__(self, *args: object) -> None:
        self.close()

    def has_session(self) -> bool:
        if self._test_client is not None:
            return SESSION_COOKIE_NAME in self._test_client.cookies
        assert self._client is not None
        return SESSION_COOKIE_NAME in self._client.cookies

    def clear_session(self) -> None:
        if self._test_client is not None:
            self._test_client.cookies.clear()
            return
        assert self._client is not None
        try:
            self._client.cookies.delete(SESSION_COOKIE_NAME)
        except KeyError:
            pass
        for cookie in list(self._client.cookies.jar):
            if cookie.name == SESSION_COOKIE_NAME:
                self._client.cookies.jar.clear(cookie.domain, cookie.path, cookie.name)

    def request(
        self,
        method: str,
        path: str,
        *,
        json: Any | None = None,
        require_auth: bool = True,
    ) -> Any:
        if require_auth and not self.has_session():
            raise MemoApiError("未认证", status_code=401)
        if self._test_client is not None:
            response = self._test_client.request(method, path, json=json)
            return self._parse_status(response.status_code, response.content, response)
        assert self._client is not None
        response = self._client.request(method, path, json=json)
        return self._parse_status(response.status_code, response.content, response)

    def _parse_status(self, status_code: int, content: bytes, response: Any) -> Any:
        if status_code < 400:
            if status_code == 204 or not content:
                return None
            try:
                return response.json()
            except ValueError as exc:
                raise MemoApiError(
                    "服务返回无法解析的响应", status_code=status_code
                ) from exc

        detail = _chinese_detail(status_code, response)
        raise MemoApiError(detail, status_code=status_code)


def _chinese_detail(status_code: int, response: Any) -> str:
    """提取中文 detail；失败时给固定中文，不回传原始业务体。"""
    try:
        payload = response.json()
    except ValueError:
        payload = None
    if isinstance(payload, dict):
        detail = payload.get("detail")
        if isinstance(detail, str) and detail.strip():
            return detail.strip()
        if isinstance(detail, list):
            return "请求参数无效"
    if status_code == 401:
        return "未认证"
    if status_code == 403:
        return "无权限"
    if status_code == 404:
        return "资源不存在"
    if status_code == 409:
        return "项目已归档，无法修改"
    if status_code >= 500:
        return "服务暂时不可用"
    return "请求失败"
