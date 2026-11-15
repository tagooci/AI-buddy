import { ApiFailure, localError } from './api.ts';
import type { ChatApi } from './api.ts';
import type { ChatView, HistoryPage, Message, PendingRequest, DraftValues } from './types.ts';

const OUTBOX_KEY = 'ai-buddy.pending.v1';
type OutboxStorage = Pick<Storage, 'getItem' | 'setItem' | 'removeItem'>;

function readPending(storage?: OutboxStorage): PendingRequest | undefined {
  try {
    const value = JSON.parse(storage?.getItem(OUTBOX_KEY) ?? 'null');
    if (!value || typeof value.client_request_id !== 'string'
      || !/^[\da-f]{8}(-[\da-f]{4}){3}-[\da-f]{12}$/i.test(value.client_request_id)) return;
    if (value.kind === 'send' && typeof value.text === 'string' && value.text.trim()) return value;
    if (value.kind === 'leave' && typeof value.message_id === 'string'
      && ['confirm', 'cancel'].includes(value.decision)) return value;
    if (value.kind === 'retry' && typeof value.message_id === 'string') return value;
  } catch { /* Storage may be unavailable in private browsing. */ }
}

function mergeMessages(current: Message[], incoming: Message[]): Message[] {
  const messages = new Map(current.map(message => [message.id, message]));
  for (const message of incoming) messages.set(message.id, message);
  // Retain microseconds: PostgreSQL can save a question and its answer in the same millisecond.
  const timestamp = (value: string) => value.replace(/(?:\.(\d+))?Z$/, (_, fraction = '') => `.${fraction.padEnd(6, '0')}Z`);
  return [...messages.values()].sort((a, b) => timestamp(a.created_at).localeCompare(timestamp(b.created_at)) || a.id.localeCompare(b.id));
}

export class ChatStore {
  private view: ChatView = { messages: [], phase: 'loading', hasMore: false, canResume: false };
  private listeners = new Set<() => void>();
  private pending?: PendingRequest;
  private cursor?: string;
  private initialized = false;
  private locked = false;
  private submitting = false;
  private active = false;
  private readonly awaitingAnswers = new Set<string>();
  private timer?: ReturnType<typeof setTimeout>;
  private readonly api: ChatApi;
  private readonly storage?: OutboxStorage;

  constructor(api: ChatApi, storage?: OutboxStorage) {
    this.api = api;
    this.storage = storage;
    this.pending = readPending(storage);
  }

  getSnapshot = () => this.view;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  private update(patch: Partial<ChatView>) {
    this.view = { ...this.view, ...patch, canResume: Boolean(this.pending) };
    for (const listener of this.listeners) listener();
  }

  private savePending(pending?: PendingRequest) {
    this.pending = pending;
    try {
      if (pending) this.storage?.setItem(OUTBOX_KEY, JSON.stringify(pending));
      else this.storage?.removeItem(OUTBOX_KEY);
    } catch { /* In-memory idempotency still works if storage is blocked. */ }
  }

  start = () => {
    this.active = true;
    void this.refresh();
  };

  stop = () => {
    this.active = false;
    clearTimeout(this.timer);
  };

  private processing() {
    return this.awaitingAnswers.size > 0;
  }

  private schedulePoll() {
    clearTimeout(this.timer);
    if (this.active && this.processing()) {
      this.timer = setTimeout(() => { void this.refresh(true); }, 2_000);
    }
  }

  private applyPage(page: HistoryPage) {
    if (!this.initialized) {
      this.cursor = page.next_before ?? undefined;
      this.initialized = true;
      this.update({ hasMore: page.has_more });
    }
    this.applyMessages(page.messages);
  }

  private applyMessages(incoming: Message[]) {
    const messages = mergeMessages(this.view.messages, incoming);
    const answered = new Set(messages.flatMap(message =>
      message.role === 'assistant' && message.reply_to_id ? [message.reply_to_id] : []));
    for (const message of incoming) {
      if (message.role !== 'user') continue;
      if (message.status === 'processing' || message.status === 'stopping' ||
          (message.status === 'completed' && !answered.has(message.id))) {
        this.awaitingAnswers.add(message.id);
      } else {
        this.awaitingAnswers.delete(message.id);
      }
    }
    for (const id of answered) this.awaitingAnswers.delete(id);
    this.update({ messages });
  }

  private async loadLatest() {
    this.applyPage(await this.api.history());
    const results = await Promise.allSettled([...this.awaitingAnswers].map(id => this.api.status(id)));
    for (const result of results) {
      if (result.status === 'fulfilled') this.applyResult(result.value);
    }
    const failed = results.find(result => result.status === 'rejected');
    if (failed?.status === 'rejected') throw failed.reason;
    const cards = this.view.messages.filter(m => m.role === 'assistant' && m.confirmation
      && ['draft', 'sending', 'cancelled', 'collecting'].includes(m.confirmation.state));
    const states = await Promise.all(cards.map(async m => ({ ...m, confirmation: await this.api.leaveState(m.id) })));
    this.update({ messages: mergeMessages(this.view.messages, states) });
    if (this.view.messages.some(m => m.drafts !== undefined)) {
      const page = await this.api.drafts();
      this.update({ messages: this.view.messages.map(m => m.drafts !== undefined ? { ...m, ...page } : m) });
    }
  }

