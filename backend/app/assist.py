"""产品内辅助：模型配置、填写规范化、项目/任务诊断（R31 / IA-AC1–IA-AC7）。

- 协议：OpenAI 兼容 chat completions。
- 诊断：facts-then-prose——先用当前账号可见的产品事实，再生成中文表述；点名实体须有据。
- 本模块不写领域实体；确认写入由调用方走既有 HTTP 写路径。
"""

from __future__ import annotations

import json
import re
import uuid
from datetime import date
from typing import Any

import httpx
from fastapi import HTTPException
from sqlmodel import Session, select

from app import visibility
from app.models import AssistModelConfig, Project, Task, get_datetime_utc
from app.schemas import (
    AssistDiagnoseRequest,
    AssistDiagnoseResponse,
    AssistModelConfigPublic,
    AssistModelConfigUpdate,
    AssistNormalizeRequest,
    AssistNormalizeResponse,
    AssistNormalizeSuggestion,
)

SINGLETON_ID = uuid.UUID("00000000-0000-4000-8000-000000000031")

_UNCONFIGURED = "尚未配置模型调用端点，请先在设置中配置"
_UNREACHABLE = "模型端点不可达或凭证无效"
_BAD_RESPONSE = "模型返回无法解析，请稍后重试"


def mask_api_key(api_key: str) -> str:
    """读取脱敏：有密钥时返回末 4 位前加掩码，无密钥返回空。"""
    if not api_key:
        return ""
    if len(api_key) <= 4:
        return "••••"
    return f"••••{api_key[-4:]}"


def get_config(session: Session) -> AssistModelConfig | None:
    return session.get(AssistModelConfig, SINGLETON_ID)


def config_public(row: AssistModelConfig | None) -> AssistModelConfigPublic:
    if row is None or not (row.endpoint_url and row.model_id):
        return AssistModelConfigPublic(configured=False)
    return AssistModelConfigPublic(
        configured=True,
        endpoint_url=row.endpoint_url,
        model_id=row.model_id,
        api_key_masked=mask_api_key(row.api_key) if row.api_key else None,
    )


def upsert_config(
    session: Session, payload: AssistModelConfigUpdate
) -> AssistModelConfig:
    row = get_config(session)
    keep_key = payload.api_key is None or payload.api_key == ""
    if row is None:
        if keep_key:
            raise HTTPException(status_code=422, detail="首次配置须提供密钥")
        row = AssistModelConfig(
            id=SINGLETON_ID,
            endpoint_url=payload.endpoint_url,
            model_id=payload.model_id,
            api_key=payload.api_key or "",
            updated_at=get_datetime_utc(),
        )
    else:
        row.endpoint_url = payload.endpoint_url
        row.model_id = payload.model_id
        if not keep_key:
            row.api_key = payload.api_key or ""
        row.updated_at = get_datetime_utc()
    session.add(row)
    session.commit()
    session.refresh(row)
    return row


def require_configured(session: Session) -> AssistModelConfig:
    row = get_config(session)
    if row is None or not row.endpoint_url or not row.model_id or not row.api_key:
        raise HTTPException(status_code=503, detail=_UNCONFIGURED)
    return row


def _chat_completions(
    config: AssistModelConfig, messages: list[dict[str, str]], *, timeout: float = 30.0
) -> str:
    base = config.endpoint_url.rstrip("/")
    if base.endswith("/chat/completions"):
        url = base
    elif base.endswith("/v1"):
        url = f"{base}/chat/completions"
    else:
        url = f"{base}/chat/completions"
    headers = {
        "Authorization": f"Bearer {config.api_key}",
        "Content-Type": "application/json",
    }
    body = {
        "model": config.model_id,
        "messages": messages,
        "temperature": 0.2,
    }
    try:
        with httpx.Client(timeout=timeout) as client:
            resp = client.post(url, headers=headers, json=body)
    except httpx.HTTPError:
        raise HTTPException(status_code=503, detail=_UNREACHABLE) from None
    if resp.status_code >= 400:
        raise HTTPException(status_code=503, detail=_UNREACHABLE)
    try:
        data = resp.json()
        content = data["choices"][0]["message"]["content"]
        if not isinstance(content, str) or not content.strip():
            raise ValueError("empty")
        return content.strip()
    except KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError:
        raise HTTPException(status_code=503, detail=_BAD_RESPONSE) from None


def _extract_json_object(text: str) -> dict[str, Any]:
    text = text.strip()
    if text.startswith("```"):
        text = re.sub(r"^```(?:json)?\s*", "", text)
        text = re.sub(r"\s*```$", "", text)
    try:
        obj = json.loads(text)
        if isinstance(obj, dict):
            return obj
    except json.JSONDecodeError:
        pass
    match = re.search(r"\{[\s\S]*\}", text)
    if match:
        obj = json.loads(match.group(0))
        if isinstance(obj, dict):
            return obj
    raise ValueError("no json object")


