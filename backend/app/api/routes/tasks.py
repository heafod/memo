"""任务路由（R11 领域 API；R2 通知投递：assign 与 update 逐类；动态随写同步产生）。

activity verb 对齐原型动词表（``prototype/src/actions/actions.js`` 的 applyPatch）：
status→done 记 completed、其余状态迁移记 moved；assignee 记 assigned；priority 记
changed priority of；due/start 记 changed due/start date of；labels 记 updated
labels on；title 记 renamed；recur 记 set repeat on；estimate 记 estimated；
deps 记 updated dependencies of；跨项目迁移记 moved；创建记 created。

R29（PR-13d）：不可见项目的任务等同不存在（路径 404「任务不存在」；请求体里的
项目 422「所属项目不存在」、依赖 422「依赖任务不存在」）；已归档项目里的任务不进
列表，写入、在其下新建或移进已归档项目返回 409。依赖指向已归档项目里的任务放行
（被写入的是可见、未归档的那条任务）。判定顺序见 ``app.visibility``。
"""

import uuid

from fastapi import APIRouter, HTTPException
from sqlmodel import select

from app import crud_domain, services, visibility
from app.api import serializers
from app.api.deps import CurrentUser, SessionDep
from app.models import Project, Task, get_datetime_utc
from app.schemas import TaskCreate, TaskPublic, TaskUpdate

router = APIRouter(prefix="/tasks", tags=["tasks"])


def _check_task_refs(
    session: SessionDep,
    current_user: CurrentUser,
    project_id: uuid.UUID | None,
    assignee_id: uuid.UUID | None,
    dep_ids: list[uuid.UUID] | None,
) -> Project | None:
    """请求体引用校验（422）；返回可见的目标项目（未指定时为 None）。"""
    project = None
    if project_id is not None:
        project = visibility.visible_project(
            session, current_user.member_id, project_id
        )
        if project is None:
            raise HTTPException(status_code=422, detail="所属项目不存在")
    if assignee_id is not None and crud_domain.get_member(session, assignee_id) is None:
        raise HTTPException(status_code=422, detail="负责人成员不存在")
    for dep_id in dep_ids or []:
        if visibility.visible_task(session, current_user.member_id, dep_id) is None:
            raise HTTPException(status_code=422, detail="依赖任务不存在")
    return project


@router.get("", response_model=list[TaskPublic])
def list_tasks(session: SessionDep, current_user: CurrentUser) -> list[TaskPublic]:
    """任务列表（R29）：不可见项目与已归档项目的任务不出现。"""
    withheld = visibility.withheld_project_ids(session, current_user.member_id)
    return [
        serializers.task_public(session, t)
        for t in session.exec(select(Task)).all()
        if t.project_id not in withheld
    ]


@router.get("/{task_id}", response_model=TaskPublic)
def get_task(
    task_id: uuid.UUID, session: SessionDep, current_user: CurrentUser
) -> TaskPublic:
    """单任务读取：不存在、跨租户或不可见一律 404（R29 同一口径）。"""
    found = visibility.visible_task(session, current_user.member_id, task_id)
    if found is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    task, _project = found
    return serializers.task_public(session, task)


@router.post(
    "",
    response_model=TaskPublic,
    status_code=201,
    responses=visibility.ARCHIVED_409,
)
def create_task(
    payload: TaskCreate, session: SessionDep, current_user: CurrentUser
) -> TaskPublic:
    project = _check_task_refs(
        session, current_user, payload.project_id, payload.assignee_id, payload.dep_ids
    )
    if project is None:  # project_id 必填，_check_task_refs 已 422；此处仅类型收窄
        raise HTTPException(status_code=422, detail="所属项目不存在")
    if project.archived:
        visibility.raise_archived()
    fields = payload.model_dump(exclude_unset=True)
    dep_ids = fields.pop("dep_ids", [])
    task = Task(
        **fields,
        key=crud_domain.next_task_key(session, project),
        order=crud_domain.next_task_order(session, project.id),
        completed_at=get_datetime_utc() if fields.get("status") == "done" else None,
    )
    session.add(task)
    session.flush()
    crud_domain.set_task_deps(session, task.id, dep_ids)
    actor = current_user.member_id
    services.log_activity(session, "created", actor, task.project_id, task.id)
    services.notify_assign(session, task, actor)
    session.commit()
    session.refresh(task)
    return serializers.task_public(session, task)


