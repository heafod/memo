"""SQLModel 领域模型（R10：任务、项目、成员、团队、评论、动态、通知、文件、日历事件、保存视图；R12：管理员账号）。

建模约定（PR-2 落盘，PR-4 在其上做领域 API 与种子）：

- 关系字段（项目成员、任务依赖、子任务）用关联表承载：``project_member_link``、
  ``task_dep_link``、``task_subtask_link``。子任务为轻量清单实体（``subtask`` 表：无任务
  key 与 status，与任务区分），经 ``task_subtask_link`` 挂到父任务；「转为任务」= 复制
  字段新建任务行后删除关联（原型 ``promoteSub`` 语义）。ORM 层不启用 SQLModel 多对多
  自动关系（关联表带附加列，如子任务顺序），PR-4 以显式查询遍历。
- 标签等弱结构数组用 MySQL JSON：``task.labels``、``project.milestones``、
  ``comment.reactions``、``saved_view.filters``、``preference.data``；更新时整体赋值
  （不做 JSON 局部改写）。
- 任务排序用 ``task.order``（Float8 分数插值）：拖拽落位取相邻两卡 order 的中点，
  不整列重排；项目列表顺序同理用 ``project.order``。
- 时间戳：``*_at`` 为绝对 UTC 时间；原型种子里「最后一次活动 N 分钟前」的显示值由
  PR-4 换算为 ``last_active_at`` 落库。
- 通知以（事件类型、任务、成员）唯一约束去重：同一事件对同一成员仅 1 条（R2；
  MySQL UNIQUE 对 NULL 与 PostgreSQL NULLS DISTINCT 同口径，允许多条 task_id 为空）。
- 工作区名称 / URL 存管理员 preferences 的 ``workspace`` 键（单例语义，不新增表）。
- 产品内辅助模型配置（R31）存 ``assist_model_config`` 单行表：接口地址、模型标识与密钥；密钥不进仓库，读取脱敏。
- ``user.member_id`` 关联 Owner 成员：管理员账号 ↔ 成员数据实体的唯一连接点（R5）。

枚举取值以注释标注，落库为 varchar，取值校验在 PR-4 的 API schema 层。
"""

import uuid
from datetime import UTC, date, datetime
from typing import Any

from sqlalchemy import (
    CHAR,
    JSON,
    CheckConstraint,
    Column,
    Double,
    ForeignKeyConstraint,
    Index,
    Text,
    TypeDecorator,
    UniqueConstraint,
    event,
    text,
)
from sqlalchemy import DateTime as SADateTime
from sqlalchemy import (
    update as sa_update,
)
from sqlalchemy.dialects.mysql import DATETIME as MySQL_DATETIME
from sqlalchemy.engine import Dialect
from sqlalchemy.orm import Session
from sqlalchemy.types import TypeEngine
from sqlmodel import Field, SQLModel, select


class UuidChar(TypeDecorator[uuid.UUID]):
    """CHAR(36) canonical lowercase hyphenated UUID text, collation ascii_bin."""

    impl = CHAR(36)
    cache_ok = True

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        return dialect.type_descriptor(CHAR(36, collation="ascii_bin"))

    def process_bind_param(
        self, value: uuid.UUID | str | None, dialect: Dialect
    ) -> str | None:
        if value is None:
            return None
        if isinstance(value, uuid.UUID):
            return str(value)
        return str(uuid.UUID(str(value)))

    def process_result_value(self, value: Any, dialect: Dialect) -> uuid.UUID | None:
        if value is None:
            return None
        return uuid.UUID(str(value))


