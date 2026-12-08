import assert from 'node:assert/strict';
import test from 'node:test';

import { runSearch } from '../src/lib/domain/search.ts';
import type { FileItem, Project, Task } from '../src/lib/query/entities';

const projects = [
  { id: 'p1', name: 'Alpha plan', desc: 'alpha' },
  { id: 'p2', name: 'Alpha secret', desc: '' },
] as unknown as Project[];

const tasks = [
  { id: 't1', project_id: 'p1', title: 'Alpha task', key: 'A-1', desc: '' },
  { id: 't2', project_id: 'p2', title: 'Alpha hidden', key: 'A-2', desc: '' },
] as unknown as Task[];

const files = [
  { id: 'f1', project_id: 'p1', name: 'alpha.txt' },
  { id: 'f2', project_id: 'p2', name: 'alpha-secret.txt' },
] as unknown as FileItem[];

test('runSearch 只返回可见项目内的命中', () => {
  const result = runSearch({
    q: 'alpha',
    tasks,
    projects,
    members: [],
    files,
    comments: [],
    visibleProjectIds: new Set(['p1']),
  });
  assert.deepEqual(
    result.tasks.map(item => item.id),
    ['t1'],
  );
  assert.deepEqual(
    result.projects.map(item => item.id),
    ['p1'],
  );
  assert.deepEqual(
    result.files.map(item => item.id),
    ['f1'],
  );
});

test('快照只含当前租户对象时，搜索不会带出其他租户数据', () => {
  const scopedProjects = [{ id: 'p1', name: 'Alpha plan', desc: '' }] as unknown as Project[];
  const scopedTasks = [{ id: 't3', project_id: 'p2', title: 'Alpha other tenant', key: 'B-1', desc: '' }] as unknown as Task[];
  const result = runSearch({
    q: 'alpha',
    tasks: scopedTasks,
    projects: scopedProjects,
    members: [],
    files: [],
    comments: [],
    visibleProjectIds: new Set(['p1']),
  });
  assert.deepEqual(result.tasks, []);
  assert.deepEqual(
    result.projects.map(item => item.id),
    ['p1'],
  );
});
