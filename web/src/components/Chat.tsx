import { ArrowUp, ArrowUpRight, ChevronDown, LoaderCircle, RefreshCw, Sparkles, Square, Play } from 'lucide-react';
import { useLayoutEffect, useRef, useState } from 'react';
import ReactMarkdown from 'react-markdown';
import type { ChatView, Message, Source } from '../types';

interface ChatProps {
  view: ChatView;
  onSend: (text: string) => Promise<boolean>;
  onLeaveDecision: (id: string, decision: 'confirm' | 'cancel') => Promise<boolean>;
  onDeleteDraft: (id: string) => Promise<void>;
  onRenameDraft: (id: string, summary: string) => Promise<boolean>;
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

function SourceLink({ source }: { source: Source }) {
  const url = safeUrl(source.url);
  if (!url) return null;
  return <a className="source-link" href={url} target="_blank" rel="noopener noreferrer">
    {source.title}<ArrowUpRight size={16} aria-hidden="true" />
    {source.section && <span className="source-section">{source.section}</span>}
  </a>;
}

function ChatMessage({ message, onRetry, onLeaveDecision, onDeleteDraft, onRenameDraft, deletingDraft, disabled }: {
  message: Message; onRetry?: ChatProps['onRetry']; onLeaveDecision: ChatProps['onLeaveDecision']; onDeleteDraft: ChatProps['onDeleteDraft']; onRenameDraft: ChatProps['onRenameDraft']; deletingDraft?: string; disabled: boolean;
}) {
  const [editingTitle, setEditingTitle] = useState(false);
  const [title, setTitle] = useState('');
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
    {message.role === 'assistant' && message.status !== 'answered' && !message.confirmation && <span className="answer-status">
      {message.status === 'needs_clarification' ? 'Нужно уточнение' : 'Недостаточно информации в базе знаний'}
    </span>}
    {message.role === 'assistant' && message.confirmation?.state === 'draft' && <div className="draft-title-editor">
      {editingTitle ? <>
        <label>Название заявки<input aria-label="Название заявки" maxLength={255} value={title}
          disabled={disabled} onChange={e => setTitle(e.target.value)} /></label>
        <div className="leave-confirmation">
          <button className="leave-confirm" disabled={disabled || !title.trim()} onClick={async () => {
            if (await onRenameDraft(message.id, title.trim())) setEditingTitle(false);
          }}>Сохранить название</button>
          <button className="leave-cancel" disabled={disabled} onClick={() => setEditingTitle(false)}>Не менять</button>
        </div>
      </> : <button className="text-button" disabled={disabled} onClick={() => {
        setTitle(message.confirmation?.summary ?? ''); setEditingTitle(true);
      }}>Изменить название</button>}
    </div>}
    {message.role === 'assistant' && message.confirmation && <div className="leave-confirmation" aria-label="Подтверждение заявки">
      {message.confirmation.state === 'draft' ? <>
        <button className="leave-confirm" disabled={disabled || editingTitle} onClick={() => { void onLeaveDecision(message.id, 'confirm'); }}>Подтвердить</button>
        <button className="leave-cancel" disabled={disabled} onClick={() => { void onLeaveDecision(message.id, 'cancel'); }}>Отменить</button>
      </> : <span className="leave-state" role="status">
        {message.confirmation.state === 'deleted' ? 'Черновик удалён' : message.confirmation.state === 'succeeded' ? 'Заявка отправлена' : message.confirmation.state === 'cancelled'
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
    {message.sources.length > 0 && <div className="sources" aria-label="Источники">
      {message.sources.map((source, index) => <SourceLink key={`${source.url}-${index}`} source={source} />)}
    </div>}
    {message.role === 'user' && message.status === 'failed' && <div className="message-failed">
      <span>Не удалось получить ответ</span>
      <button className="text-button" disabled={!onRetry} onClick={() => onRetry?.(message.id)}><RefreshCw size={14} />Повторить</button>
    </div>}
  </article>;
}

function draftDate(value: string) {
  // Keep the same timezone shown in the original draft preview.
  const parts = value.match(/^(\d{4})-(\d{2})-(\d{2})T(\d{2}):(\d{2}).*?(Z|[+-]\d{2}:?\d{2})$/);
  if (!parts) return value;
  const [, year, month, day, hour, minute, zone] = parts;
  return `${day}.${month}.${year} ${hour}:${minute} (UTC${zone === 'Z' ? '+0000' : zone.replace(':', '')})`;
}

function dateLabel(timestamp: string) {
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}

export function Chat({ view, onSend, onRetry, onRefresh, onLoadMore, onResume, onControl, onLeaveDecision, onDeleteDraft, onRenameDraft }: ChatProps) {
  const [draft, setDraft] = useState('');
  const conversation = useRef<HTMLDivElement>(null);
  const prependScroll = useRef<{ height: number; top: number } | undefined>(undefined);
  const followBottom = useRef(true);
  const busy = view.phase !== 'ready';
  const canSend = Boolean(draft.trim()) && !view.pendingText && !view.canResume;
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

  return <main className="chat" aria-label="Чат с AI Buddy">
    <header className="chat-header">
      <a className="brand" href="/" aria-label="Avito AI Buddy — главная">
        <img className="brand-avito" src="/avito.svg" alt="Avito" width="125" height="32" />
        <img className="brand-wordmark" src="/ai-buddy.svg" alt="AI Buddy" width="150" height="45" />
      </a>
      <div className="chat-tools">
      <button className="text-button" disabled={busy} onClick={() => { void onRefresh(); }} aria-label="Обновить сообщения" title="Обновить сообщения"><RefreshCw size={18} /></button>
      <button className="profile" disabled aria-label="Профиль пользователя">
        <span className="avatar">АС</span><ChevronDown size={16} />
      </button>
      </div>
    </header>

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
            onLeaveDecision={onLeaveDecision} onDeleteDraft={onDeleteDraft} onRenameDraft={onRenameDraft} deletingDraft={view.deletingDraft}
            disabled={busy || view.canResume || Boolean(view.deletingDraft) || Boolean(view.renamingDraft)} />
        </div>)}
      </div>
      {view.pendingText && <article className="message message-user" aria-label="Отправляемый вопрос"><div className="message-body"><p>{view.pendingText}</p></div></article>}
      {view.phase === 'processing' && <div className="processing" role="status"><span className="typing-dots"><i /><i /><i /></span>Готовлю ответ…</div>}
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
      <textarea id="message" rows={1} placeholder="Написать AI Buddy" value={draft}
        onChange={event => setDraft(event.target.value)}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); submit(event); }
        }} />
      <button className="send" type="submit" disabled={!canSend && (Boolean(draft.trim()) || !currentRun || currentRun.status === 'stopping')} aria-label={actionLabel} title={actionLabel}>
        {canSend || !currentRun ? <ArrowUp size={23} /> : currentRun.status === 'paused' ? <Play size={22} /> : <Square size={20} />}
      </button>
    </form>
  </main>;
}