class MemoUTCDateTime(TypeDecorator[datetime]):
    """UTC-aware datetime with MySQL DATETIME(6) fractional seconds."""

    impl = MySQL_DATETIME
    cache_ok = True

    def __init__(self) -> None:
        super().__init__(fsp=6)

    def load_dialect_impl(self, dialect: Dialect) -> TypeEngine[Any]:
        if dialect.name == "mysql":
            return dialect.type_descriptor(MySQL_DATETIME(fsp=6))
        return dialect.type_descriptor(SADateTime(timezone=True))

    def process_bind_param(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            raise ValueError(
                "Datetime values must have timezone information. "
                "Use datetime.now(timezone.utc)."
            )
        return value.astimezone(UTC)

    def process_result_value(
        self, value: datetime | None, dialect: Dialect
    ) -> datetime | None:
        if value is None:
            return None
        if value.utcoffset() is None:
            return value.replace(tzinfo=UTC)
        return value.astimezone(UTC)


def get_datetime_utc() -> datetime:
    return datetime.now(UTC)


class TenantMixin(SQLModel):
    """租户域公共列：``tenant_id`` NOT NULL，由 TenantSession 自动填充与校验。"""

    tenant_id: uuid.UUID | None = Field(
        default=None,
        primary_key=True,
        index=False,
        sa_type=UuidChar,
        sa_column_kwargs={"nullable": False},
    )


def _json_array_column() -> Column[Any]:
    """弱结构数组列（MySQL JSON，默认空数组）。"""
    return Column(
        JSON, nullable=False, default=list, server_default=text("(CAST('[]' AS JSON))")
    )


def _json_object_column() -> Column[Any]:
    """弱结构对象列（MySQL JSON，默认空对象）。"""
    return Column(
        JSON, nullable=False, default=dict, server_default=text("(CAST('{}' AS JSON))")
    )


class Team(TenantMixin, table=True):
    """团队（R5：纯数据实体，不绑定登录账号）。"""

    __tablename__ = "team"
    __table_args__ = (UniqueConstraint("tenant_id", "id", name="uq_team_tenant_id"),)

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    name: str = Field(max_length=120)
    icon: str | None = Field(default=None, max_length=64)
    color: str | None = Field(default=None, max_length=32)
    desc: str = Field(default="", max_length=2000)


class Member(TenantMixin, table=True):
    """成员（R5：纯数据实体；role/status 取值见注释）。"""

    __tablename__ = "member"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_member_tenant_id"),
        UniqueConstraint("tenant_id", "email", name="uq_member_tenant_email"),
        ForeignKeyConstraint(
            ["tenant_id", "team_id"],
            ["team.tenant_id", "team.id"],
            ondelete="RESTRICT",
            name="fk_member_tenant_team",
        ),
        Index("ix_member_tenant_team_id", "tenant_id", "team_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    name: str = Field(max_length=120)
    email: str = Field(max_length=255)
    role: str = Field(default="Member", max_length=16)  # Owner/Admin/Member/Guest
    team_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    title: str = Field(default="", max_length=120)
    avatar_color: str = Field(default="#3B82C4", max_length=32)
    status: str = Field(default="active", max_length=16)  # active/invited
    timezone: str = Field(default="", max_length=64)
    last_active_at: datetime | None = Field(
        default=None,
        sa_type=MemoUTCDateTime,
    )


class Project(TenantMixin, table=True):
    """项目。成员走 project_member_link，团队 / 负责人为单值外键（原型单值语义）。"""

    __tablename__ = "project"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_project_tenant_id"),
        UniqueConstraint("tenant_id", "key", name="uq_project_tenant_key"),
        ForeignKeyConstraint(
            ["tenant_id", "team_id"],
            ["team.tenant_id", "team.id"],
            ondelete="RESTRICT",
            name="fk_project_tenant_team",
        ),
        Index("ix_project_tenant_team_id", "tenant_id", "team_id"),
        ForeignKeyConstraint(
            ["tenant_id", "lead_id"],
            ["member.tenant_id", "member.id"],
            ondelete="RESTRICT",
            name="fk_project_tenant_lead",
        ),
        Index("ix_project_tenant_lead_id", "tenant_id", "lead_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    key: str = Field(max_length=16)
    name: str = Field(max_length=120)
    status: str = Field(
        default="planning", max_length=16
    )  # planning/active/risk/hold/complete
    icon: str | None = Field(default=None, max_length=64)
    color: str | None = Field(default=None, max_length=32)
    team_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    lead_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    due: date | None = Field(default=None)
    start: date | None = Field(default=None)
    fav: bool = Field(default=False)
    desc: str = Field(default="", max_length=4000)
    milestones: list[dict[str, Any]] = Field(sa_column=_json_array_column())
    private: bool = Field(default=False)
    archived: bool = Field(default=False)
    last_active_at: datetime | None = Field(
        default=None,
        sa_type=MemoUTCDateTime,
    )
    order: float = Field(sa_column=Column(Double, nullable=False, default=0))


class Task(TenantMixin, table=True):
    """任务。依赖与子任务走关联表；排序用 Float8 分数插值（order 列）。"""

    __tablename__ = "task"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_task_tenant_id"),
        UniqueConstraint("tenant_id", "key", name="uq_task_tenant_key"),
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["project.tenant_id", "project.id"],
            ondelete="CASCADE",
            name="fk_task_tenant_project",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "assignee_id"],
            ["member.tenant_id", "member.id"],
            ondelete="RESTRICT",
            name="fk_task_tenant_assignee",
        ),
        Index("ix_task_tenant_assignee_id", "tenant_id", "assignee_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    key: str = Field(max_length=24)
    project_id: uuid.UUID = Field(
        index=True,
        sa_type=UuidChar,
    )
    title: str = Field(max_length=255)
    status: str = Field(
        default="todo", max_length=16
    )  # backlog/todo/progress/review/done
    assignee_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    priority: str = Field(default="none", max_length=16)  # urgent/high/medium/low/none
    due: date | None = Field(default=None)
    start: date | None = Field(default=None)
    labels: list[str] = Field(sa_column=_json_array_column())
    desc: str = Field(
        default="", max_length=20000, sa_column=Column(Text, nullable=False, default="")
    )
    estimate: str | None = Field(default=None, max_length=32)
    created_at: datetime = Field(
        default_factory=get_datetime_utc,
        sa_type=MemoUTCDateTime,
    )
    updated_at: datetime = Field(
        default_factory=get_datetime_utc,
        sa_type=MemoUTCDateTime,
    )
    order: float = Field(sa_column=Column(Double, nullable=False, default=0))
    fav: bool = Field(default=False)
    recur: str | None = Field(default=None, max_length=32)
    completed_at: datetime | None = Field(
        default=None,
        sa_type=MemoUTCDateTime,
    )


class Comment(TenantMixin, table=True):
    """任务评论；reactions 为弱结构映射（表情 → 成员 id 列表）。"""

    __tablename__ = "comment"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_comment_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["task.tenant_id", "task.id"],
            ondelete="CASCADE",
            name="fk_comment_tenant_task",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "by_id"],
            ["member.tenant_id", "member.id"],
            ondelete="RESTRICT",
            name="fk_comment_tenant_by",
        ),
        Index("ix_comment_tenant_by_id", "tenant_id", "by_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    task_id: uuid.UUID = Field(
        index=True,
        sa_type=UuidChar,
    )
    by_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    at: datetime = Field(
        default_factory=get_datetime_utc,
        sa_type=MemoUTCDateTime,
    )
    text: str = Field(max_length=10000)
    reactions: dict[str, list[str]] = Field(sa_column=_json_object_column())


