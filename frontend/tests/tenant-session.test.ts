import assert from 'node:assert/strict';
import test from 'node:test';

import { QueryClient, QueryObserver } from '@tanstack/react-query';

import { applySession, startSession, tenantKey } from '../src/lib/query/session.ts';

const meKey = ['auth', 'me'] as const;
const tenantsKey = ['auth', 'tenants'] as const;
const user = { id: 'u1', tenant_id: 't1', owner_member_id: 'm1' };

function observedClient() {
  const client = new QueryClient({ defaultOptions: { queries: { staleTime: Infinity, retry: false } } });
  client.setQueryData(meKey, null);
  const observer = new QueryObserver(client, { queryKey: meKey, queryFn: async () => null });
  const unsubscribe = observer.subscribe(() => {});
  return { client, observer, unsubscribe };
}

test('实体 key 按租户作用域，不同租户不会共用缓存', () => {
  assert.deepEqual(tenantKey('projects', 't1'), ['projects', 't1']);
  assert.deepEqual(tenantKey('projects', 't2'), ['projects', 't2']);
  assert.notDeepEqual(tenantKey('projects', 't1'), tenantKey('projects', 't2'));
});

test('会话边界的 me 写入能到达已挂载的观察者（clear() 不能）', () => {
  const { client, observer, unsubscribe } = observedClient();

  applySession(client, meKey, user);
  assert.deepEqual(observer.getCurrentResult().data, user);

  // 对照根因：clear() 移除了缓存里的 me query，但已挂载的观察者仍绑在旧 query 上，
  // 收不到随后 setQueryData 写入的新身份（登录页守卫因此停在 /login）。
  const cleared = observedClient();
  cleared.client.clear();
  cleared.client.setQueryData(meKey, user);
  assert.equal(cleared.observer.getCurrentResult().data, null);

  unsubscribe();
  cleared.unsubscribe();
});

test('切换租户丢弃上一租户实体缓存，保留租户列表观察者', () => {
  const { client, observer, unsubscribe } = observedClient();
  client.setQueryData(tenantKey('projects', 't1'), [{ id: 'p1' }]);
  client.setQueryData(tenantKey('snapshot', 't1'), { projects: [] });
  client.setQueryData(tenantsKey, [{ id: 't1' }, { id: 't2' }]);

  applySession(client, meKey, { ...user, tenant_id: 't2' }, true);

  assert.equal(client.getQueryData(tenantKey('projects', 't1')), undefined);
  assert.equal(client.getQueryData(tenantKey('snapshot', 't1')), undefined);
  assert.deepEqual(client.getQueryData(tenantsKey), [{ id: 't1' }, { id: 't2' }]);
  assert.deepEqual(observer.getCurrentResult().data, { ...user, tenant_id: 't2' });

  unsubscribe();
});

test('登录到另一账号会丢弃上一账号的租户列表', () => {
  const { client, unsubscribe } = observedClient();
  client.setQueryData(tenantsKey, [{ id: 'old' }]);
  client.setQueryData(tenantKey('projects', 'old'), [{ id: 'p' }]);

  applySession(client, meKey, user);

  assert.equal(client.getQueryData(tenantsKey), undefined);
  assert.equal(client.getQueryData(tenantKey('projects', 'old')), undefined);

  unsubscribe();
});

test('startSession 取消在途请求后再切换身份', async () => {
  const client = new QueryClient();
  let aborted = false;
  const pending = client.fetchQuery({
    queryKey: tenantKey('projects', 't1'),
    queryFn: ({ signal }) =>
      new Promise((_resolve, reject) => {
        signal.addEventListener('abort', () => {
          aborted = true;
          reject(new DOMException('aborted', 'AbortError'));
        });
      }),
  });
  pending.catch(() => {});

  await startSession(client, meKey, { ...user, tenant_id: 't2' }, true);

  assert.equal(aborted, true);
  assert.equal(client.getQueryData(tenantKey('projects', 't1')), undefined);
  assert.deepEqual(client.getQueryData(meKey), { ...user, tenant_id: 't2' });
});
