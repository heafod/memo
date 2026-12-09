"""登录/改密异常输入契约（login500 v3.1，AC-L1…L6）。

覆盖：

- 登录回归：空串、>72 B、坏哈希仍为 400，body 逐字节不变；
- 72 B 边界：正确密码登录 200；
- 枚举防护：超长预拒绝不调 bcrypt、不存在用户走 dummy bcrypt、响应四维一致；
- 设置路径：改密 73 B→422（脱敏）/72 B→200；首个管理员 prestart 自检见
  ``tests/test_prestart.py``；
- 日志：``event=auth_failed`` 仅白名单字段，且不泄露用户名/密码/哈希/Cookie。
"""

import logging
import re
import statistics
import time
import uuid
import warnings

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.control import crud as control_crud
from app.control.db import control_engine
from app.control.models import PlatformUser
from app.core.config import settings
from app.main import app
from tests.multitenant import create_account, delete_account

P72 = "A1!" + "a" * 69
P73 = "A1!" + "a" * 70
P75 = "密" * 25
P72_NEW = "B2@" + "b" * 69

LOGIN_FAILURE_BYTES = '{"detail":"用户名或密码错误"}'.encode()


def _username(user_id: uuid.UUID) -> str:
    with Session(control_engine) as session:
        user = session.get(PlatformUser, user_id)
        assert user is not None
        return user.username


def _hashed_password(user_id: uuid.UUID) -> str:
    with Session(control_engine) as session:
        user = session.get(PlatformUser, user_id)
        assert user is not None
        return user.hashed_password


def _set_hashed_password(user_id: uuid.UUID, value: str) -> None:
    with Session(control_engine) as session:
        user = session.get(PlatformUser, user_id)
        assert user is not None
        user.hashed_password = value
        session.add(user)
        session.commit()


def _assert_login_failure(resp) -> None:
    assert resp.status_code == 400, resp.text
    assert resp.headers["content-type"] == "application/json"
    assert resp.content == LOGIN_FAILURE_BYTES
    assert "set-cookie" not in resp.headers


# ---------- AC-L1：登录回归守卫 ----------


@pytest.mark.parametrize(
    "password",
    [
        pytest.param(P73, id="ascii-73-bytes"),
        pytest.param(P75, id="cjk-75-bytes"),
    ],
)
def test_login_overlong_password_is_400_not_500(password: str) -> None:
    """超长密码按认证失败处理，不产生 500 异常路径。"""
    with TestClient(app) as client:
        resp = client.post(
            "/api/auth/login",
            json={"username": settings.FIRST_SUPERUSER, "password": password},
        )
    _assert_login_failure(resp)


def test_login_empty_password_is_400() -> None:
    user_id = create_account(password=P72, role="Member")
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/auth/login",
                json={"username": _username(user_id), "password": ""},
            )
        _assert_login_failure(resp)
    finally:
        delete_account(user_id)


@pytest.mark.parametrize(
    "corrupt_hash",
    [
        pytest.param("not-a-hash", id="not-a-hash"),
        pytest.param("", id="empty"),
        pytest.param(
            "$argon2id$v=19$m=65536,t=3,p=4$c2FsdHNhbHQ$0123456789abcdef0123456789abcdef",
            id="argon2",
        ),
    ],
)
def test_login_corrupt_control_hash_is_400_not_500(corrupt_hash: str) -> None:
    """控制库坏哈希按认证失败处理，不产生 500 异常路径。"""
    user_id = create_account(password=P72, role="Member")
    username = _username(user_id)
    try:
        _set_hashed_password(user_id, corrupt_hash)
        with TestClient(app) as client:
            resp = client.post(
                "/api/auth/login",
                json={"username": username, "password": "whatever"},
            )
        _assert_login_failure(resp)
    finally:
        delete_account(user_id)


# ---------- AC-L2：72 B 边界 ----------


