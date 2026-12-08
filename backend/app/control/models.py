"""控制面模型（独立 database；不进入租户业务库）。

D1：中心身份库 + 每租户业务库。控制面只保存账号、租户注册与成员关系；
租户内 18 张业务表保持原样，``tenant_membership.member_id`` 是对租户库
``member.id`` 的跨库逻辑引用，不建跨库外键。
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy import JSON, Column, MetaData, UniqueConstraint
from sqlmodel import Field, SQLModel

from app.models import MemoUTCDateTime, UuidChar, get_datetime_utc


class ControlBase(SQLModel):
    metadata = MetaData()


class PlatformUser(ControlBase, table=True):
    """全平台唯一账号（D4：现有用户迁入后自动进入默认租户）。"""

    __tablename__ = "platform_user"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4, primary_key=True, sa_type=UuidChar
    )
    username: str = Field(unique=True, index=True, max_length=255)
    hashed_password: str = Field(max_length=255)
    is_platform_admin: bool = Field(default=False)
    session_version: int = Field(default=1)
    status: str = Field(default="active", max_length=16)  # active/disabled


class Tenant(ControlBase, table=True):
    """租户注册表与生命周期；业务库为单库，tenant.id 即业务行 tenant_id。"""

    __tablename__ = "tenant"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4, primary_key=True, sa_type=UuidChar
    )
    slug: str = Field(unique=True, index=True, max_length=64)
    name: str = Field(max_length=120)
    status: str = Field(default="active", max_length=16)
    current_step: str | None = Field(default=None, max_length=64)
    retention_days: int = Field(default=30)
    deleted_at: datetime | None = Field(default=None, sa_type=MemoUTCDateTime)
    pre_delete_status: str | None = Field(default=None, max_length=16)
    # cut1 控制库模型/回滚依赖 schema_version；本刀保留但 deprecated，不再按租户使用。
    schema_version: str = Field(default="head", max_length=64)
    created_at: datetime = Field(
        default_factory=get_datetime_utc, sa_type=MemoUTCDateTime
    )
    updated_at: datetime = Field(
        default_factory=get_datetime_utc, sa_type=MemoUTCDateTime
    )


class TenantMembership(ControlBase, table=True):
    """账号 ↔ 租户 ↔ 租户内 Member 的映射与角色。"""

    __tablename__ = "tenant_membership"
    __table_args__ = (
        UniqueConstraint("tenant_id", "member_id", name="uq_membership_tenant_member"),
    )

    user_id: uuid.UUID = Field(primary_key=True, sa_type=UuidChar)
    tenant_id: uuid.UUID = Field(primary_key=True, sa_type=UuidChar)
    member_id: uuid.UUID = Field(sa_type=UuidChar)
    role: str = Field(default="Member", max_length=16)  # Owner/Admin/Member/Guest
    status: str = Field(default="active", max_length=16)  # active/revoked
    membership_version: int = Field(default=1)


class TenantRole(ControlBase, table=True):
    """租户角色种子（Owner/Admin/Member/Guest）；权限矩阵仍由代码固定。"""

    __tablename__ = "tenant_role"

    tenant_id: uuid.UUID = Field(primary_key=True, sa_type=UuidChar)
    role: str = Field(primary_key=True, max_length=16)
    is_builtin: bool = Field(default=True)
    created_at: datetime = Field(
        default_factory=get_datetime_utc, sa_type=MemoUTCDateTime
    )


class TenantSetting(ControlBase, table=True):
    """租户级设置（workspace）；值为 JSON，键级幂等。"""

    __tablename__ = "tenant_setting"

    tenant_id: uuid.UUID = Field(primary_key=True, sa_type=UuidChar)
    key: str = Field(primary_key=True, max_length=64)
    value: dict[str, Any] = Field(sa_column=Column(JSON, nullable=False))
    updated_at: datetime = Field(
        default_factory=get_datetime_utc, sa_type=MemoUTCDateTime
    )


class OperationLedger(ControlBase, table=True):
    """运维操作流水（只追加；双人复核留痕，无 PII）。"""

    __tablename__ = "operation_ledger"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4, primary_key=True, sa_type=UuidChar
    )
    operator: str = Field(max_length=255)
    reviewer: str = Field(max_length=255)
    action: str = Field(max_length=64)
    tenant_id: uuid.UUID | None = Field(default=None, index=True, sa_type=UuidChar)
    tenant_slug: str | None = Field(default=None, max_length=64)
    before_status: str | None = Field(default=None, max_length=16)
    after_status: str | None = Field(default=None, max_length=16)
    result: str = Field(default="success", max_length=16)
    detail: str | None = Field(default=None, max_length=1000)
    created_at: datetime = Field(
        default_factory=get_datetime_utc, sa_type=MemoUTCDateTime
    )


class TenantBypassAudit(ControlBase, table=True):
    """租户作用域 bypass 审计：操作者、租户、原因、操作、请求 id、时间。"""

    __tablename__ = "tenant_bypass_audit"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4, primary_key=True, sa_type=UuidChar
    )
    operator: str = Field(max_length=255)
    tenant_id: uuid.UUID | None = Field(default=None, index=True, sa_type=UuidChar)
    reason: str = Field(max_length=255)
    action: str = Field(max_length=128)
    request_id: str | None = Field(default=None, max_length=64)
    created_at: datetime = Field(
        default_factory=get_datetime_utc, sa_type=MemoUTCDateTime
    )
