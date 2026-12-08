from fastapi import APIRouter

from app.api.routes import (
    assist,
    comments,
    events,
    files,
    members,
    notifs,
    platform,
    preferences,
    project_creations,
    projects,
    saved_views,
    snapshot,
    subtasks,
    tasks,
    teams,
    tenants,
)

# 领域路由（auth、snapshot、tasks、projects、members、teams、comments、activity、
# notifs、files、events、saved-views、preferences）自 PR-3/PR-4 起在此挂载。
# PR-17：subtasks 写端点（R27）。
# PR-5：events / saved-views 写端点；PR-6：files 上传与内容下载（R4b）。
api_router = APIRouter()
api_router.include_router(snapshot.router)
api_router.include_router(projects.router)
api_router.include_router(project_creations.router)
api_router.include_router(tasks.router)
api_router.include_router(members.router)
api_router.include_router(teams.router)
api_router.include_router(comments.router)
api_router.include_router(subtasks.router)
api_router.include_router(notifs.router)
api_router.include_router(preferences.router)
api_router.include_router(events.router)
api_router.include_router(saved_views.router)
api_router.include_router(files.router)
api_router.include_router(assist.router)
api_router.include_router(tenants.router)
api_router.include_router(platform.router)
