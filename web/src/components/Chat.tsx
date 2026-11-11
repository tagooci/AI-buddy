import { ArrowUp, ArrowUpRight, ChevronDown, LoaderCircle, RefreshCw, Sparkles } from 'lucide-react';
import { useState } from 'react';
import ReactMarkdown from 'react-markdown';
import type { ChatView, Message, Source } from '../types';

interface ChatProps {
  view: ChatView;
  /** Optional UI integration points. Absent callbacks leave controls as placeholders. */
  onSend?: (text: string) => void;
  onRetry?: (messageId: string) => void;
  onRefresh?: () => void;
  onLoadMore?: () => void;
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

function ChatMessage({ message, onRetry }: { message: Message; onRetry?: ChatProps['onRetry'] }) {
  return <article className={`message message-${message.role}`} aria-label={message.role === 'user' ? 'Ваш вопрос' : 'Ответ AI Buddy'}>
    <div className="message-body">
      {message.role === 'user' ? <p>{message.content}</p> : <ReactMarkdown
        components={{ a: ({ href, children }) => <a href={safeUrl(href ?? '')} target="_blank" rel="noopener noreferrer">{children}</a> }}
      >{message.content}</ReactMarkdown>}
    </div>
    {message.role === 'assistant' && message.status !== 'answered' && <span className="answer-status">
      {message.status === 'needs_clarification' ? 'Нужно уточнение' : 'Недостаточно информации в базе знаний'}
    </span>}
    {message.sources.length > 0 && <div className="sources" aria-label="Источники">
      {message.sources.map((source, index) => <SourceLink key={`${source.url}-${index}`} source={source} />)}
    </div>}
    {message.role === 'user' && message.status === 'failed' && <div className="message-failed">
      <span>Не удалось получить ответ</span>
      <button className="text-button" disabled={!onRetry} onClick={() => onRetry?.(message.id)}><RefreshCw size={14} />Повторить</button>
    </div>}
  </article>;
}

function dateLabel(timestamp: string) {
  const date = new Date(timestamp);
  if (Number.isNaN(date.getTime())) return '';
  return date.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long' });
}

export function Chat({ view, onSend, onRetry, onRefresh, onLoadMore }: ChatProps) {
  const [draft, setDraft] = useState('');
  const busy = view.phase !== 'ready';
  const canSend = Boolean(onSend) && Boolean(draft.trim()) && !busy;

  function submit(event: React.FormEvent) {
    event.preventDefault();
    if (canSend) { onSend?.(draft.trim()); setDraft(''); }
  }

  return <main className="chat" aria-label="Чат с AI Buddy">
    <header className="chat-header">
      <a className="brand" href="/" aria-label="Avito AI Buddy — главная">
        <img className="brand-avito" src="/avito.svg" alt="Avito" width="125" height="32" />
        <img className="brand-wordmark" src="/ai-buddy.svg" alt="AI Buddy" width="150" height="45" />
      </a>
      <button className="profile" disabled aria-label="Профиль пользователя">
        <span className="avatar">АС</span><ChevronDown size={16} />
      </button>
    </header>

    <div className="conversation">
      {view.hasMore && <button className="load-more text-button" disabled={!onLoadMore || busy} onClick={onLoadMore}>Загрузить предыдущие сообщения</button>}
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
          <ChatMessage message={message} onRetry={onRetry} />
        </div>)}
      </div>
      {view.phase === 'processing' && <div className="processing" role="status"><span className="typing-dots"><i /><i /><i /></span>Ищу ответ в Playbook…</div>}
    </div>

    {view.error && <div className="error-banner" role="alert">
      <div><p>{view.error.error.message}</p>{view.error.request_id && <small>Код обращения: {view.error.request_id}</small>}</div>
      <button className="text-button" disabled={!onRefresh} onClick={onRefresh}>Обновить историю</button>
    </div>}

    <form className="composer" onSubmit={submit}>
      <label className="sr-only" htmlFor="message">Сообщение AI Buddy</label>
      <textarea id="message" rows={1} placeholder="Написать AI Buddy" value={draft}
        onChange={event => setDraft(event.target.value)} disabled={busy}
        onKeyDown={event => {
          if (event.key === 'Enter' && !event.shiftKey && !event.nativeEvent.isComposing) { event.preventDefault(); submit(event); }
        }} />
      <button className="send" type="submit" disabled={!canSend} aria-label="Отправить сообщение"><ArrowUp size={23} /></button>
    </form>
  </main>;
}
