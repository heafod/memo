import type { QueryClient, QueryKey } from '@tanstack/react-query';

/** 快照拆分出的实体 key 前缀（docs/query-conventions.md「实体 key」）。 */
export const ENTITY_KEYS = [
  'members',
  'teams',
  'projects',
  'tasks',
  'subtasks',
  'comments',
  'activity',
  'notifs',
  'files',
  'events',
  'savedViews',
  'preferences',
] as const;
export type EntityKey = (typeof ENTITY_KEYS)[number];

/**
 * 实体 key 按租户作用域：`[实体, tid]`。切换租户后 key 整体改变，上一个租户的缓存不会被
 * 新租户的页面、侧栏或前端搜索读到；`['projects']` 这类前缀失效仍然命中。
 */
export function tenantKey<K extends EntityKey>(key: K, tenantId: string): readonly [K, string] {
  return [key, tenantId];
}

/**
 * 会话边界要丢弃的 query：除 me 之外的全部，以及（默认）随账号变化的租户列表。
 * 切换租户时租户列表仍属于同一账号，需要保留其已挂载的观察者。
 */
function shouldDrop(queryKey: QueryKey, meKey: QueryKey, keepTenants: boolean): boolean {
  if (queryKey[0] === meKey[0] && queryKey[1] === meKey[1]) return false;
  return !(keepTenants && queryKey[0] === 'auth');
}

/**
 * 会话边界（登录 / 切换租户 / 登出）：写入 me 让已挂载的 useMe 观察者收到新身份，再丢弃其余
 * 会话的 query 缓存。不能用 queryClient.clear()：它移除缓存里的 me query 后，已挂载的观察者仍
 * 绑在旧 query 上，收不到随后写入的新身份，登录页的 GuestOnly 不跳转。
 */
export function applySession(client: QueryClient, meKey: QueryKey, user: unknown, keepTenants = false): void {
  client.setQueryData(meKey, user);
  client.removeQueries({ predicate: query => shouldDrop(query.queryKey, meKey, keepTenants) });
}

/** 切换会话：先取消上一会话在途的请求，避免迟到的响应写回缓存，再切身份并丢弃旧会话数据。 */
export async function startSession(client: QueryClient, meKey: QueryKey, user: unknown, keepTenants = false): Promise<void> {
  await client.cancelQueries({ predicate: query => shouldDrop(query.queryKey, meKey, keepTenants) });
  applySession(client, meKey, user, keepTenants);
}