class Activity(TenantMixin, table=True):
    """项目动态（按天分桶、类型/按人过滤由 PR-4 的查询实现）。"""

    __tablename__ = "activity"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_activity_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["project.tenant_id", "project.id"],
            ondelete="CASCADE",
            name="fk_activity_tenant_project",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "by_id"],
            ["member.tenant_id", "member.id"],
            ondelete="RESTRICT",
            name="fk_activity_tenant_by",
        ),
        Index("ix_activity_tenant_by_id", "tenant_id", "by_id"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["task.tenant_id", "task.id"],
            ondelete="RESTRICT",
            name="fk_activity_tenant_task",
        ),
        Index("ix_activity_tenant_task_id", "tenant_id", "task_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    by_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    verb: str = Field(max_length=64)  # moved/completed/commented on/...（原型动词表）
    task_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    project_id: uuid.UUID = Field(
        index=True,
        sa_type=UuidChar,
    )
    at: datetime = Field(
        default_factory=get_datetime_utc,
        sa_type=MemoUTCDateTime,
    )
    extra: str = Field(default="", max_length=512)


class Notif(TenantMixin, table=True):
    """通知（R2 四类事件：mention/assign/comment/update）。

    收件人为 ``member_id``；同事件对同一成员去重由
    （tenant_id, type, task_id, member_id）唯一约束兜底（任务为空时 MySQL UNIQUE
    允许多个 NULL，与原 Postgres NULLS DISTINCT 同口径；系统类通知不受影响）。
    """

    __tablename__ = "notif"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id",
            "type",
            "task_id",
            "member_id",
            name="uq_notif_tenant_type_task_member",
        ),
        UniqueConstraint("tenant_id", "id", name="uq_notif_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["member.tenant_id", "member.id"],
            ondelete="CASCADE",
            name="fk_notif_tenant_member",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "by_id"],
            ["member.tenant_id", "member.id"],
            ondelete="RESTRICT",
            name="fk_notif_tenant_by",
        ),
        Index("ix_notif_tenant_by_id", "tenant_id", "by_id"),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["task.tenant_id", "task.id"],
            ondelete="RESTRICT",
            name="fk_notif_tenant_task",
        ),
        Index("ix_notif_tenant_task_id", "tenant_id", "task_id"),
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["project.tenant_id", "project.id"],
            ondelete="RESTRICT",
            name="fk_notif_tenant_project",
        ),
        Index("ix_notif_tenant_project_id", "tenant_id", "project_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    type: str = Field(max_length=16)
    by_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    task_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    project_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    member_id: uuid.UUID = Field(
        index=True,
        sa_type=UuidChar,
    )
    text: str = Field(max_length=255)
    snippet: str = Field(default="", max_length=2000)
    at: datetime = Field(
        default_factory=get_datetime_utc,
        sa_type=MemoUTCDateTime,
    )
    read: bool = Field(default=False)


class File(TenantMixin, table=True):
    """文件元数据（R4b：内容存卷，元数据入库）。

    ``type`` 为展示分类（fig/pdf/zip/img/sheet/doc/code/other，由扩展名推导，
    见原型 ``helpers.js`` 的 ``fileType``），``name`` 保留原始文件名与扩展名。
    """

    __tablename__ = "file"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_file_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["project.tenant_id", "project.id"],
            ondelete="CASCADE",
            name="fk_file_tenant_project",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["task.tenant_id", "task.id"],
            ondelete="RESTRICT",
            name="fk_file_tenant_task",
        ),
        Index("ix_file_tenant_task_id", "tenant_id", "task_id"),
        ForeignKeyConstraint(
            ["tenant_id", "by_id"],
            ["member.tenant_id", "member.id"],
            ondelete="RESTRICT",
            name="fk_file_tenant_by",
        ),
        Index("ix_file_tenant_by_id", "tenant_id", "by_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    project_id: uuid.UUID = Field(
        index=True,
        sa_type=UuidChar,
    )
    task_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    name: str = Field(max_length=200)
    type: str = Field(max_length=32)
    size_bytes: int = Field(default=0)
    by_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    at: datetime = Field(
        default_factory=get_datetime_utc,
        sa_type=MemoUTCDateTime,
    )


