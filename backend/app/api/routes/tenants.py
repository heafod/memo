"""平台租户管理路由：开通、停用、恢复；删除仅运维 CLI（AC-9/10/11/12/19）。"""

from __future__ import annotations

import uuid
from datetime import datetime

from fastapi import APIRouter, HTTPException, status
from pydantic import BaseModel, Field
from sqlmodel import Session, col, select

from app.api.deps import PlatformContextDep
from app.control import lifecycle, provisioning
from app.control.db import control_engine
from app.control.models import Tenant
from app.tenancy.constants import DEFAULT_RETENTION_DAYS

router = APIRouter(prefix="/tenants", tags=["tenants"])


class TenantCreateIn(BaseModel):
    slug: str
    name: str
    owner_username: str
    retention_days: int = Field(default=DEFAULT_RETENTION_DAYS, ge=1, le=3650)


class TenantPublic(BaseModel):
    id: uuid.UUID
    slug: str
    name: str
    status: str
    current_step: str | None
    retention_days: int
    created_at: datetime


def _public(tenant: Tenant) -> TenantPublic:
    return TenantPublic.model_validate(provisioning.tenant_public_dict(tenant))


def _handle(exc: lifecycle.TenantLifecycleError) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


@router.post("", response_model=TenantPublic, status_code=status.HTTP_201_CREATED)
def create_tenant(payload: TenantCreateIn, context: PlatformContextDep) -> TenantPublic:
    try:
        tenant = provisioning.provision_tenant(
            slug=payload.slug,
            name=payload.name,
            owner_username=payload.owner_username,
            retention_days=payload.retention_days,
            operator=context.platform_user.username,
            request_id=context.request_id,
        )
    except provisioning.TenantProvisionError as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    return _public(tenant)


@router.get("", response_model=list[TenantPublic])
def list_tenants(context: PlatformContextDep) -> list[TenantPublic]:
    del context
    with Session(control_engine) as session:
        tenants = session.exec(select(Tenant).order_by(col(Tenant.created_at))).all()
        return [_public(tenant) for tenant in tenants]


@router.post("/{tenant_id}/disable", response_model=TenantPublic)
def disable_tenant(tenant_id: uuid.UUID, context: PlatformContextDep) -> TenantPublic:
    try:
        tenant = lifecycle.disable_tenant(
            tenant_id, operator=context.platform_user.username
        )
    except lifecycle.TenantLifecycleError as exc:
        raise _handle(exc) from exc
    return _public(tenant)


@router.post("/{tenant_id}/enable", response_model=TenantPublic)
def enable_tenant(tenant_id: uuid.UUID, context: PlatformContextDep) -> TenantPublic:
    try:
        tenant = lifecycle.enable_tenant(
            tenant_id, operator=context.platform_user.username
        )
    except lifecycle.TenantLifecycleError as exc:
        raise _handle(exc) from exc
    return _public(tenant)


@router.post("/{tenant_id}/restore", response_model=TenantPublic)
def restore_tenant(tenant_id: uuid.UUID, context: PlatformContextDep) -> TenantPublic:
    try:
        tenant = lifecycle.restore_tenant(
            tenant_id, operator=context.platform_user.username
        )
    except lifecycle.TenantLifecycleError as exc:
        raise _handle(exc) from exc
    return _public(tenant)


@router.delete("/{tenant_id}", status_code=status.HTTP_403_FORBIDDEN)
def delete_tenant_denied(tenant_id: uuid.UUID, context: PlatformContextDep) -> None:
    del tenant_id, context
    raise HTTPException(
        status_code=status.HTTP_403_FORBIDDEN,
        detail="租户删除仅允许运维 CLI 双人复核",
    )
