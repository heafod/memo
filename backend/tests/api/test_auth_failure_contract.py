"""多租户认证错误契约（本刀有意保留）。

控制面认证把 pwdlib 的异常输入（密码 >72 字节、控制库坏哈希）折叠为认证失败，
使登录/改密返回 400 而不是让异常冒泡成 500。这里只锁定现有行为，不改密码
校验、哈希算法或正常返回值语义；该契约是本刀有意保留的，只覆盖异常输入的
错误响应，不扩大为其他认证行为变更。
"""

import uuid

import pytest
from fastapi.testclient import TestClient
from sqlmodel import Session

from app.control.db import control_engine
from app.control.models import PlatformUser
from app.core.config import settings
from app.main import app
from tests.multitenant import create_account, delete_account

OVERLONG_ASCII = "a" * 73
OVERLONG_CJK = "密" * 25  # UTF-8 75 字节


def _username(user_id: uuid.UUID) -> str:
    with Session(control_engine) as session:
        user = session.get(PlatformUser, user_id)
        assert user is not None
        return user.username


@pytest.mark.parametrize(
    "password",
    [
        pytest.param(OVERLONG_ASCII, id="ascii-73-bytes"),
        pytest.param(OVERLONG_CJK, id="cjk-75-bytes"),
    ],
)
def test_login_overlong_password_is_400_not_500(password: str) -> None:
    """本刀有意保留：超长密码按认证失败处理，不产生 500 异常路径。"""
    with TestClient(app) as client:
        resp = client.post(
            "/api/auth/login",
            json={"username": settings.FIRST_SUPERUSER, "password": password},
        )
    assert resp.status_code == 400, resp.text
    assert resp.json() == {"detail": "用户名或密码错误"}


def test_login_corrupt_control_hash_is_400_not_500() -> None:
    """本刀有意保留：控制库坏哈希按认证失败处理，不产生 500 异常路径。"""
    user_id = create_account(password="Ac8-Login-Passw0rd-1", role="Member")
    username = _username(user_id)
    try:
        with Session(control_engine) as session:
            user = session.get(PlatformUser, user_id)
            assert user is not None
            user.hashed_password = "!"
            session.add(user)
            session.commit()
        with TestClient(app) as client:
            resp = client.post(
                "/api/auth/login",
                json={"username": username, "password": "whatever"},
            )
        assert resp.status_code == 400, resp.text
        assert resp.json() == {"detail": "用户名或密码错误"}
    finally:
        delete_account(user_id)


def test_change_password_corrupt_old_hash_is_400() -> None:
    """本刀有意保留：旧密码命中坏哈希时按旧密码错误处理，不产生 500。"""
    old_password = "Ac8-Old-Passw0rd-1"
    user_id = create_account(password=old_password, role="Member")
    username = _username(user_id)
    try:
        with TestClient(app) as client:
            login = client.post(
                "/api/auth/login",
                json={"username": username, "password": old_password},
            )
            assert login.status_code == 200, login.text
            with Session(control_engine) as session:
                user = session.get(PlatformUser, user_id)
                assert user is not None
                user.hashed_password = "!"
                session.add(user)
                session.commit()
            resp = client.post(
                "/api/auth/password",
                json={
                    "old_password": "whatever",
                    "new_password": "Ac8-New-Passw0rd-2",
                },
            )
        assert resp.status_code == 400, resp.text
        assert resp.json() == {"detail": "旧密码错误"}
    finally:
        delete_account(user_id)