class Event(TenantMixin, table=True):
    """日历事件（R17：title 与 date 必填，time/project 可空）。"""

    __tablename__ = "event"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_event_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["project.tenant_id", "project.id"],
            ondelete="RESTRICT",
            name="fk_event_tenant_project",
        ),
        Index("ix_event_tenant_project_id", "tenant_id", "project_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    title: str = Field(max_length=255)
    date: date
    time: str | None = Field(default=None, max_length=8)  # 'HH:MM'
    project_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )


class SavedView(TenantMixin, table=True):
    """项目内保存视图（R18：命名 + 布局 + 过滤条件；不存排序与分组）。"""

    __tablename__ = "saved_view"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_saved_view_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["project.tenant_id", "project.id"],
            ondelete="CASCADE",
            name="fk_saved_view_tenant_project",
        ),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    project_id: uuid.UUID = Field(
        index=True,
        sa_type=UuidChar,
    )
    name: str = Field(max_length=120)
    layout: str = Field(max_length=16)  # list/board/table
    filters: list[dict[str, Any]] = Field(sa_column=_json_array_column())


class AssistModelConfig(SQLModel, table=True):
    """实例级产品内辅助模型配置（R31 / 方向 A）：单行表；密钥仅存库、不进仓。"""

    __tablename__ = "assist_model_config"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    endpoint_url: str = Field(max_length=500)
    model_id: str = Field(max_length=200)
    api_key: str = Field(default="", max_length=500)
    updated_at: datetime = Field(
        default_factory=get_datetime_utc,
        sa_type=MemoUTCDateTime,
    )


class Preference(TenantMixin, table=True):
    """per-user 偏好（R7）；管理员行的 data 含 ``workspace`` 键（工作区名称/URL，单例语义）。"""

    __tablename__ = "preference"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_preference_tenant_id"),
        UniqueConstraint("tenant_id", "user_id", name="uq_preference_tenant_user"),
        ForeignKeyConstraint(
            ["user_id"],
            ["user.id"],
            ondelete="CASCADE",
            name="fk_preference_user",
        ),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    user_id: uuid.UUID = Field(
        sa_type=UuidChar,
    )
    data: dict[str, Any] = Field(sa_column=_json_object_column())


