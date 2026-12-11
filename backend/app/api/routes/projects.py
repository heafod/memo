"""项目路由（R11 领域 API；动态随写操作同步产生，R5 读面由快照承载）。

R29（PR-13d）：列表行与快照共用 ``serializers.project_row``（不可见项目为 R24
裁剪行，已归档项目保留完整行）；不可见项目的 PATCH / DELETE 与不存在一致返回 404；
已归档项目只允许 PATCH 恰好 ``{archived: false}`` 与 DELETE，其他修改 409。
删除项目在同一事务里显式删掉该项目的事件、该项目及其任务上的通知、其任务的
子任务行；租户列外键为 RESTRICT，删除前由 ORM ``before_flush`` 把可空引用
（事件/通知/创建意向的 project_id，项目任务的动态/通知/文件 task_id）置 NULL，
其余子实体靠数据库 CASCADE。
PR-15a：提交后再删掉该项目文件在卷上的内容；删盘失败只记日志，仍返回 204
（库里的记录已删，内容成为孤儿文件，不影响任何读面）。
PR-15b（R25）：创建与 PATCH 用合并后的值（请求里有用请求值，否则用库里的值）
校验开始日期不晚于目标日期，否则 422；放在路径 404 与归档 409 之后。
"""

import logging
import uuid
from datetime import date
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import delete, or_
from sqlmodel import col, select

