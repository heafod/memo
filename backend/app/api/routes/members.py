"""成员路由（R11 领域 API；R5：纯数据实体；多租户角色矩阵 AC-12）。

成员数据只在当前租户业务库；控制面 membership 记录账号与租户内 Member 的映射。
新增已存在平台账号的邮箱时复用同一账号，只新增当前租户 membership（AC-16）。
"""

import uuid
from typing import Annotated

from fastapi import APIRouter, Depends, HTTPException
from sqlmodel import Session, select

from app import crud_domain
from app.api import serializers
from app.api.deps import (
    CurrentContext,
    SessionDep,
    TenantContext,
    require_roles,
)
from app.control import crud as control_crud
from app.control.bootstrap import SENTINEL_PASSWORD_HASH
from app.control.db import control_engine
from app.control.models import TenantMembership
from app.models import Member, User
from app.schemas import MemberCreate, MemberPublic, MemberUpdate

router = APIRouter(prefix="/members", tags=["members"])

Manager = Annotated[TenantContext, Depends(require_roles("Owner", "Admin"))]


def _membership_for_member(
    control: Session, tenant_id: uuid.UUID, member_id: uuid.UUID
) -> TenantMembership | None:
    return control.exec(
        select(TenantMembership)
        .where(TenantMembership.tenant_id == tenant_id)
        .where(TenantMembership.member_id == member_id)
    ).first()


@router.get("", response_model=list[MemberPublic])
def list_members(session: SessionDep, _context: CurrentContext) -> list[MemberPublic]:
    return [serializers.member_public(m) for m in session.exec(select(Member)).all()]


@router.get("/{member_id}", response_model=MemberPublic)
def get_member(
    member_id: uuid.UUID, session: SessionDep, _context: CurrentContext
) -> MemberPublic:
    """单成员读取：不存在或跨租户一律 404。"""
    member = crud_domain.get_member(session, member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="成员不存在")
    return serializers.member_public(member)


@router.post("", response_model=MemberPublic, status_code=201)
def create_member(
    payload: MemberCreate, session: SessionDep, context: Manager
) -> MemberPublic:
    if crud_domain.get_member_by_email(session, payload.email) is not None:
        raise HTTPException(status_code=409, detail="该邮箱的成员已存在")
    if (
        payload.team_id is not None
        and crud_domain.get_team(session, payload.team_id) is None
    ):
        raise HTTPException(status_code=422, detail="所属团队不存在")

    with Session(control_engine) as control:
        platform_user = control_crud.get_platform_user_by_username(
            control, payload.email
        )
        if platform_user is not None:
            existing = control_crud.get_membership(
                control, platform_user.id, context.tenant.id
            )
            if existing is not None:
                raise HTTPException(status_code=409, detail="该账号已属于本租户")

    member = Member(**payload.model_dump())
    session.add(member)
    session.commit()
    session.refresh(member)

    if platform_user is not None:
        mirror = session.get(User, platform_user.id)
        if mirror is None:
            mirror = User(
                id=platform_user.id,
                username=platform_user.username,
                hashed_password=SENTINEL_PASSWORD_HASH,
            )
            session.add(mirror)
            session.commit()
        with Session(control_engine) as control:
            control.add(
                TenantMembership(
                    user_id=platform_user.id,
                    tenant_id=context.tenant.id,
                    member_id=member.id,
                    role=member.role,
                )
            )
            control.commit()
    return serializers.member_public(member)


@router.patch("/{member_id}", response_model=MemberPublic)
def update_member(
    member_id: uuid.UUID,
    payload: MemberUpdate,
    session: SessionDep,
    context: Manager,
) -> MemberPublic:
    member = crud_domain.get_member(session, member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="成员不存在")
    fields = payload.model_dump(exclude_unset=True)
    if "email" in fields and fields["email"] != member.email:
        if crud_domain.get_member_by_email(session, fields["email"]) is not None:
            raise HTTPException(status_code=409, detail="该邮箱的成员已存在")
    if (
        "team_id" in fields
        and fields["team_id"] is not None
        and crud_domain.get_team(session, fields["team_id"]) is None
    ):
        raise HTTPException(status_code=422, detail="所属团队不存在")
    for key, value in fields.items():
        setattr(member, key, value)
    session.add(member)
    session.commit()
    session.refresh(member)

    if "role" in fields:
        with Session(control_engine) as control:
            membership = _membership_for_member(control, context.tenant.id, member.id)
            if membership is not None:
                membership.role = member.role
                membership.membership_version += 1
                control.add(membership)
                control.commit()
    return serializers.member_public(member)


@router.delete("/{member_id}", status_code=204)
def delete_member(member_id: uuid.UUID, session: SessionDep, context: Manager) -> None:
    member = crud_domain.get_member(session, member_id)
    if member is None:
        raise HTTPException(status_code=404, detail="成员不存在")
    with Session(control_engine) as control:
        membership = _membership_for_member(control, context.tenant.id, member.id)
        if membership is not None:
            membership.status = "revoked"
            membership.membership_version += 1
            control.add(membership)
            control.commit()
    session.delete(member)
    session.commit()