  private failure(error: unknown) {
    return error instanceof ApiFailure ? error.detail
      : localError('NETWORK_UNAVAILABLE', 'Не удалось связаться с сервером. Повторите запрос.');
  }

  refresh = async (quiet = false): Promise<boolean> => {
    if (this.locked) return false;
    this.locked = true;
    if (!quiet) this.update({ phase: 'loading', error: undefined });
    try {
      await this.loadLatest();
      // Replay the exact saved request after reload or a lost response. The server deduplicates it.
      if (this.pending && !this.submitting) return await this.resume();
      this.update({ phase: this.processing() ? 'processing' : 'ready', error: undefined });
      return true;
    } catch (error) {
      this.update({ phase: 'ready', error: this.failure(error) });
      return false;
    } finally {
      this.locked = false;
      this.schedulePoll();
    }
  };

  loadMore = async (): Promise<void> => {
    if (this.locked || !this.cursor || this.processing()) return;
    this.locked = true;
    this.update({ phase: 'loading', error: undefined });
    try {
      const page = await this.api.history(this.cursor);
      this.cursor = page.next_before ?? undefined;
      this.update({ messages: mergeMessages(this.view.messages, page.messages), hasMore: page.has_more });
    } catch (error) { this.update({ error: this.failure(error) }); }
    finally {
      this.locked = false;
      this.update({ phase: this.processing() ? 'processing' : 'ready' });
      this.schedulePoll();
    }
  };

  send = async (text: string): Promise<boolean> => {
    if (this.pending || !text.trim()) return false;
    if ([...text].length > 10_000 || text.includes('\0')) {
      this.update({ error: localError('INVALID_REQUEST', 'Сообщение должно содержать не более 10 000 символов и не содержать нулевых символов.') });
      return false;
    }
    this.savePending({ kind: 'send', text, client_request_id: crypto.randomUUID() });
    return this.resume();
  };

  editDraft = async (id: string, values: DraftValues): Promise<boolean> => {
    if (this.view.renamingDraft || this.pending) return false;
    this.update({ renamingDraft: id, error: undefined });
    try {
      await this.api.editDraft(id, values);
      await this.loadLatest();
      return true;
    } catch (error) { this.update({ error: this.failure(error) }); return false; }
    finally { this.update({ renamingDraft: undefined }); }
  };

  deleteDraft = async (id: string): Promise<void> => {
    if (this.view.deletingDraft || this.pending) return;
    this.update({ deletingDraft: id, error: undefined });
    try {
      await this.api.deleteDraft(id);
      await this.loadLatest();
    } catch (error) { this.update({ error: this.failure(error) }); }
    finally { this.update({ deletingDraft: undefined }); }
  };

  decideLeave = async (messageId: string, decision: 'confirm' | 'cancel'): Promise<boolean> => {
    if (this.pending || this.submitting) return false;
    this.savePending({ kind: 'leave', message_id: messageId, decision, client_request_id: crypto.randomUUID() });
    return this.resume();
  };

  retry = async (messageId: string): Promise<boolean> => {
    if (this.pending) return false;
    this.savePending({ kind: 'retry', message_id: messageId, client_request_id: crypto.randomUUID() });
    return this.resume();
  };

  resume = async (): Promise<boolean> => {
    if (this.submitting || !this.pending) return false;
    this.submitting = true;
    try { return await this.executePending(); }
    finally {
      this.submitting = false;
      this.schedulePoll();
    }
  };

  private applyResult(pair: Awaited<ReturnType<ChatApi['submit']>>) {
    this.applyMessages([
      pair.user_message,
      ...(pair.assistant_message ? [{ ...pair.assistant_message, reply_to_id: pair.user_message.id }] : []),
    ]);
  }

  control = async (id: string, action: 'stop' | 'resume'): Promise<void> => {
    try {
      this.applyResult(await this.api.control(id, action));
      this.update({ phase: this.processing() ? 'processing' : 'ready', error: undefined });
    } catch (error) { this.update({ error: this.failure(error) }); }
    finally { this.schedulePoll(); }
  };

  private async executePending(): Promise<boolean> {
    const pending = this.pending!;
    this.update({ phase: 'processing', error: undefined, pendingText: pending.kind === 'send' ? pending.text : undefined });
    try {
      const pair = await this.api.submit(pending);
      this.savePending();
      this.applyResult(pair);
      this.update({ phase: this.processing() ? 'processing' : 'ready', pendingText: undefined,
        sentText: pending.kind === 'send' ? pending.text : this.view.sentText, error: undefined });
      return true;
    } catch (error) {
      const detail = this.failure(error);
      const inProgress = detail.error.code === 'REQUEST_IN_PROGRESS';
      // A saved failed question uses /retry with a new key. An uncertain network result keeps its key.
      if (!inProgress && (detail.user_message_id || (error instanceof ApiFailure
        && error.status >= 400 && error.status < 500 && detail.error.code !== 'INVALID_RESPONSE'
        && !detail.error.retryable))) this.savePending();
      this.update({ pendingText: undefined });
      try { await this.loadLatest(); } catch { /* Keep the original mutation error. */ }
      this.update({ phase: this.processing() ? 'processing' : 'ready', error: detail });
      return false;
    }
  }
}