@router.patch(
    "/{task_id}", response_model=TaskPublic, responses=visibility.ARCHIVED_409
)
def update_task(
    task_id: uuid.UUID,
    payload: TaskUpdate,
    session: SessionDep,
    current_user: CurrentUser,
) -> TaskPublic:
    found = visibility.visible_task(session, current_user.member_id, task_id)
    if found is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    task, current_project = found
    if current_project.archived:
        visibility.raise_archived()
    fields = payload.model_dump(exclude_unset=True)
    target_project = _check_task_refs(
        session,
        current_user,
        fields.get("project_id"),
        fields.get("assignee_id") if "assignee_id" in fields else None,
        fields.get("dep_ids"),
    )
    if target_project is not None and target_project.archived:
        visibility.raise_archived()
    dep_ids = fields.pop("dep_ids", None)
    actor = current_user.member_id

    old_status = task.status
    old_assignee = task.assignee_id
    assign_changed = "assignee_id" in fields and fields["assignee_id"] != old_assignee

    # 逐字段套用并记动态（原型 applyPatch 语义：无变化字段不记）
    if "status" in fields and fields["status"] != old_status:
        new_status = fields["status"]
        if new_status == "done":
            task.completed_at = get_datetime_utc()
            services.log_activity(session, "completed", actor, task.project_id, task.id)
        else:
            if old_status == "done":
                task.completed_at = None
            services.log_activity(
                session,
                "moved",
                actor,
                task.project_id,
                task.id,
                f"from {old_status} to {new_status}",
            )
        task.status = new_status
    if assign_changed:
        task.assignee_id = fields["assignee_id"]
        services.log_activity(session, "assigned", actor, task.project_id, task.id)
    if "priority" in fields and fields["priority"] != task.priority:
        services.log_activity(
            session, "changed priority of", actor, task.project_id, task.id
        )
        task.priority = fields["priority"]
    if "due" in fields and fields["due"] != task.due:
        services.log_activity(
            session, "changed due date of", actor, task.project_id, task.id
        )
        task.due = fields["due"]
    if "start" in fields and fields["start"] != task.start:
        services.log_activity(
            session, "changed start date of", actor, task.project_id, task.id
        )
        task.start = fields["start"]
    if "labels" in fields and fields["labels"] != task.labels:
        services.log_activity(
            session, "updated labels on", actor, task.project_id, task.id
        )
        task.labels = fields["labels"]
    if "title" in fields and fields["title"] != task.title:
        services.log_activity(session, "renamed", actor, task.project_id, task.id)
        task.title = fields["title"]
    if "recur" in fields and fields["recur"] != task.recur:
        services.log_activity(session, "set repeat on", actor, task.project_id, task.id)
        task.recur = fields["recur"]
    if "estimate" in fields and fields["estimate"] != task.estimate:
        services.log_activity(session, "estimated", actor, task.project_id, task.id)
        task.estimate = fields["estimate"]
    if "project_id" in fields and fields["project_id"] != task.project_id:
        task.project_id = fields["project_id"]
        services.log_activity(session, "moved", actor, task.project_id, task.id)
    if "order" in fields:
        task.order = fields["order"]
    if "fav" in fields:
        task.fav = fields["fav"]
    if "desc" in fields:
        task.desc = fields["desc"]

    if dep_ids is not None:
        crud_domain.set_task_deps(session, task.id, dep_ids)
        services.log_activity(
            session, "updated dependencies of", actor, task.project_id, task.id
        )

    task.updated_at = get_datetime_utc()
    session.add(task)
    session.flush()

    # R2 通知：assign → 新 assignee；其余字段更新 → update 事件投 assignee/lead
    if assign_changed:
        services.notify_assign(session, task, actor)
    non_assign_changed = any(
        key in fields
        for key in (
            "status",
            "priority",
            "due",
            "start",
            "labels",
            "title",
            "recur",
            "estimate",
            "project_id",
            "desc",
        )
    )
    if non_assign_changed:
        services.notify_task_event(
            session, "update", task, actor, "updated", task.title
        )

    session.commit()
    session.refresh(task)
    return serializers.task_public(session, task)


@router.delete("/{task_id}", status_code=204, responses=visibility.ARCHIVED_409)
def delete_task(
    task_id: uuid.UUID, session: SessionDep, current_user: CurrentUser
) -> None:
    found = visibility.visible_task(session, current_user.member_id, task_id)
    if found is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    task, project = found
    if project.archived:
        visibility.raise_archived()
    crud_domain.delete_task_cascade(session, task)
    session.commit()


@router.post(
    "/{task_id}/duplicate",
    response_model=TaskPublic,
    status_code=201,
    responses=visibility.ARCHIVED_409,
)
def duplicate_task(
    task_id: uuid.UUID, session: SessionDep, current_user: CurrentUser
) -> TaskPublic:
    """复制任务（PR-18 AC28 / R28）：新 key，标题加「 (copy)」，fav=false，created 现时；
    字段与 deps（仍指向原 id）照抄；新建子任务行；不复制评论 / 文件；一次事务一条 created。
    """
    found = visibility.visible_task(session, current_user.member_id, task_id)
    if found is None:
        raise HTTPException(status_code=404, detail="任务不存在")
    src, project = found
    if project.archived:
        visibility.raise_archived()
    actor = current_user.member_id
    labels = list(src.labels) if src.labels is not None else []
    task = Task(
        project_id=src.project_id,
        title=f"{src.title} (copy)",
        status=src.status,
        assignee_id=src.assignee_id,
        priority=src.priority,
        due=src.due,
        start=src.start,
        labels=labels,
        desc=src.desc,
        estimate=src.estimate,
        order=src.order,
        fav=False,
        recur=src.recur,
        key=crud_domain.next_task_key(session, project),
        completed_at=src.completed_at if src.status == "done" else None,
    )
    session.add(task)
    session.flush()
    crud_domain.set_task_deps(
        session, task.id, crud_domain.task_dep_ids(session, src.id)
    )
    crud_domain.copy_subtasks_for_task(session, src.id, task.id)
    services.log_activity(session, "created", actor, task.project_id, task.id)
    services.notify_assign(session, task, actor)
    session.commit()
    session.refresh(task)
    return serializers.task_public(session, task)
