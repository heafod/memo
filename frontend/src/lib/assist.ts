/** 产品内辅助 API 客户端（R31）。确认写入仍走既有 mutations，不在此落库。 */
import { ApiError } from '@/lib/api/client';

export type AssistModelConfig = {
  configured: boolean;
  endpoint_url?: string | null;
  model_id?: string | null;
  api_key_masked?: string | null;
};

export type NormalizeSuggestion = {
  name?: string | null;
  title?: string | null;
  desc?: string | null;
  status?: string | null;
  priority?: string | null;
  due?: string | null;
  summary: string;
};

export type DiagnoseResult = {
  diagnosis: string;
  facts: string[];
};

async function request<T>(path: string, init?: RequestInit): Promise<T> {
  const res = await fetch(path, {
    credentials: 'same-origin',
    headers: { 'Content-Type': 'application/json', ...(init?.headers || {}) },
    ...init,
  });
  const body = await res.json().catch(() => ({}));
  if (!res.ok) throw new ApiError(res.status, body);
  return body as T;
}

export function getAssistModel() {
  return request<AssistModelConfig>('/api/settings/assist-model');
}

export function putAssistModel(body: {
  endpoint_url: string;
  model_id: string;
  api_key?: string;
}) {
  return request<AssistModelConfig>('/api/settings/assist-model', {
    method: 'PUT',
    body: JSON.stringify(body),
  });
}

export function postNormalize(body: {
  entity_type: 'project' | 'task';
  name?: string;
  title?: string;
  desc?: string;
  status?: string;
  priority?: string;
  due?: string | null;
}) {
  return request<{ suggestion: NormalizeSuggestion }>('/api/assist/normalize', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}

export function postDiagnose(body: {
  scope: 'project' | 'task' | 'workbench';
  project_id?: string;
  task_id?: string;
}) {
  return request<DiagnoseResult>('/api/assist/diagnose', {
    method: 'POST',
    body: JSON.stringify(body),
  });
}
