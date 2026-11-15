import assert from 'node:assert/strict';
import test from 'node:test';
import { ChatStore } from '../src/chat-store.ts';
import type { ChatApi } from '../src/api.ts';
import type { Message } from '../src/types.ts';

function fixture() {
  const messages: Message[] = [];
  const api: ChatApi = {
    history: async () => ({ messages: [...messages], next_before: null, has_more: false }),
    submit: async request => {
      assert.equal(request.kind, 'send');
      if (request.kind !== 'send') throw Error('Unexpected retry');
      const question: Message = { id: request.client_request_id, role: 'user',
        content: request.text, status: 'processing', sources: [], created_at: new Date().toISOString() };
      messages.push(question);
      return { user_message: question };
    },
    status: async id => ({ user_message: messages.find(m => m.id === id)! }),
    control: async (id, action) => {
      const index = messages.findIndex(m => m.id === id);
      const question = { ...messages[index], role: 'user' as const,
        status: action === 'stop' ? 'paused' as const : 'processing' as const };
      messages[index] = question;
      return { user_message: question };
    },
  };
  return { api, messages, store: new ChatStore(api) };
}

test('new question leaves previous run processing; control targets only one question', async () => {
  const { store } = fixture();
  await store.refresh();
  assert.equal(await store.send('first'), true);
  assert.equal(await store.send('second'), true);
  const [first, second] = store.getSnapshot().messages;
  assert.equal(first.status, 'processing');
  assert.equal(second.status, 'processing');
  await store.control(second.id, 'stop');
  assert.equal(store.getSnapshot().messages.find(m => m.id === first.id)?.status, 'processing');
  assert.equal(store.getSnapshot().messages.find(m => m.id === second.id)?.status, 'paused');
  await store.control(second.id, 'resume');
  assert.equal(store.getSnapshot().messages.length, 2);
  assert.equal(store.getSnapshot().messages.find(m => m.id === second.id)?.status, 'processing');
});

test('history polling does not block submitting a new question', async () => {
  const { api, store } = fixture();
  let release!: () => void;
  api.history = () => new Promise(resolve => {
    release = () => resolve({ messages: [], next_before: null, has_more: false });
  });
  const refresh = store.refresh();
  assert.equal(await store.send('during refresh'), true);
  release();
  await refresh;
  assert.equal(store.getSnapshot().messages[0].content, 'during refresh');
});

test('pending request survives an uncertain response and reuses its idempotency key', async () => {
  const { api } = fixture();
  let saved: string | null = null;
  const storage = { getItem: () => saved, setItem: (_: string, value: string) => { saved = value; },
    removeItem: () => { saved = null; } };
  const submit = api.submit;
  let firstId: string | undefined;
  api.submit = async pending => { firstId = pending.client_request_id; throw Error('Lost response'); };
  const store = new ChatStore(api, storage);
  assert.equal(await store.send('question'), false);
  assert.ok(saved);
  api.submit = async pending => { assert.equal(pending.client_request_id, firstId); return submit(pending); };
  const reloaded = new ChatStore(api, storage);
  assert.equal(await reloaded.refresh(), true);
  assert.equal(saved, null);
  assert.equal(reloaded.getSnapshot().messages.length, 1);
});

test('fetches a completed answer missing from the latest history page', async () => {
  const { api, store } = fixture();
  await store.send('question');
  const question = { ...store.getSnapshot().messages[0], role: 'user' as const, status: 'completed' as const };
  const answer: Message = { id: 'answer', role: 'assistant', status: 'answered',
    content: 'result', created_at: '2026-11-15T09:00:00Z', sources: [] };
  api.history = async () => ({ messages: [question], next_before: null, has_more: false });
  let returned = false;
  api.status = async () => ({ user_message: question, ...(returned ? { assistant_message: answer } : {}) });

  await store.refresh();
  assert.equal(store.getSnapshot().phase, 'processing');
  assert.equal(store.getSnapshot().messages.some(m => m.role === 'assistant'), false);

  returned = true;
  await store.refresh();
  assert.equal(store.getSnapshot().phase, 'ready');
  assert.equal(store.getSnapshot().messages.find(m => m.id === answer.id)?.reply_to_id, question.id);
});
