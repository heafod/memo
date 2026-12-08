"""Account-private durable creation endpoints; legacy project POST stays compatible."""

from fastapi import APIRouter, HTTPException
from sqlalchemy import Engine
from sqlmodel import Session

from app import project_creation
from app.api.deps import CurrentUser, SessionDep
from app.schemas import CreationOrderInput, CreationResult, ProjectCreationInput

router = APIRouter(prefix="/project-creations", tags=["project-creations"])


def _tenant_engine(session: Session) -> Engine:
    bind = session.get_bind()
    if not isinstance(bind, Engine):
        raise HTTPException(status_code=500, detail="租户数据库连接不可用")
    return bind


@router.post("/{intent_id}", response_model=CreationResult)
def create(
    intent_id: str,
    payload: ProjectCreationInput,
    session: SessionDep,
    current_user: CurrentUser,
) -> CreationResult:
    engine = _tenant_engine(session)
    tenant_id = session.tenant_id
    user_id = current_user.id
    member_id = current_user.member_id
    session.rollback()
    return project_creation.create_or_retry(
        engine, tenant_id, user_id, member_id, intent_id, payload
    )


@router.get("/{intent_id}", response_model=CreationResult)
def read(
    intent_id: str, session: SessionDep, current_user: CurrentUser
) -> CreationResult:
    return project_creation.read_creation(
        session, current_user.id, current_user.member_id, intent_id
    )


@router.patch("/{intent_id}/order", status_code=204)
def order(
    intent_id: str,
    payload: CreationOrderInput,
    session: SessionDep,
    current_user: CurrentUser,
) -> None:
    engine = _tenant_engine(session)
    tenant_id = session.tenant_id
    user_id = current_user.id
    member_id = current_user.member_id
    session.rollback()
    project_creation.order_creation(
        engine, tenant_id, user_id, member_id, intent_id, payload
    )