def test_login_72_byte_password_returns_200() -> None:
    username = "login500-72b@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/auth/login",
                json={"username": username, "password": P72},
            )
        assert resp.status_code == 200, resp.text
        assert resp.headers["content-type"] == "application/json"
        assert resp.json() == {
            "id": str(user_id),
            "username": username,
            "owner_member_id": str(user_id),
            "tenant_id": "00000000-0000-0000-0000-000000000001",
            "tenant_slug": "default",
            "tenant_name": "Default",
            "role": "Member",
        }
        cookie = resp.headers["set-cookie"]
        for fragment in (
            "memo_session=",
            "HttpOnly",
            "SameSite=lax",
            "Max-Age=604800",
            "Path=/",
        ):
            assert fragment in cookie
    finally:
        delete_account(user_id)


# ---------- AC-L3：登录枚举 ----------


def test_login_enumeration_response_contract() -> None:
    username = "login500-enum@example.com"
    missing = "login500-no-such@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    original_hash = _hashed_password(user_id)
    try:
        with TestClient(app) as client:
            baseline = client.post(
                "/api/auth/login",
                json={"username": username, "password": "wrong-password-0"},
            )
            responses = [
                baseline,
                client.post(
                    "/api/auth/login",
                    json={"username": missing, "password": "wrong-password-0"},
                ),
                client.post(
                    "/api/auth/login",
                    json={"username": username, "password": P73},
                ),
                client.post(
                    "/api/auth/login",
                    json={"username": missing, "password": P73},
                ),
                client.post(
                    "/api/auth/login",
                    json={"username": username, "password": P75},
                ),
                client.post(
                    "/api/auth/login",
                    json={"username": missing, "password": P75},
                ),
            ]
            _set_hashed_password(user_id, "not-a-hash")
            responses.append(
                client.post(
                    "/api/auth/login",
                    json={"username": username, "password": "whatever"},
                )
            )
            _set_hashed_password(user_id, original_hash)

        expected = (
            baseline.status_code,
            baseline.content,
            baseline.headers["content-type"],
            baseline.headers.get("set-cookie"),
        )
        for resp in responses:
            _assert_login_failure(resp)
            assert (
                resp.status_code,
                resp.content,
                resp.headers["content-type"],
                resp.headers.get("set-cookie"),
            ) == expected
    finally:
        delete_account(user_id)


def test_login_overlong_password_skips_bcrypt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "login500-skip@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    calls: list[tuple[str, str]] = []

    def fake_verify(password: str, hashed: str) -> tuple[bool, str | None]:
        calls.append((password, hashed))
        return False, None

    monkeypatch.setattr(control_crud, "verify_password", fake_verify)
    try:
        with TestClient(app) as client:
            for candidate in (username, "login500-no-such@example.com"):
                resp = client.post(
                    "/api/auth/login",
                    json={"username": candidate, "password": P73},
                )
                _assert_login_failure(resp)
        assert calls == []
    finally:
        delete_account(user_id)