from app import crud_domain, services, visibility
from app.api import serializers
from app.api.deps import (
    CurrentUser,
    SessionDep,
    TenantContext,
    require_roles,
)
from app.api.routes.files import _content_path
from app.models import (
    Event,
    File,
    Notif,
    Project,
    Subtask,
    Task,
    TaskSubtaskLink,
)
from app.schemas import (
    ProjectCreate,
    ProjectHiddenPublic,
    ProjectOrderIn,
    ProjectPublic,
    ProjectUpdate,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/projects", tags=["projects"])

Manager = Annotated[TenantContext, Depends(require_roles("Owner", "Admin"))]
Creator = Annotated[TenantContext, Depends(require_roles("Owner", "Admin", "Member"))]


def _check_refs(session: SessionDep, payload: ProjectCreate | ProjectUpdate) -> None:
    fields = payload.model_dump(exclude_unset=True)
    if "team_id" in fields and fields["team_id"] is not None:
        if crud_domain.get_team(session, fields["team_id"]) is None:
            raise HTTPException(status_code=422, detail="所属团队不存在")
    if "lead_id" in fields and fields["lead_id"] is not None:
        if crud_domain.get_member(session, fields["lead_id"]) is None:
            raise HTTPException(status_code=422, detail="负责人成员不存在")
    if "member_ids" in fields:
        for member_id in fields["member_ids"]:
            if crud_domain.get_member(session, member_id) is None:
                raise HTTPException(status_code=422, detail="项目成员不存在")


def _check_dates(start: date | None, due: date | None) -> None:
    if start is not None and due is not None and start > due:
        raise HTTPException(status_code=422, detail="开始日期不能晚于目标日期")


@router.get("", response_model=list[ProjectPublic | ProjectHiddenPublic])
def list_projects(
    session: SessionDep, current_user: CurrentUser
) -> list[ProjectPublic | ProjectHiddenPublic]:
    """项目列表（R29）：行形状与快照 ``projects`` 同一序列化函数。"""
    mine = visibility.my_project_ids(session, current_user.member_id)
    return [
        serializers.project_row(session, p, visibility.is_hidden(p, mine))
        for p in session.exec(select(Project)).all()
    ]


@router.get("/{project_id}", response_model=ProjectPublic)
def get_project(
    project_id: uuid.UUID, session: SessionDep, current_user: CurrentUser
) -> ProjectPublic:
    """单项目读取：不存在或跨租户/不可见一律 404（R29 同一口径）。"""
    project = visibility.visible_project(session, current_user.member_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    return serializers.project_public(session, project)


@router.post("", response_model=ProjectPublic, status_code=201)
def create_project(
    payload: ProjectCreate, session: SessionDep, context: Creator
) -> ProjectPublic:
    current_user = context
    if session.exec(select(Project).where(Project.key == payload.key)).first():
        raise HTTPException(status_code=409, detail="该项目标识已存在")
    _check_refs(session, payload)
    _check_dates(payload.start, payload.due)
    fields = payload.model_dump(exclude_unset=True)
    member_ids = fields.pop("member_ids", [])
    project = Project(**fields)
    try:
        crud_domain.flush_new_project(session, project)
    except crud_domain.ProjectKeyConflict:
        # 并发下预检查通过后仍可能撞 ix_project_key（P19-AC2）
        raise HTTPException(status_code=409, detail="该项目标识已存在") from None
    crud_domain.set_project_members(session, project.id, member_ids)
    services.log_activity(
        session,
        "created project",
        current_user.member_id,
        project.id,
    )
    session.commit()
    session.refresh(project)
    return serializers.project_public(session, project)


@router.put("/order", status_code=204)
def reorder_projects(
    payload: ProjectOrderIn, session: SessionDep, context: Manager
) -> None:
    current_user = context
    """侧栏上移 / 下移：一次请求、一个事务写 order（PR-19 P19-AC3 / R23）。

    ``ids`` 必须恰好是当前可访问、未归档、未完成项目的一个排列；成功 204。
    先锁表再算集合，避免与新建 / 归档并发导致半更新。
    """
    # MySQL/InnoDB: lock all project rows (table-level SHARE ROW EXCLUSIVE is PostgreSQL-only).
    session.exec(select(Project.id).with_for_update()).all()
    current = visibility.orderable_projects(session, current_user.member_id)
    current_ids = {p.id for p in current}
    if len(payload.ids) != len(set(payload.ids)) or set(payload.ids) != current_ids:
        raise HTTPException(status_code=422, detail="项目顺序无效")
    by_id = {p.id: p for p in current}
    for index, project_id in enumerate(payload.ids):
        project = by_id[project_id]
        project.order = float(index)
        session.add(project)
    session.commit()


@router.patch(
    "/{project_id}", response_model=ProjectPublic, responses=visibility.ARCHIVED_409
)
def update_project(
    project_id: uuid.UUID,
    payload: ProjectUpdate,
    session: SessionDep,
    context: Manager,
) -> ProjectPublic:
    current_user = context
    project = visibility.visible_project(session, current_user.member_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    fields = payload.model_dump(exclude_unset=True)
    # R29：已归档项目只放行恰好 {archived: false}（取消归档）
    if project.archived and fields != {"archived": False}:
        visibility.raise_archived()
    _check_refs(session, payload)
    # AC17（PR-15b，R25 / R29）：只有请求体带了 start 或 due 才检查合并后的日期，
    # 库里已有颠倒日期时，改名、收藏、取消归档不受影响。
    if "start" in fields or "due" in fields:
        _check_dates(
            fields["start"] if "start" in fields else project.start,
            fields["due"] if "due" in fields else project.due,
        )
    member_ids = fields.pop("member_ids", None)
    archived_changed = "archived" in fields and fields["archived"] != project.archived
    for key, value in fields.items():
        setattr(project, key, value)
    if member_ids is not None:
        crud_domain.set_project_members(session, project.id, member_ids)
    if archived_changed and fields["archived"]:
        services.log_activity(session, "archived", current_user.member_id, project.id)
    session.add(project)
    session.commit()
    session.refresh(project)
    return serializers.project_public(session, project)


@router.delete("/{project_id}", status_code=204)
def delete_project(
    project_id: uuid.UUID, session: SessionDep, context: Manager
) -> None:
    current_user = context
    project = visibility.visible_project(session, current_user.member_id, project_id)
    if project is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    # R29：同一事务内显式删掉外键不会级联删除的行（对所有项目生效，不只已归档）
    task_ids = list(
        session.exec(select(Task.id).where(Task.project_id == project.id)).all()
    )
    subtask_ids = list(
        session.exec(
            select(TaskSubtaskLink.subtask_id).where(
                col(TaskSubtaskLink.parent_task_id).in_(task_ids)
            )
        ).all()
    )
    file_ids = list(
        session.exec(select(File.id).where(File.project_id == project.id)).all()
    )
    session.exec(delete(Event).where(col(Event.project_id) == project.id))
    session.exec(
        delete(Notif).where(
            or_(
                col(Notif.project_id) == project.id,
                col(Notif.task_id).in_(task_ids),
            )
        )
    )
    if subtask_ids:
        session.exec(delete(Subtask).where(col(Subtask.id).in_(subtask_ids)))
    session.delete(project)
    session.commit()
    # PR-15a：提交成功后再删盘；任何一个文件删不掉都只记日志，不改变 204
    for file_id in file_ids:
        try:
            _content_path(file_id).unlink(missing_ok=True)
        except OSError:
            logger.exception("删除项目 %s 的文件内容 %s 失败", project_id, file_id)


@router.post(
    "/{project_id}/duplicate",
    response_model=ProjectPublic,
    status_code=201,
    responses=visibility.ARCHIVED_409,
)
def duplicate_project(
    project_id: uuid.UUID, session: SessionDep, context: Creator
) -> ProjectPublic:
    current_user = context
    """复制项目（PR-18 AC28 / R28）：名加「 copy」，status=planning，milestones=[]，
    private 继承，members=[我, lead]，key 由 makeKey 生成；任务全复制且 status=todo，
    保留原 fav/created；一次事务（1 created project + 每任务 1 created）。
    """
    src = visibility.visible_project(session, current_user.member_id, project_id)
    if src is None:
        raise HTTPException(status_code=404, detail="项目不存在")
    if src.archived:
        visibility.raise_archived()
    actor = current_user.member_id
    new_name = f"{src.name} copy"
    excluded: set[str] = set()
    project: Project | None = None
    # 并发复制可能撞到同一 makeKey 候选；SAVEPOINT 回滚后换下一个，用尽则 409（P19-AC2 / 1722）
    for _ in range(64):
        key = crud_domain.make_project_key(session, new_name, excluded=excluded)
        if key is None:
            raise HTTPException(status_code=409, detail="该项目标识已存在")
        candidate = Project(
            key=key,
            name=new_name,
            status="planning",
            icon=src.icon,
            color=src.color,
            team_id=src.team_id,
            lead_id=src.lead_id,
            due=src.due,
            start=date.today(),  # 1722 ②：复制当天，不沿用源 start；start > due 也放行
            fav=False,
            desc=src.desc,
            milestones=[],
            private=src.private,
            archived=False,
            order=crud_domain.next_project_order_top(session),
        )
        try:
            crud_domain.flush_new_project(session, candidate)
        except crud_domain.ProjectKeyConflict:
            excluded.add(key)
            continue
        project = candidate
        break
    if project is None:
        raise HTTPException(status_code=409, detail="该项目标识已存在")
    member_ids = crud_domain.duplicate_member_ids(
        session, me_id=actor, lead_id=src.lead_id
    )
    crud_domain.set_project_members(session, project.id, member_ids)
    services.log_activity(session, "created project", actor, project.id)

    src_tasks = session.exec(
        select(Task).where(Task.project_id == src.id).order_by(col(Task.order))
    ).all()
    for src_task in src_tasks:
        labels = list(src_task.labels) if src_task.labels is not None else []
        task = Task(
            project_id=project.id,
            title=src_task.title,
            status="todo",
            assignee_id=src_task.assignee_id,
            priority=src_task.priority,
            due=src_task.due,
            start=src_task.start,
            labels=labels,
            desc=src_task.desc,
            estimate=src_task.estimate,
            order=src_task.order,  # 与 Q1 相同：任务 order 照抄
            fav=src_task.fav,
            recur=src_task.recur,
            key=crud_domain.next_task_key(session, project),
            created_at=src_task.created_at,
            completed_at=None,
        )
        session.add(task)
        session.flush()
        # deps 仍指向原任务 id（不 remap）
        crud_domain.set_task_deps(
            session, task.id, crud_domain.task_dep_ids(session, src_task.id)
        )
        crud_domain.copy_subtasks_for_task(session, src_task.id, task.id)
        services.log_activity(session, "created", actor, task.project_id, task.id)
        services.notify_assign(session, task, actor)

    session.commit()
    session.refresh(project)
    return serializers.project_public(session, project)
