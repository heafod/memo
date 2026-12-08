"""产品内辅助路由（R31）：模型配置 + 规范化建议 + 诊断；均须认证，不写领域库。"""

from fastapi import APIRouter

from app import assist
from app.api.deps import CurrentUser, SessionDep
from app.schemas import (
    AssistDiagnoseRequest,
    AssistDiagnoseResponse,
    AssistModelConfigPublic,
    AssistModelConfigUpdate,
    AssistNormalizeRequest,
    AssistNormalizeResponse,
)

router = APIRouter(tags=["assist"])


@router.get("/settings/assist-model", response_model=AssistModelConfigPublic)
def get_assist_model(
    session: SessionDep, current_user: CurrentUser
) -> AssistModelConfigPublic:
    """读取实例级辅助模型配置；密钥脱敏（IA-AC5）。"""
    _ = current_user
    return assist.config_public(assist.get_config(session))


@router.put("/settings/assist-model", response_model=AssistModelConfigPublic)
def put_assist_model(
    payload: AssistModelConfigUpdate,
    session: SessionDep,
    current_user: CurrentUser,
) -> AssistModelConfigPublic:
    """配置实例级模型调用端点（方向 A）；密钥不进仓库。"""
    _ = current_user
    row = assist.upsert_config(session, payload)
    return assist.config_public(row)


@router.post("/assist/normalize", response_model=AssistNormalizeResponse)
def post_assist_normalize(
    payload: AssistNormalizeRequest,
    session: SessionDep,
    current_user: CurrentUser,
) -> AssistNormalizeResponse:
    """填写规范化建议（IA-AC2）：仅返回建议，不写库。"""
    _ = current_user
    return assist.normalize(session, payload)


@router.post("/assist/diagnose", response_model=AssistDiagnoseResponse)
def post_assist_diagnose(
    payload: AssistDiagnoseRequest,
    session: SessionDep,
    current_user: CurrentUser,
) -> AssistDiagnoseResponse:
    """项目/任务/工作台诊断（IA-AC3）：只读有据，不写库。"""
    return assist.diagnose(session, current_user.member_id, payload)