def test_login_nonexistent_user_uses_dummy_bcrypt(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "login500-dummy@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    stored_hash = _hashed_password(user_id)
    calls: list[tuple[str, str]] = []

    def fake_verify(password: str, hashed: str) -> tuple[bool, str | None]:
        calls.append((password, hashed))
        return False, None

    monkeypatch.setattr(control_crud, "verify_password", fake_verify)
    try:
        with TestClient(app) as client:
            resp = client.post(
                "/api/auth/login",
                json={
                    "username": "login500-no-such@example.com",
                    "password": "wrong-password-0",
                },
            )
            _assert_login_failure(resp)
            assert calls == [("wrong-password-0", control_crud.DUMMY_PASSWORD_HASH)]

            calls.clear()
            resp = client.post(
                "/api/auth/login",
                json={"username": username, "password": "wrong-password-0"},
            )
            _assert_login_failure(resp)
            assert calls == [("wrong-password-0", stored_hash)]
    finally:
        delete_account(user_id)


def test_login_timing_p50_observed(record_property) -> None:
    username = "login500-timing@example.com"
    missing = "login500-no-such@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    try:
        with TestClient(app) as client:
            for _ in range(5):
                client.post(
                    "/api/auth/login",
                    json={"username": username, "password": "wrong-password-0"},
                )

            def sample(candidate: str) -> list[float]:
                durations: list[float] = []
                for _ in range(20):
                    clock = time.perf_counter()
                    resp = client.post(
                        "/api/auth/login",
                        json={"username": candidate, "password": "wrong-password-0"},
                    )
                    durations.append((time.perf_counter() - clock) * 1000)
                    _assert_login_failure(resp)
                return durations

            existing = statistics.median(sample(username))
            absent = statistics.median(sample(missing))

        record_property("p50_existing", round(existing, 3))
        record_property("p50_missing", round(absent, 3))
        record_property("p50_diff", round(abs(existing - absent), 3))
        if abs(existing - absent) > 100:
            warnings.warn(
                f"登录耗时中位数差 {abs(existing - absent):.1f} ms 超过 100 ms",
                stacklevel=2,
            )
    finally:
        delete_account(user_id)


# ---------- AC-L4：设置路径 ----------


def test_change_password_corrupt_old_hash_is_400() -> None:
    """旧密码命中坏哈希时按旧密码错误处理，不产生 500。"""
    username = "login500-corrupt-old@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    try:
        with TestClient(app) as client:
            login = client.post(
                "/api/auth/login",
                json={"username": username, "password": P72},
            )
            assert login.status_code == 200, login.text
            _set_hashed_password(user_id, "not-a-hash")
            resp = client.post(
                "/api/auth/password",
                json={"old_password": "whatever", "new_password": P72_NEW},
            )
        assert resp.status_code == 400, resp.text
        assert resp.json() == {"detail": "旧密码错误"}
    finally:
        delete_account(user_id)


def test_change_password_rejects_73_byte_new_password_422() -> None:
    username = "login500-change-73@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    original_hash = _hashed_password(user_id)
    try:
        with TestClient(app) as client:
            login = client.post(
                "/api/auth/login",
                json={"username": username, "password": P72},
            )
            assert login.status_code == 200, login.text
            resp = client.post(
                "/api/auth/password",
                json={"old_password": P72, "new_password": P73},
            )
        assert resp.status_code == 422, resp.text
        assert resp.headers["content-type"] == "application/json"
        assert (
            resp.content
            == (
                '{"detail":[{"type":"value_error","loc":["body","new_password"],'
                '"msg":"密码不能超过 72 字节","input":"[REDACTED]"}]}'
            ).encode()
        )
        assert "set-cookie" not in resp.headers
        assert _hashed_password(user_id) == original_hash
    finally:
        delete_account(user_id)


def test_change_password_73_byte_rejection_keeps_old_password() -> None:
    username = "login500-change-keep@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    try:
        with TestClient(app) as client:
            assert (
                client.post(
                    "/api/auth/login",
                    json={"username": username, "password": P72},
                ).status_code
                == 200
            )
            rejected = client.post(
                "/api/auth/password",
                json={"old_password": P72, "new_password": P73},
            )
            assert rejected.status_code == 422, rejected.text
            relogin = client.post(
                "/api/auth/login",
                json={"username": username, "password": P72},
            )
        assert relogin.status_code == 200, relogin.text
    finally:
        delete_account(user_id)


def test_change_password_accepts_72_byte_new_password_200() -> None:
    username = "login500-change-72@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    try:
        with TestClient(app) as client:
            login = client.post(
                "/api/auth/login",
                json={"username": username, "password": P72},
            )
            assert login.status_code == 200, login.text
            resp = client.post(
                "/api/auth/password",
                json={"old_password": P72, "new_password": P72_NEW},
            )
            assert resp.status_code == 200, resp.text
            assert resp.json() == {
                "id": str(user_id),
                "username": username,
                "owner_member_id": str(user_id),
                "tenant_id": "00000000-0000-0000-0000-000000000001",
                "tenant_slug": "default",
                "tenant_name": "Default",
                "role": "Member",
            }
            assert "set-cookie" not in resp.headers
            relogin = client.post(
                "/api/auth/login",
                json={"username": username, "password": P72_NEW},
            )
        assert relogin.status_code == 200, relogin.text
    finally:
        delete_account(user_id)


# ---------- AC-L6：日志 ----------

_ALLOWED_LOG_FIELDS = {
    "request_id",
    "event",
    "status_code",
    "duration_ms",
    "method",
    "path",
}
_STANDARD_LOG_FIELDS = set(logging.LogRecord("", 0, "", 0, "", (), None).__dict__) | {
    "message"
}
_REQUEST_ID_PATTERN = re.compile(r"[A-Za-z0-9-]{1,64}")


def _auth_failed_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    return [r for r in caplog.records if getattr(r, "event", None) == "auth_failed"]


def test_auth_failure_log_has_whitelisted_fields(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger("app.api.routes.auth")
    monkeypatch.setattr(logger, "disabled", False)
    caplog.set_level(logging.WARNING, logger="app.api.routes.auth")
    with TestClient(app) as client:
        resp = client.post(
            "/api/auth/login",
            json={"username": settings.FIRST_SUPERUSER, "password": "wrong-password-0"},
            headers={"X-Request-ID": "login500-log-check"},
        )
    _assert_login_failure(resp)

    records = _auth_failed_records(caplog)
    assert records
    for record in records:
        fields = set(record.__dict__) - _STANDARD_LOG_FIELDS
        assert fields <= _ALLOWED_LOG_FIELDS
        assert record.event == "auth_failed"
        assert record.request_id
        assert record.status_code == 400
        assert record.method == "POST"
        assert record.path == "/api/auth/login"


def test_auth_failure_log_rejects_injected_request_id(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    logger = logging.getLogger("app.api.routes.auth")
    monkeypatch.setattr(logger, "disabled", False)
    caplog.set_level(logging.WARNING, logger="app.api.routes.auth")
    with TestClient(app) as client:
        resp = client.post(
            "/api/auth/login",
            json={"username": settings.FIRST_SUPERUSER, "password": "wrong-password-0"},
            headers={"X-Request-ID": "user_id=x"},
        )
    _assert_login_failure(resp)

    records = _auth_failed_records(caplog)
    assert records
    for record in records:
        fields = set(record.__dict__) - _STANDARD_LOG_FIELDS
        assert fields <= _ALLOWED_LOG_FIELDS
        assert record.request_id
        assert _REQUEST_ID_PATTERN.fullmatch(record.request_id)
        assert "user_id" not in record.request_id
    assert "user_id=" not in caplog.text


def test_auth_failure_logs_do_not_leak_sensitive_fields(
    caplog: pytest.LogCaptureFixture,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    username = "login500-logs@example.com"
    user_id = create_account(username=username, password=P72, role="Member")
    hashed = _hashed_password(user_id)
    logger = logging.getLogger("app.api.routes.auth")
    monkeypatch.setattr(logger, "disabled", False)
    caplog.set_level(logging.WARNING, logger="app.api.routes.auth")
    try:
        with TestClient(app) as client:
            responses = [
                client.post(
                    "/api/auth/login",
                    json={"username": username, "password": "wrong-password-0"},
                ),
                client.post(
                    "/api/auth/login",
                    json={"username": username, "password": P73},
                ),
                client.post(
                    "/api/auth/login",
                    json={"username": "login500-no-such@example.com", "password": P75},
                ),
            ]
        for resp in responses:
            _assert_login_failure(resp)

        captured = caplog.text
        assert "event=auth_failed" in captured
        forbidden = [
            username,
            P72,
            P73,
            P75,
            "whatever",
            "wrong-password-0",
            hashed,
            "memo_session=",
            "authorization",
            "bearer",
            "passwd=",
            "pwd=",
            "token=",
            "cookie=",
        ]
        for token in forbidden:
            assert token not in captured
            for resp in responses:
                assert token not in resp.text
        assert re.search(r"\$2[aby]\$[0-9]{2}\$", captured) is None
    finally:
        delete_account(user_id)
