import { queryOptions, useMutation, useQuery } from '@tanstack/react-query';
import { useNavigate } from 'react-router';
import { api, ApiError } from '@/lib/api/client';
import type { components } from '@/lib/api/schema';
import { queryClient } from './client';
import { CREATION_SESSION_KEY, endCreationSession } from './creation-session';
import { applySession, startSession } from './session';

export type CurrentUser = components['schemas']['UserPublic'];
export type LoginInput = components['schemas']['LoginIn'];
export type TenantChoice = components['schemas']['TenantChoice'];
export type TenantSelection = components['schemas']['TenantSelection'];
export type LoginResult = CurrentUser | TenantSelection;

export function isTenantSelection(result: LoginResult): result is TenantSelection {
  return 'requires_tenant_selection' in result && result.requires_tenant_selection;
}

/** 会话 query key（docs/query-conventions.md「认证」）。 */
export const authKeys = { me: ['auth', 'me'] as const, tenants: ['auth', 'tenants'] as const };

export const tenantsQueryOptions = queryOptions({
  queryKey: authKeys.tenants,
  queryFn: async (): Promise<TenantChoice[]> => {
    const { data, error, response } = await api.GET('/api/auth/tenants');
    if (data === undefined) throw new ApiError(response.status, error);
    return data;
  },
  staleTime: Infinity,
  retry: false,
});

/** 可切换租户列表（切换菜单用；未登录时由 401 统一处理）。 */
export const useTenants = () => useQuery(tenantsQueryOptions);

/**
 * 会话状态唯一来源：GET /api/auth/users/me（R12）。401 → null（未登录），其余错误抛出。
 * staleTime 无限：会话变化经登录 / 登出 / 全局 401 / 跨标签页会话边界显式写入，不按时间过期重拉。
 */
export const meQueryOptions = queryOptions({
  queryKey: authKeys.me,
  queryFn: async (): Promise<CurrentUser | null> => {
    const { data, error, response } = await api.GET('/api/auth/users/me');
    const { status } = response;
    if (status === 401) return null;
    if (data === undefined) throw new ApiError(status, error);
    return data;
  },
  staleTime: Infinity,
  retry: false,
});

export const useMe = () => useQuery(meQueryOptions);

window.addEventListener('storage', event => {
  if (event.key !== CREATION_SESSION_KEY) return;
  // 其他标签页切换会话后，先隐藏旧账号，再只读确认共享 cookie 对应的身份。
  void queryClient.cancelQueries();
  queryClient.removeQueries({ predicate: query => query.queryKey[0] !== authKeys.me[0] });
  queryClient.setQueryData(authKeys.me, null);
  if (event.newValue?.startsWith('changed:')) {
    void queryClient.fetchQuery({ ...meQueryOptions, staleTime: 0 }).catch(() => {});
  }
});

/** 全局 401：清空查询缓存、会话置空并回登录页；已在登录页时不做任何事（防跳转循环）。 */
export function handleUnauthorized(navigateToLogin: () => void): void {
  endCreationSession('paused');
  if (window.location.pathname === '/login') return;
  queryClient.clear();
  queryClient.setQueryData(authKeys.me, null);
  navigateToLogin();
}

/** 登录：单租户直接写入会话；多租户返回租户列表（待选），由登录页选择。 */
export function useLogin() {
  return useMutation({
    mutationFn: async (body: LoginInput): Promise<LoginResult> => {
      const { data, error, response } = await api.POST('/api/auth/login', { body });
      if (data === undefined) throw new ApiError(response.status, error);
      return data;
    },
    onSuccess: async result => {
      endCreationSession();
      if (isTenantSelection(result)) {
        applySession(queryClient, authKeys.me, null);
        return;
      }
      await startSession(queryClient, authKeys.me, result);
    },
  });
}

/** 切换租户：重签 Cookie 后按新 tid 清空实体缓存，快照与已挂载观察者随后按新 key 重建。 */
export function useSwitchTenant() {
  return useMutation({
    mutationFn: async (tenantId: string): Promise<CurrentUser> => {
      const { data, error, response } = await api.POST('/api/auth/switch-tenant', {
        body: { tenant_id: tenantId },
      });
      if (data === undefined) throw new ApiError(response.status, error);
      return data;
    },
    onSuccess: async user => {
      endCreationSession();
      // 租户列表属于同一账号，保留其观察者与缓存。
      await startSession(queryClient, authKeys.me, user, true);
    },
  });
}

export function useLogout() {
  const navigate = useNavigate();
  return useMutation({
    onMutate: async () => {
      endCreationSession('paused');
      // 登出会清 Cookie：先取消在途查询，避免它们在无租户 Cookie 下返回 403。
      await queryClient.cancelQueries();
    },
    mutationFn: async (): Promise<void> => {
      const { response } = await api.POST('/api/auth/logout');
      if (!response.ok) throw new ApiError(response.status, undefined);
    },
    onSuccess: async () => {
      endCreationSession();
      applySession(queryClient, authKeys.me, null);
      await navigate('/login', { replace: true });
    },
  });
}
