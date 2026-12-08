"""控制面模型（独立 database；不进入租户业务库）。

D1：中心身份库 + 每租户业务库。控制面只保存账号、租户注册与成员关系；
租户内 18 张业务表保持原样，``tenant_membership.member_id`` 是对租户库
``member.id`` 的跨库逻辑引用，不建跨库外键。
"""

import uuid
from datetime import datetime

from sqlalchemy import MetaData, UniqueConstraint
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
    """租户注册表；``db_name`` 指向独立业务库。"""

    __tablename__ = "tenant"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4, primary_key=True, sa_type=UuidChar
    )
    slug: str = Field(unique=True, index=True, max_length=64)
    name: str = Field(max_length=120)
    db_name: str = Field(unique=True, index=True, max_length=64)
    status: str = Field(default="active", max_length=16)  # active/disabled
    schema_version: str = Field(default="head", max_length=64)
    created_at: datetime = Field(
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
