import type { AdaptationChecklist, AdaptationTask, ChatError, HistoryPage, Message, MessagePair, PendingRequest, LeaveState, DraftPage, DraftValues, DraftEditorData } from './types.ts';

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function confirmation(value: unknown): value is { state: LeaveState; summary?: string } {
  return object(value) && (value.summary === undefined || typeof value.summary === 'string') && ['draft', 'sending', 'succeeded', 'cancelled', 'deleted', 'collecting'].includes(String(value.state));
}

function draftPage(value: unknown): value is DraftPage {
  return object(value) && Number.isInteger(value.draft_count) && Number(value.draft_count) >= 0
    && Array.isArray(value.drafts) && value.drafts.length <= Number(value.draft_count)
    && value.drafts.every(d => object(d) && ['id', 'summary', 'starts_at', 'ends_at'].every(k => typeof d[k] === 'string')
      && ['draft', 'cancelled', 'collecting'].includes(String(d.state)));
}

function editorData(value: unknown): value is DraftEditorData {
  return object(value) && object(value.values)
    && ['summary', 'kind_id', 'starts_at', 'ends_at'].every(k => typeof (value.values as Record<string, unknown>)[k] === 'string')
    && Array.isArray(value.options) && value.options.every(o => object(o) && typeof o.id === 'string' && typeof o.label === 'string');
}

function message(value: unknown): value is Message {
  if (!object(value)) return false;
  const statuses = value.role === 'user' ? ['processing', 'stopping', 'paused', 'completed', 'failed']
    : value.role === 'assistant' ? ['answered', 'needs_clarification', 'insufficient_context'] : [];
  return (value.drafts === undefined || draftPage(value))
    && (value.confirmation === undefined || confirmation(value.confirmation))
    && typeof value.id === 'string' && typeof value.content === 'string'
    && typeof value.created_at === 'string' && Number.isFinite(Date.parse(value.created_at))
    && (value.reply_to_id === undefined || typeof value.reply_to_id === 'string')
    && (value.processing_started_at === undefined || (typeof value.processing_started_at === 'string'
      && Number.isFinite(Date.parse(value.processing_started_at))))
    && (value.processing_seconds === undefined || (typeof value.processing_seconds === 'number'
      && Number.isSafeInteger(value.processing_seconds) && value.processing_seconds >= 0))
    && typeof value.status === 'string' && statuses.includes(value.status)
    && Array.isArray(value.sources) && value.sources.every(source => object(source)
      && ['title', 'section', 'url'].every(key => typeof source[key] === 'string'));
}

function history(value: unknown): value is HistoryPage {
  return object(value) && Array.isArray(value.messages) && value.messages.every(message)
    && typeof value.has_more === 'boolean'
    && (value.next_before === null || typeof value.next_before === 'string')
    && (!value.has_more || Boolean(value.next_before));
}

function pair(value: unknown): value is MessagePair {
  return object(value) && message(value.user_message) && value.user_message.role === 'user'
    && (value.assistant_message === undefined || (message(value.assistant_message) && value.assistant_message.role === 'assistant'));
}

function chatError(value: unknown): value is ChatError {
  return object(value) && object(value.error) && typeof value.error.code === 'string'
    && typeof value.error.message === 'string' && typeof value.error.retryable === 'boolean'
    && (value.request_id === null || typeof value.request_id === 'string')
    && (value.user_message_id === null || typeof value.user_message_id === 'string');
}

export class ApiFailure extends Error {
  readonly detail: ChatError;
  readonly status: number;

  constructor(detail: ChatError, status = 0) {
    super(detail.error.message);
    this.detail = detail;
    this.status = status;
  }
}

export function localError(code: string, text: string): ChatError {
  return { error: { code, message: text, retryable: true }, request_id: null, user_message_id: null };
}

async function request<T>(url: string, validate: (value: unknown) => value is T, body?: object, method?: 'PATCH' | 'POST'): Promise<T> {
  let response: Response;
  let value: unknown;
  try {
    response = await fetch(url, {
      method: method ?? (body ? 'POST' : 'GET'),
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: AbortSignal.timeout(body && !method ? 150_000 : 15_000),
    });
  } catch (error) {
    const timeout = error instanceof DOMException && error.name === 'TimeoutError';
    throw new ApiFailure(localError(timeout ? 'NETWORK_TIMEOUT' : 'NETWORK_UNAVAILABLE', timeout
      ? 'Сервер не ответил вовремя. Обновите историю или повторите отправку.'
      : 'Нет связи с сервером. Проверьте подключение и повторите запрос.'));
  }
  try { value = await response.json(); } catch {
    throw new ApiFailure(localError('INVALID_RESPONSE', 'Сервер вернул неожиданный ответ. Проверьте, что backend запущен.'), response.status);
  }
  if (!response.ok) {
    throw new ApiFailure(chatError(value) ? value
      : localError('INVALID_RESPONSE', 'Не удалось выполнить запрос. Попробуйте обновить историю.'), response.status);
  }
  if (!validate(value)) {
    throw new ApiFailure(localError('INVALID_RESPONSE', 'Не удалось прочитать ответ сервера. Обновите историю.'), response.status);
  }
  return value;
}