def _opt_str(value: Any, max_len: int) -> str | None:
    if value is None:
        return None
    text = value if isinstance(value, str) else str(value)
    text = text.strip()
    if not text:
        return None
    return text[:max_len]


def _strip_html(html: str) -> str:
    return re.sub(r"<[^>]+>", "", html or "").strip()


def normalize(
    session: Session, payload: AssistNormalizeRequest
) -> AssistNormalizeResponse:
    config = require_configured(session)
    fields: dict[str, Any] = {"entity_type": payload.entity_type}
    if payload.entity_type == "project":
        fields["name"] = payload.name or ""
        fields["desc"] = payload.desc or ""
    else:
        fields["title"] = payload.title or ""
        fields["desc"] = payload.desc or ""
        if payload.status is not None:
            fields["status"] = payload.status
        if payload.priority is not None:
            fields["priority"] = payload.priority
        if payload.due is not None:
            fields["due"] = payload.due
    system = (
        "你是 memo 产品内填写规范化助手。根据用户给出的既有字段，返回 JSON 对象，"
        "只包含建议修改的字段键（name/title/desc/status/priority/due）以及 summary（中文简述）。"
        "不得发明业务新字段；描述保持简洁中文；不要输出 Markdown 围栏以外的说明。"
    )
    user = "请规范化以下字段并返回 JSON：\n" + json.dumps(fields, ensure_ascii=False)
    raw = _chat_completions(
        config,
        [{"role": "system", "content": system}, {"role": "user", "content": user}],
    )
    try:
        obj = _extract_json_object(raw)
    except ValueError, json.JSONDecodeError:
        raise HTTPException(status_code=503, detail=_BAD_RESPONSE) from None
    suggestion = AssistNormalizeSuggestion(
        name=(
            _opt_str(obj.get("name"), 120) if payload.entity_type == "project" else None
        ),
        title=(
            _opt_str(obj.get("title"), 200) if payload.entity_type == "task" else None
        ),
        desc=_opt_str(obj.get("desc"), 4000),
        status=_opt_str(obj.get("status"), 16),
        priority=_opt_str(obj.get("priority"), 16),
        due=_opt_str(obj.get("due"), 32),
        summary=_opt_str(obj.get("summary"), 500) or "已生成规范化建议，请确认后保存。",
    )
    if payload.entity_type == "project":
        if not suggestion.name:
            suggestion.name = (payload.name or "").strip() or "未命名项目"
        if suggestion.desc is None:
            suggestion.desc = (payload.desc or "").strip()
    else:
        if not suggestion.title:
            suggestion.title = (payload.title or "").strip() or "未命名任务"
        if suggestion.desc is None:
            suggestion.desc = (payload.desc or "").strip()
    return AssistNormalizeResponse(suggestion=suggestion)


def _project_facts(
    session: Session, member_id: uuid.UUID | None, project: Project
) -> list[str]:
    facts: list[str] = []
    today = date.today()
    label = f"项目「{project.name}」"
    if not (project.desc or "").strip():
        facts.append(f"{label}缺少描述。")
    if project.lead_id is None:
        facts.append(f"{label}未指定负责人。")
    if project.due is None:
        facts.append(f"{label}未设置截止日期。")
    elif project.due < today and project.status != "complete" and not project.archived:
        facts.append(f"{label}已逾期（截止 {project.due.isoformat()}）。")
    if project.status == "complete" and project.due and project.due > today:
        facts.append(f"{label}状态为已完成，但截止日期仍在未来。")
    tasks = [
        t
        for t in session.exec(select(Task).where(Task.project_id == project.id)).all()
        if visibility.visible_task(session, member_id, t.id) is not None
    ]
    open_tasks = [t for t in tasks if t.status != "done"]
    overdue = [t for t in open_tasks if t.due and t.due < today]
    no_assignee = [t for t in open_tasks if t.assignee_id is None]
    empty_desc = [t for t in open_tasks if not _strip_html(t.desc or "")]
    if overdue:
        sample = "、".join(f"「{t.title}」" for t in overdue[:3])
        more = f" 等 {len(overdue)} 条" if len(overdue) > 3 else ""
        facts.append(f"{label}下有逾期任务：{sample}{more}。")
    if no_assignee:
        sample = "、".join(f"「{t.title}」" for t in no_assignee[:3])
        facts.append(f"{label}下有未指定负责人的任务：{sample}。")
    if empty_desc:
        sample = "、".join(f"「{t.title}」" for t in empty_desc[:3])
        facts.append(f"{label}下有描述空缺的任务：{sample}。")
    return facts


