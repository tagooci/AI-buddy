import { ArrowUp, ArrowUpRight, ChevronDown, LoaderCircle, RefreshCw, RotateCcw, Sparkles, Square, Play } from 'lucide-react';
import { useEffect, useLayoutEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import type { ChatView, Message, Source, DraftValues, DraftEditorData } from '../types';
import { chatApi, resetAgentContext } from '../api';
import { SnakeGame } from './SnakeGame';
import { DraftSelect, DraftDateTime } from './DraftFields';

interface ChatProps {
  view: ChatView;
  onSend: (text: string) => Promise<boolean>;
  onLeaveDecision: (id: string, decision: 'confirm' | 'cancel') => Promise<boolean>;
  onDeleteDraft: (id: string) => Promise<void>;
  onEditDraft: (id: string, values: DraftValues) => Promise<boolean>;
  onRetry: (messageId: string) => Promise<boolean>;
  onRefresh: () => Promise<boolean>;
  onLoadMore: () => Promise<void>;
  onResume: () => Promise<boolean>;
  onControl: (id: string, action: 'stop' | 'resume') => Promise<void>;
}

function safeUrl(url: string) {
  try {
    const parsed = new URL(url);
    return ['http:', 'https:'].includes(parsed.protocol) ? parsed.href : undefined;
  } catch { return undefined; }
}

function MessageSources({ sources }: { sources: Source[] }) {
  const links = sources.flatMap((source, index) => {
    const url = safeUrl(source.url);
    if (!url) return [];
    return <a key={`${source.url}-${index}`} className="source-link" href={url} target="_blank" rel="noopener noreferrer">
      {source.title}<ArrowUpRight size={16} aria-hidden="true" />
      {source.section && <span className="source-section">{source.section}</span>}
    </a>;
  });

  if (!links.length) return null;
  if (links.length <= 2) {
    return <div className="sources" aria-label="Источники">{links}</div>;
  }
  return <details className="sources-disclosure">
    <summary>Источники ({links.length})</summary>
    <div className="sources" aria-label="Источники">{links}</div>
  </details>;
}

function DraftEditor({ id, disabled, onSave, onClose }: {
  id: string; disabled: boolean; onSave: ChatProps['onEditDraft']; onClose: () => void;
}) {
  const [data, setData] = useState<DraftEditorData>();
  const [values, setValues] = useState<DraftValues>();
  const [error, setError] = useState('');
  useEffect(() => {
    let active = true;
    void chatApi.editableDraft(id).then(d => { if (active) { setData(d); setValues(d.values); } })
      .catch(() => { if (active) setError('Не удалось загрузить черновик. Закройте редактор и попробуйте ещё раз.'); });
    return () => { active = false; };
  }, [id]);
  function dateValue(key: 'starts_at' | 'ends_at', local: string) {
    if (!values) return;
    const zone = data?.values[key].match(/(Z|[+-]\d{2}:?\d{2})$/)?.[1] ?? '';
    setValues({ ...values, [key]: local ? `${local}:00${zone}` : '' });
  }
  if (!data && !error) return <div className="draft-editor-loading">
    <span role="status" aria-live="polite"><LoaderCircle className="spin" size={16} aria-hidden="true" />Загружаем заявку…</span>
    <button type="button" className="text-button" disabled={disabled} onClick={onClose}>Отмена</button>
  </div>;
  return <div className="draft-edit-form">
    {error && <p role="alert">{error}</p>}
    {data && values && <>
      <label>Название заявки<input aria-label="Название заявки" maxLength={255} value={values.summary} disabled={disabled}
        onChange={e => setValues({ ...values, summary: e.target.value })} /></label>
      <div className="draft-field"><span className="draft-field-label">Вид отсутствия</span>
        <DraftSelect label="Вид отсутствия" value={values.kind_id} options={data.options} disabled={disabled}
          onChange={kind_id => setValues({ ...values, kind_id })} />
      </div>
      <div className="draft-date-fields">
        <div className="draft-field"><span className="draft-field-label">Начало</span>
          <DraftDateTime label="Начало отсутствия" value={values.starts_at.slice(0, 16)} disabled={disabled}
            onChange={local => dateValue('starts_at', local)} /></div>
        <div className="draft-field"><span className="draft-field-label">Окончание</span>
          <DraftDateTime label="Окончание отсутствия" value={values.ends_at.slice(0, 16)} disabled={disabled}
            onChange={local => dateValue('ends_at', local)} /></div>
      </div>
      <p className="draft-time-hint">{/[+]03:?00$/.test(values.starts_at) ? 'Время — московское.' : 'Часовой пояс сохранён как в исходной заявке.'}</p>
      <div className="leave-confirmation">
        <button className="leave-confirm" disabled={disabled || !values.summary.trim() || !values.starts_at || !values.ends_at}
          onClick={async () => { if (await onSave(id, values)) onClose(); }}>Сохранить изменения</button>
        <button className="leave-cancel" disabled={disabled} onClick={onClose}>Не менять</button>
      </div>
    </>}
    {!data && <button className="text-button" disabled={disabled} onClick={onClose}>Закрыть</button>}
  </div>;
}

function ThinkingTimer({ startedAt, onPlay, playing = false }: { startedAt?: string; onPlay?: () => void; playing?: boolean }) {
  const [mountedAt] = useState(Date.now);
  const [now, setNow] = useState(Date.now);
  const start = startedAt ? Date.parse(startedAt) : mountedAt;

  useEffect(() => {
    const timer = window.setInterval(() => setNow(Date.now()), 250);
    return () => window.clearInterval(timer);
  }, []);

  const seconds = Math.max(0, Math.floor((now - start) / 1000));
  return <div className="processing thinking-time">
    <span className="typing-dots" aria-hidden="true"><i /><i /><i /></span>
    <span role="status">Думаю</span><span>{seconds} с</span>
    {onPlay && <button type="button" className="snake-launch" onClick={onPlay}><Play size={14} fill="currentColor" /> {playing ? 'Скрыть' : 'Поиграть'}</button>}
  </div>;
}

function ChatMessage({ message, onRetry, onLeaveDecision, onDeleteDraft, onEditDraft, deletingDraft, disabled }: {
  message: Message; onRetry?: ChatProps['onRetry']; onLeaveDecision: ChatProps['onLeaveDecision']; onDeleteDraft: ChatProps['onDeleteDraft']; onEditDraft: ChatProps['onEditDraft']; deletingDraft?: string; disabled: boolean;
}) {
  const [editingTitle, setEditingTitle] = useState(false);
  const unavailable = message.task_results?.some(task => task.state === 'unavailable');
  const timedOut = message.task_results?.some(task => task.error_code === 'AGENT_TIMEOUT');
  let content = message.content;
  if (message.confirmation?.summary) {
    const summary = message.confirmation.summary;
    content = /(^|\n)(?:- )?Название:/.test(content)
      ? content.replace(/(^|\n)((?:- )?Название:)[^\n]*/, (_, start, label) => `${start}${label} ${summary}`)
      : content.replace(/Название:.*?(?=\sВид:)/, () => `Название: ${summary}`);
  }
  return <article className={`message message-${message.role}`} aria-label={message.role === 'user' ? 'Ваш вопрос' : 'Ответ AI Buddy'}>
    <div className="message-body">
      {message.role === 'user' ? <p>{message.content}</p> : <ReactMarkdown
        components={{ a: ({ href, children }) => <a href={safeUrl(href ?? '')} target="_blank" rel="noopener noreferrer">{children}</a> }}
      >{content}</ReactMarkdown>}
    </div>
    {message.role === 'assistant' && message.processing_seconds !== undefined &&
      <span className="answer-time">Время ответа · {message.processing_seconds < 1 ? 'менее 1' : message.processing_seconds} с</span>}
    {message.role === 'assistant' && (message.status !== 'answered' || timedOut) && !message.confirmation && <span className="answer-status">
      {message.status === 'needs_clarification' ? 'Нужно уточнение'
        : timedOut ? (message.status === 'answered' ? 'Истекло время ожидания части ответа' : 'Истекло время ожидания ответа')
        : unavailable ? 'Не удалось получить ответ'
        : 'Недостаточно информации в базе знаний'}
    </span>}
    {message.role === 'assistant' && message.confirmation?.state === 'draft' && <div className="draft-title-editor">
      {editingTitle ? <DraftEditor id={message.id} disabled={disabled} onSave={onEditDraft} onClose={() => setEditingTitle(false)} />
        : null}
    </div>}
    {message.role === 'assistant' && message.confirmation && <div className="leave-confirmation" aria-label="Подтверждение заявки">
      {message.confirmation.state === 'draft' ? <>
        <button className="leave-confirm" disabled={disabled || editingTitle} onClick={() => { void onLeaveDecision(message.id, 'confirm'); }}>Подтвердить</button>
        <button className="leave-cancel" disabled={disabled} onClick={() => { void onLeaveDecision(message.id, 'cancel'); }}>Отменить</button>
        {!editingTitle && <button className="leave-edit" disabled={disabled} onClick={() => setEditingTitle(true)}>Изменить заявку</button>}
      </> : <span className="leave-state" role="status">
        {message.confirmation.state === 'collecting' ? 'Черновик сохранён — заполнение не завершено' : message.confirmation.state === 'deleted' ? 'Черновик удалён' : message.confirmation.state === 'succeeded' ? 'Заявка отправлена' : message.confirmation.state === 'cancelled'
          ? 'Заявка отменена' : 'Отправка начата. Проверьте статус в Jira.'}
      </span>}
    </div>}
    {message.role === 'assistant' && message.drafts !== undefined && <section className="leave-drafts" aria-label="Черновики заявок">
      <p className="draft-count">Сохранённых черновиков: {message.draft_count ?? message.drafts.length}</p>
      {message.drafts.length === 0 ? <p>Черновиков для удаления нет.</p> : <ul>
        {message.drafts.map(d => <li key={d.id} className="leave-draft-row">
          <div><strong>{d.summary}</strong><p>{draftDate(d.starts_at)} — {draftDate(d.ends_at)}</p>
            {d.state === 'cancelled' && <small>Отменён</small>}</div>
          <button className="leave-cancel" disabled={disabled} onClick={() => { void onDeleteDraft(d.id); }}>
            {deletingDraft === d.id ? 'Удаляем…' : 'Удалить'}</button>
        </li>)}
      </ul>}
      {(message.draft_count ?? 0) > message.drafts.length && <small>Показаны первые {message.drafts.length}. После удаления появятся следующие.</small>}
    </section>}
    <MessageSources sources={message.sources} />
    {message.role === 'user' && message.status === 'failed' && <div className="message-failed">
      <span>{failedMessageText[message.error_code ?? ''] ?? 'Не удалось получить ответ'}</span>
      <button className="text-button" disabled={!onRetry} onClick={() => onRetry?.(message.id)}><RefreshCw size={14} />Повторить</button>
    </div>}
  </article>;
}

const failedMessageText: Record<string, string> = {
  GITHUB_RATE_LIMIT: 'GitHub ограничил запросы. Попробуйте позже.',
  GITHUB_NOT_FOUND: 'GitHub не нашёл репозиторий или PR. Проверьте номер.',
};

function draftDate(value: string) {
  // Keep the same timezone shown in the original draft preview.
  const parts = value.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}).*?(Z|[+-]\d{2}:?\d{2})$/);
  if (!parts) return value || 'Дата не указана';
  const [, year, month, day, hour, minute] = parts;
  return `${day}.${month}.${year} ${hour}:${minute}`;
}

