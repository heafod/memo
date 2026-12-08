import { queryOptions, useQuery, useSuspenseQuery } from '@tanstack/react-query';
import { api, ApiError } from '@/lib/api/client';
import type { components } from '@/lib/api/schema';
import { canSee, isFullProject } from '@/lib/domain/tasks';
import { authKeys, type CurrentUser, useMe } from './auth';
import { queryClient } from './client';
import { ENTITY_KEYS, type EntityKey, tenantKey } from './session';

// 快照与实体 key（docs/query-conventions.md「实体 key」）：登录后只拉一次 GET /api/snapshot，
// 用 setQueryData 拆分写入各实体 key；视图只订阅实体 key，不直接订阅快照。

type Schemas = components['schemas'];
// R24：快照与 GET /api/projects 的 projects 为 (ProjectPublic | ProjectHiddenPublic)[]。
// 完整行（Project）与裁剪行（ProjectHiddenPublic）按 isFullProject 区分；读完整行字段前必须先收窄（PR-15a）。
export type Snapshot = Schemas['Snapshot'];
export type Member = Schemas['MemberPublic'];
export type Team = Schemas['TeamPublic'];
export type Project = Schemas['ProjectPublic'];
export type HiddenProject = Schemas['ProjectHiddenPublic'];
export type ProjectRow = Project | HiddenProject;
export type Task = Schemas['TaskPublic'];
export type Subtask = Schemas['SubtaskPublic'];
export type Comment = Schemas['CommentPublic'];
export type Activity = Schemas['ActivityPublic'];
export type FileItem = Schemas['FilePublic'];
export type Preferences = Snapshot['preferences'];
export type Notif = Schemas['NotifPublic'];
export type Event = Schemas['EventPublic'];
export type SavedView = Schemas['SavedViewPublic'];

/** 当前租户 id（实体 key 的作用域）；me 尚未写入时为 'none'，此时外壳只渲染加载态。 */
export function currentTenantId(): string {
  return queryClient.getQueryData<CurrentUser | null>(authKeys.me)?.tenant_id ?? 'none';
}

/** 当前租户的实体 key，供 mutation 的乐观读写使用。 */
export const entityKey = <K extends EntityKey>(key: K) => tenantKey(key, currentTenantId());

export const snapshotKey = (tenantId: string) => ['snapshot', tenantId] as const;

async function fetchSnapshot(): Promise<Snapshot> {
  const { data, error, response } = await api.GET('/api/snapshot');
  if (data === undefined) throw new ApiError(response.status, error);
  return data;
}

/** 拉快照并拆分写回当前租户的全部实体 key（首次加载与「重拉快照」共用，保证一致）。 */
async function loadSnapshot(tenantId: string): Promise<Snapshot> {
  const snap = await fetchSnapshot();
  // notifs：快照含全员；列表端点与 PATCH 仅当前用户。写入实体 key 时按 me 过滤，与 GET /api/notifs 对齐（R2）。
  const me = queryClient.getQueryData<CurrentUser | null>(authKeys.me);
  const meId = me?.owner_member_id;
  for (const key of ENTITY_KEYS) {
    if (key === 'notifs' && meId) {
      queryClient.setQueryData(
        tenantKey(key, tenantId),
        snap.notifs.filter(n => n.member_id === meId),
      );
    } else {
      queryClient.setQueryData(tenantKey(key, tenantId), snap[key]);
    }
  }
  return snap;
}

const snapshotQueryOptions = (tenantId: string) =>
  queryOptions({
    queryKey: snapshotKey(tenantId),
    queryFn: () => loadSnapshot(tenantId),
    staleTime: Infinity,
    retry: false,
  });

/** 应用外壳用：按当前租户 tid 拉快照（成功后各实体 key 已就绪）。 */
export const useSnapshotLoader = () => {
  const tenantId = useMe().data?.tenant_id;
  return useQuery({ ...snapshotQueryOptions(tenantId ?? 'none'), enabled: Boolean(tenantId) });
};

