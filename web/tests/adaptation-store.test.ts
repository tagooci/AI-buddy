import assert from 'node:assert/strict';
import test from 'node:test';
import { AdaptationStore } from '../src/adaptation-store.ts';
import type { AdaptationApi } from '../src/api.ts';
import type { AdaptationChecklist } from '../src/types.ts';

const plan = (): AdaptationChecklist => ({ started_on: '2026-11-01', audience: 'intern', current_stage: 2,
  current_stage_label: '1-й месяц', progress: { completed: 1, total: 2, percent: 50 }, history: [],
  items: [0, 3].map((stage, i) => ({ id: String(i), title: 'Пункт', description: '', stage, stage_label: 'Этап', completed: i === 0, completed_at: i === 0 ? '2026-11-01T00:00:00Z' : null })) });

test('unchecking an early task preserves later stages and order', async () => {
  let data = plan();
  const api = { get: async () => structuredClone(data), update: async (id: string, completed: boolean, expected?: boolean) => {
    assert.equal(expected, true);
    data = { ...data, items: data.items.map(t => t.id === id ? { ...t, completed, completed_at: null } : t),
      progress: { completed: 0, total: 2, percent: 0 } };
    return structuredClone(data);
  } } as AdaptationApi;
  const store = new AdaptationStore(api);
  await store.refresh(); await store.update('0', false);
  assert.equal(store.getSnapshot().data?.current_stage, 2);
  assert.deepEqual(store.getSnapshot().data?.items.map(t => t.id), ['0', '1']);
});

test('lost save response reconciles committed state and reports error on the task', async () => {
  const data = plan();
  const api = { get: async () => structuredClone(data), update: async () => {
    data.items[1].completed = true;
    throw Error('connection lost');
  } } as AdaptationApi;
  const store = new AdaptationStore(api);
  await store.refresh(); await store.update('1', true);
  assert.equal(store.getSnapshot().data?.items[1].completed, true);
  assert.ok(store.getSnapshot().errors['1']);
  assert.deepEqual(store.getSnapshot().pending, []);
});