def _task_facts(session: Session, member_id: uuid.UUID | None, task: Task) -> list[str]:
    facts: list[str] = []
    today = date.today()
    label = f"任务「{task.title}」"
    project = visibility.visible_project(session, member_id, task.project_id)
    if project is not None:
        facts.append(f"{label}属于可见项目「{project.name}」。")
    if task.assignee_id is None:
        facts.append(f"{label}未指定负责人。")
    if task.due is None and task.status != "done":
        facts.append(f"{label}未设置截止日期。")
    elif task.due and task.due < today and task.status != "done":
        facts.append(f"{label}已逾期（截止 {task.due.isoformat()}）。")
    if not _strip_html(task.desc or ""):
        facts.append(f"{label}描述空缺。")
    if task.status == "done" and task.due and task.due > today:
        facts.append(f"{label}已完成，但截止日期仍在未来。")
    if task.priority in ("none", "") and task.status not in ("done", "backlog"):
        facts.append(f"{label}优先级未设置，可能影响排期。")
    return facts


def _workbench_facts(session: Session, member_id: uuid.UUID | None) -> list[str]:
    facts: list[str] = []
    today = date.today()
    withheld = visibility.withheld_project_ids(session, member_id)
    projects = [
        p
        for p in session.exec(select(Project)).all()
        if p.id not in withheld and not p.archived
    ]
    tasks = [
        t for t in session.exec(select(Task)).all() if t.project_id not in withheld
    ]
    open_tasks = [t for t in tasks if t.status != "done"]
    overdue = [t for t in open_tasks if t.due and t.due < today]
    no_assignee = [t for t in open_tasks if t.assignee_id is None]
    empty_desc = [t for t in open_tasks if not _strip_html(t.desc or "")]
    no_lead = [p for p in projects if p.lead_id is None]
    if overdue:
        sample = "、".join(f"「{t.title}」" for t in overdue[:5])
        facts.append(f"工作台可见范围内有 {len(overdue)} 条逾期任务，例如：{sample}。")
    if no_assignee:
        sample = "、".join(f"「{t.title}」" for t in no_assignee[:5])
        facts.append(f"有 {len(no_assignee)} 条任务未指定负责人，例如：{sample}。")
    if empty_desc:
        sample = "、".join(f"「{t.title}」" for t in empty_desc[:5])
        facts.append(f"有 {len(empty_desc)} 条任务描述空缺，例如：{sample}。")
    if no_lead:
        sample = "、".join(f"「{p.name}」" for p in no_lead[:5])
        facts.append(f"有 {len(no_lead)} 个项目未指定负责人，例如：{sample}。")
    if not facts:
        facts.append("当前工作台可见范围内未见明显逾期、缺负责人或描述空缺问题。")
    return facts


def diagnose(
    session: Session, member_id: uuid.UUID | None, payload: AssistDiagnoseRequest
) -> AssistDiagnoseResponse:
    facts: list[str] = []
    if payload.scope == "project":
        if payload.project_id is None:
            raise HTTPException(status_code=422, detail="须指定项目")
        project = visibility.visible_project(session, member_id, payload.project_id)
        if project is None:
            raise HTTPException(status_code=404, detail="项目不存在")
        facts = _project_facts(session, member_id, project)
        if not facts:
            facts = [f"项目「{project.name}」当前未见明显管理或完成阻碍。"]
    elif payload.scope == "task":
        if payload.task_id is None:
            raise HTTPException(status_code=422, detail="须指定任务")
        found = visibility.visible_task(session, member_id, payload.task_id)
        if found is None:
            raise HTTPException(status_code=404, detail="任务不存在")
        task, _project = found
        facts = _task_facts(session, member_id, task)
        if not facts:
            facts = [f"任务「{task.title}」当前未见明显问题。"]
    else:
        facts = _workbench_facts(session, member_id)

    config = require_configured(session)
    system = (
        "你是 memo 产品内诊断助手。只根据给定事实写一段中文诊断建议（可分点），"
        "指出妨碍管理、维护或高质量完成的问题。不得编造事实中未出现的项目或任务名称；"
        "不要输出 JSON；不要建议直连数据库或绕过鉴权。"
    )
    user_msg = "事实列表：\n- " + "\n- ".join(facts) + "\n请据此写出中文诊断。"
    prose = _chat_completions(
        config,
        [{"role": "system", "content": system}, {"role": "user", "content": user_msg}],
    )
    # 点名实体必须有据：若模型编造不在事实中的书名号名称，回退为事实拼接
    named = set(re.findall(r"「([^」]+)」", prose))
    allowed = set(re.findall(r"「([^」]+)」", "\n".join(facts)))
    if named - allowed:
        prose = "\n".join(f"• {f}" for f in facts)
    return AssistDiagnoseResponse(diagnosis=prose, facts=facts)