function dateLabel(timestamp: string) {
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}

export function Chat({ view, onSend, onRetry, onRefresh, onLoadMore, onResume, onControl, onLeaveDecision, onDeleteDraft, onEditDraft }: ChatProps) {
  const [draft, setDraft] = useState('');
  const [resetting, setResetting] = useState(false);
  const [resetNotice, setResetNotice] = useState('');
  const [snakeRequest, setSnakeRequest] = useState<string | null>(null);
  const [hiddenSnakeRequests, setHiddenSnakeRequests] = useState<Set<string>>(() => new Set());
  const composerInput = useRef<HTMLTextAreaElement>(null);
  const snakeStatus = view.messages.find(message => message.id === snakeRequest)?.status;
  const snakeAnswerVisible = view.messages.some(message =>
    message.role === 'assistant' && message.reply_to_id === snakeRequest);
  const snakeNoticeStatus = snakeAnswerVisible ? 'completed' :
    snakeStatus === 'completed' ? undefined : snakeStatus;

  const snakeClosing = Boolean(snakeRequest &&
    (hiddenSnakeRequests.has(snakeRequest) || snakeAnswerVisible));

  function closeSnake() {
    if (snakeRequest) setHiddenSnakeRequests(previous => new Set(previous).add(snakeRequest));
  }

  useEffect(() => {
    if (!snakeClosing || !snakeRequest) return;
    const requestId = snakeRequest;
    const timer = window.setTimeout(() => {
      const restoreFocus = document.activeElement?.closest('.snake-collapse');
      setHiddenSnakeRequests(previous => {
        const next = new Set(previous);
        next.delete(requestId);
        return next;
      });
      setSnakeRequest(current => current === requestId ? null : current);
      if (restoreFocus) composerInput.current?.focus({ preventScroll: true });
    }, 260);
    return () => window.clearTimeout(timer);
  }, [snakeClosing, snakeRequest]);
  const conversation = useRef<HTMLDivElement>(null);
  const prependScroll = useRef<{ height: number; top: number } | undefined>(undefined);
  const followBottom = useRef(true);
  const busy = view.phase !== 'ready';
  const canSend = !resetting && Boolean(draft.trim()) && !view.pendingText && !view.canResume;
  const currentRun = [...view.messages].reverse().find(m => m.role === 'user' && ['processing', 'stopping', 'paused'].includes(m.status));
  const actionLabel = canSend ? 'Отправить сообщение' : currentRun?.status === 'paused' ? 'Продолжить работу агента' : 'Остановить агента';

  useLayoutEffect(() => {
    const element = conversation.current;
    if (!element) return;
    if (prependScroll.current) {
      if (view.phase !== 'loading') {
        element.scrollTop = prependScroll.current.top + element.scrollHeight - prependScroll.current.height;
        prependScroll.current = undefined;
      }
    } else if (followBottom.current) element.scrollTop = element.scrollHeight;
  }, [view.messages, view.phase, view.pendingText]);

  function submit(event: React.FormEvent) {
    event.preventDefault();
    if (resetting) return;
    if (canSend) {
      if ([...draft].length > 10_000 || draft.includes('\0')) {
        void onSend(draft);
        return;
      }
      followBottom.current = true;
      const text = draft;
      setDraft('');
      void onSend(text);
    } else if (!draft.trim() && currentRun) {
      void onControl(currentRun.id, currentRun.status === 'paused' ? 'resume' : 'stop');
    }
  }

  async function resetContext() {
    setResetting(true);
    setResetNotice('');
    try {
      await resetAgentContext();
      setResetNotice('Контекст сброшен');
    } catch {
      setResetNotice('Не удалось подтвердить сброс контекста');
    } finally {
      setResetting(false);
    }
  }

  return <main className="chat" aria-label="Чат с AI Buddy">
    <header className="chat-header">
      <a className="brand" href="/" aria-label="Avito AI Buddy — главная">
        <img className="brand-avito" src="/avito.svg" alt="Avito" width="125" height="32" />
        <img className="brand-wordmark" src="/ai-buddy.svg" alt="AI Buddy" width="150" height="45" />
      </a>
      <div className="chat-tools">
      <button type="button" className="context-reset"
        disabled={busy || resetting || Boolean(currentRun) || view.canResume}
        onClick={() => { void resetContext(); }}>
        {resetting ? <LoaderCircle className="spin" size={16} aria-hidden="true" />
          : <RotateCcw size={16} aria-hidden="true" />}
        Сбросить контекст
      </button>
      <button className="profile" disabled aria-label="Профиль пользователя">
        <span className="avatar">АС</span><ChevronDown size={16} />
      </button>
      </div>
    </header>
    <div className="context-reset-status" role="status">{resetNotice}</div>

    <div className="conversation" ref={conversation} onScroll={() => {
      const element = conversation.current!;
      followBottom.current = element.scrollHeight - element.scrollTop - element.clientHeight < 80;
    }}>
      {view.hasMore && <button className="load-more text-button" disabled={busy} onClick={() => {
        const element = conversation.current!;
        prependScroll.current = { height: element.scrollHeight, top: element.scrollTop };
        void onLoadMore();
      }}>Загрузить предыдущие сообщения</button>}
      {view.phase === 'loading' && <div className="loading" role="status"><LoaderCircle className="spin" size={20} />Загружаем историю…</div>}
      {view.messages.length === 0 && view.phase !== 'loading' && <div className="empty-state">
        <span className="buddy-mark"><Sparkles size={27} strokeWidth={1.6} /></span>
        <h2>Привет! Я AI Buddy</h2>
        <p>Помогу разобраться в процессах команды.<br />Найду ответ в Playbook и покажу источники.</p>
      </div>}
      <div className="message-list" role="log" aria-label="Сообщения">
        {view.messages.map((message, index) => <div key={message.id}>
          {(index === 0 || dateLabel(view.messages[index - 1].created_at) !== dateLabel(message.created_at)) &&
            <div className="date-divider">{dateLabel(message.created_at)}</div>}
          <ChatMessage message={message} onRetry={view.canResume ? undefined : onRetry}
            onLeaveDecision={onLeaveDecision} onDeleteDraft={onDeleteDraft} onEditDraft={onEditDraft} deletingDraft={view.deletingDraft}
            disabled={busy || resetting || view.canResume || Boolean(view.deletingDraft) || Boolean(view.renamingDraft)} />
          {message.role === 'user' && (message.status === 'processing' || message.status === 'stopping') &&
            <ThinkingTimer key={message.processing_started_at ?? message.id}
              startedAt={message.processing_started_at ?? message.created_at}
              playing={snakeRequest === message.id}
              onPlay={message.status === 'processing' ? () => snakeRequest === message.id ? closeSnake() : setSnakeRequest(message.id) : undefined} />}
          {snakeRequest === message.id && <div className={`snake-collapse${snakeClosing ? ' is-closing' : ''}`}>
            <SnakeGame requestStatus={snakeClosing ? 'completed' : snakeNoticeStatus} onClose={closeSnake} />
          </div>}
        </div>)}
      </div>
      {view.pendingText && <article className="message message-user" aria-label="Отправляемый вопрос"><div className="message-body"><p>{view.pendingText}</p></div></article>}
      {view.phase === 'processing' && !view.messages.some(m => m.role === 'user' &&
        (m.status === 'processing' || m.status === 'stopping')) && <ThinkingTimer />}
    </div>

    {view.error && <div className="error-banner" role="alert">
      <div><p>{view.error.error.message}</p>{view.error.request_id && <small>Код обращения: {view.error.request_id}</small>}</div>
      <div className="error-actions">
        {view.canResume && <button className="text-button" disabled={Boolean(view.pendingText)} onClick={() => {
          void onResume();
        }}>Повторить отправку</button>}
        <button className="text-button" disabled={view.phase === 'loading'} onClick={() => { void onRefresh(); }}>Обновить историю</button>
      </div>
    </div>}

    <form className="composer" onSubmit={submit}>
      <label className="sr-only" htmlFor="message">Сообщение AI Buddy</label>
      <textarea ref={composerInput} id="message" rows={1} placeholder="Написать AI Buddy" value={draft}
        onChange={event => setDraft(event.target.value)}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); submit(event); }
        }} />
      <button className="send" type="submit" disabled={resetting || (!canSend && (Boolean(draft.trim()) || !currentRun || currentRun.status === 'stopping'))} aria-label={actionLabel} title={actionLabel}>
        {canSend || !currentRun ? <ArrowUp size={23} /> : currentRun.status === 'paused' ? <Play size={22} /> : <Square size={20} />}
      </button>
    </form>
  </main>;
}
