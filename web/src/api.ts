import type { ChatError, HistoryPage, Message, MessagePair, PendingRequest } from './types.ts';

function object(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null;
}

function message(value: unknown): value is Message {
  if (!object(value)) return false;
  const statuses = value.role === 'user' ? ['processing', 'completed', 'failed']
    : value.role === 'assistant' ? ['answered', 'needs_clarification', 'insufficient_context'] : [];
  return typeof value.id === 'string' && typeof value.content === 'string'
    && typeof value.created_at === 'string' && Number.isFinite(Date.parse(value.created_at))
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
    && value.user_message.status === 'completed'
    && message(value.assistant_message) && value.assistant_message.role === 'assistant';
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

async function request<T>(url: string, validate: (value: unknown) => value is T, body?: object): Promise<T> {
  let response: Response;
  let value: unknown;
  try {
    response = await fetch(url, {
      method: body ? 'POST' : 'GET',
      headers: body ? { 'Content-Type': 'application/json' } : undefined,
      body: body ? JSON.stringify(body) : undefined,
      credentials: 'same-origin',
      cache: 'no-store',
      signal: AbortSignal.timeout(body ? 150_000 : 15_000),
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
  history: (before?: string) => request(`/api/messages?${new URLSearchParams({ limit: '20', ...(before ? { before } : {}) })}`, history),
  submit: (pending: PendingRequest) => pending.kind === 'send'
    ? request('/api/messages', pair, { text: pending.text, client_request_id: pending.client_request_id })
    : request(`/api/messages/${encodeURIComponent(pending.message_id)}/retry`, pair, { client_request_id: pending.client_request_id }),
};

export type ChatApi = typeof chatApi;