export const chatApi = {
  editableDraft: (id: string) => request(`/api/messages/${encodeURIComponent(id)}/leave-edit`, editorData),
  editDraft: (id: string, values: DraftValues) => request(`/api/messages/${encodeURIComponent(id)}/leave-edit`, confirmation, values),
  renameDraft: (id: string, summary: string) => request(`/api/messages/${encodeURIComponent(id)}/leave-title`, confirmation, { summary }),
  drafts: () => request('/api/leave-drafts', draftPage),
  deleteDraft: (id: string) => request(`/api/leave-drafts/${encodeURIComponent(id)}/delete`, confirmation, {}),
  leaveState: (id: string) => request(`/api/messages/${encodeURIComponent(id)}/leave-decision`, confirmation),
  control: (id: string, action: 'stop' | 'resume') => request(`/api/messages/${encodeURIComponent(id)}/${action}`, pair, {}),
  status: (id: string) => request(`/api/messages/${encodeURIComponent(id)}`, pair),
  history: (before?: string) => request(`/api/messages?${new URLSearchParams({ limit: '20', ...(before ? { before } : {}) })}`, history),
  submit: (pending: PendingRequest) => pending.kind === 'send'
    ? request('/api/messages', pair, { text: pending.text, client_request_id: pending.client_request_id })
    : pending.kind === 'leave'
      ? request(`/api/messages/${encodeURIComponent(pending.message_id)}/leave-decision`, pair,
        { decision: pending.decision, client_request_id: pending.client_request_id })
      : request(`/api/messages/${encodeURIComponent(pending.message_id)}/retry`, pair, { client_request_id: pending.client_request_id }),
};

export function resetAgentContext() {
  return request('/api/messages/reset-context',
    (value): value is { status: 'ok' } => object(value) && value.status === 'ok',
    undefined, 'POST');
}

export type ChatApi = typeof chatApi;

function adaptationTask(value: unknown): value is AdaptationTask {
  return object(value) && ['id', 'title', 'description', 'stage_label'].every(key => typeof value[key] === 'string')
    && Number.isInteger(value.stage) && Number(value.stage) >= 0 && Number(value.stage) <= 5
    && typeof value.completed === 'boolean'
    && (value.completed_at === null || (typeof value.completed_at === 'string'
      && Number.isFinite(Date.parse(value.completed_at))));
}

function adaptation(value: unknown): value is AdaptationChecklist {
  if (!object(value) || !object(value.progress)) return false;
  const { completed, total, percent } = value.progress;
  return typeof value.started_on === 'string' && Number.isFinite(Date.parse(value.started_on))
    && ['intern', 'mentor'].includes(String(value.audience))
    && Number.isInteger(value.current_stage) && Number(value.current_stage) >= 0 && Number(value.current_stage) <= 5
    && typeof value.current_stage_label === 'string'
    && Number.isInteger(total) && Number(total) > 0
    && Number.isInteger(completed) && Number(completed) >= 0 && Number(completed) <= Number(total)
    && Number.isInteger(percent) && Number(percent) >= 0 && Number(percent) <= 100
    && Array.isArray(value.items) && value.items.every(adaptationTask)
    && Array.isArray(value.history) && value.history.every(item => adaptationTask(item) && item.completed);
}

export const adaptationApi = {
  get: (track = "adaptation") => request(`/api/adaptation?track=${encodeURIComponent(track)}`, adaptation),
  update: (id: string, completed: boolean, expectedCompleted?: boolean, track = "adaptation") => request(
    `/api/adaptation/tasks/${encodeURIComponent(id)}?track=${encodeURIComponent(track)}`, adaptation, { completed, expected_completed: expectedCompleted }, 'PATCH',
  ),
  archive: (taskIds: string[]) => request('/api/adaptation/archive', adaptation, { task_ids: taskIds }, 'POST'),
};

export type AdaptationApi = typeof adaptationApi;