// 实体 key 被 invalidate 时的重拉来源（有独立列表端点的只拉该端点，其余重拉快照）。9c 起由 mutations.ts 的 meta.invalidates 触发。
async function list<T>(p: Promise<{ data?: T; error?: unknown; response: Response }>): Promise<T> {
  const { data, error, response } = await p;
  if (data === undefined) throw new ApiError(response.status, error);
  return data;
}
const LIST_ENDPOINTS: { [K in EntityKey]?: () => Promise<Snapshot[K]> } = {
  members: () => list(api.GET('/api/members')),
  teams: () => list(api.GET('/api/teams')),
  projects: () => list(api.GET('/api/projects')),
  tasks: () => list(api.GET('/api/tasks')),
  comments: () => list(api.GET('/api/comments')),
  notifs: () => list(api.GET('/api/notifs')),
};
async function refetchEntity<K extends EntityKey>(key: K, tenantId: string): Promise<Snapshot[K]> {
  const fetchList = LIST_ENDPOINTS[key];
  return fetchList ? fetchList() : (await loadSnapshot(tenantId))[key];
}

const entityQuery = <K extends EntityKey>(key: K, tenantId: string) =>
  queryOptions({ queryKey: tenantKey(key, tenantId), queryFn: () => refetchEntity(key, tenantId), staleTime: Infinity });

/** 实体订阅：外壳在快照就绪后才渲染页面，故此处数据必然已在当前租户的缓存中。 */
function useEntity<K extends EntityKey>(key: K): Snapshot[K] {
  const tenantId = useMe().data?.tenant_id ?? 'none';
  return useSuspenseQuery(entityQuery(key, tenantId)).data;
}

export const useMembers = () => useEntity('members');
export const useTeams = () => useEntity('teams');
export const useProjects = () => useEntity('projects');
export const useTasks = () => useEntity('tasks');
export const useSubtasks = () => useEntity('subtasks');
export const useComments = () => useEntity('comments');
export const useActivity = () => useEntity('activity');
export const useFiles = () => useEntity('files');
/** 「我」= 管理员关联的 Owner 成员（R5；UserPublic.owner_member_id）。 */
export const useMeId = (): string | null => useMe().data?.owner_member_id ?? null;

/**
 * 当前用户可见的收件箱通知（R2；FRIDAY 2110）：
 * 仅本人；关联项目须可见且未归档（project_id，或仅有 task_id 时取任务所属项目）；
 * 无关联项目的系统通知仍可展示。铃铛未读与分类计数同此口径。
 */
export function useNotifs(): Notif[] {
  const meId = useMeId();
  const all = useEntity('notifs');
  const projects = useEntity('projects');
  const tasks = useEntity('tasks');
  const mine = meId ? all.filter(n => n.member_id === meId) : all;
  return mine.filter(n => {
    const pid = n.project_id ?? tasks.find(x => x.id === n.task_id)?.project_id ?? null;
    if (!pid) return true;
    const p = projects.find(x => x.id === pid);
    if (!p) return false;
    return isFullProject(p) && canSee(p, meId) && !p.archived;
  });
}
export const usePreferences = () => useEntity('preferences');
/**
 * 工作区日历事件（R17；FRIDAY 2208 / 对齐 1727·1833·2110）：
 * 无关联项目的事件仍可展示；有 project_id 时须所属项目可见且未归档。
 * 芯片、日弹层、日计数共用本钩子，不在视图层再补过滤。
 */
export function useEvents(): Event[] {
  const meId = useMeId();
  const all = useEntity('events');
  const projects = useEntity('projects');
  return all.filter(e => {
    if (!e.project_id) return true;
    const p = projects.find(x => x.id === e.project_id);
    if (!p) return false;
    return isFullProject(p) && canSee(p, meId) && !p.archived;
  });
}
export const useSavedViews = () => useEntity('savedViews');