class User(SQLModel, table=True):
    """全局身份账号（R12：单账号体系；跨租户唯一 username，业务镜像行）。"""

    __tablename__ = "user"

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    username: str = Field(unique=True, index=True, max_length=255)
    hashed_password: str = Field(max_length=255)


class Subtask(TenantMixin, table=True):
    """子任务清单项（轻量实体：无任务 key 与 status；经 ``task_subtask_link`` 唯一挂到一个父任务）。

    原型语义（``subtasks.js``）：清单项仅 title/done/assignee/due/note，
    「转为任务」= 按字段新建任务行后移除本项（``promoteSub``）。
    """

    __tablename__ = "subtask"
    __table_args__ = (
        UniqueConstraint("tenant_id", "id", name="uq_subtask_tenant_id"),
        ForeignKeyConstraint(
            ["tenant_id", "assignee_id"],
            ["member.tenant_id", "member.id"],
            ondelete="RESTRICT",
            name="fk_subtask_tenant_assignee",
        ),
        Index("ix_subtask_tenant_assignee_id", "tenant_id", "assignee_id"),
    )

    id: uuid.UUID = Field(
        default_factory=uuid.uuid4,
        primary_key=True,
        sa_type=UuidChar,
    )
    title: str = Field(max_length=255)
    done: bool = Field(default=False)
    note: str = Field(default="", max_length=5000)
    assignee_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    due: date | None = Field(default=None)


class ProjectMemberLink(TenantMixin, table=True):
    """项目成员关联表（多对多）；主键含 tenant_id，跨租户引用由复合外键拒绝。"""

    __tablename__ = "project_member_link"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["project.tenant_id", "project.id"],
            ondelete="CASCADE",
            name="fk_project_member_link_tenant_project",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "member_id"],
            ["member.tenant_id", "member.id"],
            ondelete="CASCADE",
            name="fk_project_member_link_tenant_member",
        ),
    )

    tenant_id: uuid.UUID | None = Field(
        default=None, primary_key=True, index=False, sa_type=UuidChar
    )
    project_id: uuid.UUID = Field(
        primary_key=True,
        sa_type=UuidChar,
    )
    member_id: uuid.UUID = Field(
        primary_key=True,
        sa_type=UuidChar,
    )


class TaskDepLink(TenantMixin, table=True):
    """任务依赖关联表：``task`` 依赖 ``depends_on_task``。"""

    __tablename__ = "task_dep_link"
    __table_args__ = (
        ForeignKeyConstraint(
            ["tenant_id", "task_id"],
            ["task.tenant_id", "task.id"],
            ondelete="CASCADE",
            name="fk_task_dep_link_tenant_task",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "depends_on_task_id"],
            ["task.tenant_id", "task.id"],
            ondelete="CASCADE",
            name="fk_task_dep_link_tenant_dep",
        ),
    )

    tenant_id: uuid.UUID | None = Field(
        default=None, primary_key=True, index=False, sa_type=UuidChar
    )
    task_id: uuid.UUID = Field(
        primary_key=True,
        sa_type=UuidChar,
    )
    depends_on_task_id: uuid.UUID = Field(
        primary_key=True,
        sa_type=UuidChar,
    )


class TaskSubtaskLink(TenantMixin, table=True):
    """父任务 ↔ 子任务关联表；``order`` 用 Float8 分数插值保留清单顺序。

    ``subtask_id`` 在租户内唯一：一个子任务只挂一个父任务（原型清单项为任务内嵌对象）。
    删除任务时关联行随任务级联；子任务行由写路径同步删除（PR-4，删除确认文案即含
    「its subtasks」）。
    """

    __tablename__ = "task_subtask_link"
    __table_args__ = (
        UniqueConstraint(
            "tenant_id", "subtask_id", name="uq_task_subtask_link_tenant_subtask"
        ),
        ForeignKeyConstraint(
            ["tenant_id", "parent_task_id"],
            ["task.tenant_id", "task.id"],
            ondelete="CASCADE",
            name="fk_task_subtask_link_tenant_parent",
        ),
        ForeignKeyConstraint(
            ["tenant_id", "subtask_id"],
            ["subtask.tenant_id", "subtask.id"],
            ondelete="CASCADE",
            name="fk_task_subtask_link_tenant_subtask",
        ),
    )

    tenant_id: uuid.UUID | None = Field(
        default=None, primary_key=True, index=False, sa_type=UuidChar
    )
    parent_task_id: uuid.UUID = Field(
        primary_key=True,
        sa_type=UuidChar,
    )
    subtask_id: uuid.UUID = Field(
        primary_key=True,
        sa_type=UuidChar,
    )
    order: float = Field(sa_column=Column(Double, nullable=False, default=0))


class ProjectCreationIntent(TenantMixin, table=True):
    """Account-owned durable creation result; identifiers are never recycled."""

    __tablename__ = "project_creation_intent"
    __table_args__ = (
        CheckConstraint("state IN ('processing', 'succeeded', 'failed')"),
        CheckConstraint(
            "(state = 'succeeded' AND original_project_id IS NOT NULL) "
            "OR (state <> 'succeeded' AND original_project_id IS NULL)"
        ),
        # MySQL rejects CHECK on project_id with ON DELETE SET NULL FK; app enforces.
        ForeignKeyConstraint(
            ["tenant_id", "project_id"],
            ["project.tenant_id", "project.id"],
            ondelete="RESTRICT",
            name="fk_project_creation_intent_tenant_project",
        ),
        Index(
            "ix_project_creation_intent_tenant_project_id", "tenant_id", "project_id"
        ),
    )
    tenant_id: uuid.UUID | None = Field(
        default=None, primary_key=True, index=False, sa_type=UuidChar
    )
    user_id: uuid.UUID = Field(
        primary_key=True,
        sa_type=UuidChar,
    )
    nonce: uuid.UUID = Field(
        primary_key=True,
        sa_type=UuidChar,
    )
    request: dict[str, Any] = Field(sa_column=_json_object_column())
    resolved: dict[str, Any] = Field(sa_column=_json_object_column())
    state: str = Field(default="processing", max_length=16)
    original_project_id: uuid.UUID | None = Field(
        default=None,
        sa_type=UuidChar,
    )
    project_id: uuid.UUID | None = Field(
        default=None,
        index=True,
        sa_type=UuidChar,
    )
    failure_detail: str | None = Field(default=None)
    automatic_order_attempted: bool = Field(default=False)
    created_at: datetime = Field(
        default_factory=get_datetime_utc,
        sa_type=MemoUTCDateTime,
    )
    updated_at: datetime = Field(
        default_factory=get_datetime_utc,
        sa_type=MemoUTCDateTime,
    )


_REFERENCES_TO_CLEAR: dict[type[Any], tuple[tuple[type[Any], str], ...]] = {
    Team: ((Member, "team_id"), (Project, "team_id")),
    Member: (
        (Project, "lead_id"),
        (Task, "assignee_id"),
        (Subtask, "assignee_id"),
        (Comment, "by_id"),
        (Activity, "by_id"),
        (Notif, "by_id"),
        (File, "by_id"),
    ),
    Task: ((Activity, "task_id"), (Notif, "task_id"), (File, "task_id")),
    Project: (
        (Event, "project_id"),
        (Notif, "project_id"),
        (ProjectCreationIntent, "project_id"),
    ),
}

_PROJECT_TASK_REFERENCES: tuple[tuple[type[Any], str], ...] = (
    (Activity, "task_id"),
    (Notif, "task_id"),
    (File, "task_id"),
)


def _null_references(
    connection: Any,
    tenant_id: uuid.UUID | None,
    references: tuple[tuple[type[Any], str], ...],
    match: Any,
) -> None:
    for model, column in references:
        table = model.__table__
        connection.execute(
            sa_update(table)
            .where(table.c.tenant_id == tenant_id, table.c[column] == match)
            .values(**{column: None})
        )


@event.listens_for(Session, "before_flush")
def _clear_references_on_parent_delete(
    session: Session, _flush_context: Any, _instances: Any
) -> None:
    connection = None
    for parent in session.deleted:
        references = _REFERENCES_TO_CLEAR.get(type(parent))
        if references is None:
            continue
        if connection is None:
            connection = session.connection()
        tenant_id = parent.tenant_id
        _null_references(connection, tenant_id, references, parent.id)
        if isinstance(parent, Project):
            task_ids = select(Task.id).where(
                Task.tenant_id == tenant_id, Task.project_id == parent.id
            )
            for model, column in _PROJECT_TASK_REFERENCES:
                table = model.__table__
                connection.execute(
                    sa_update(table)
                    .where(
                        table.c.tenant_id == tenant_id, table.c[column].in_(task_ids)
                    )
                    .values(**{column: None})
                )
