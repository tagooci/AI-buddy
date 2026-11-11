import { useEffect, useRef, useState, useSyncExternalStore } from 'react';
import { ArrowLeft, ChevronDown, ChevronRight, History, LoaderCircle } from 'lucide-react';
import { adaptationApi } from '../api';
import { AdaptationStore } from '../adaptation-store';

export function Sidebar() {
  const [store] = useState(() => new AdaptationStore(adaptationApi));
  const view = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const [history, setHistory] = useState(false);
  const [expanded, setExpanded] = useState<string | null>(null);
  const [mobileOpen, setMobileOpen] = useState(false);
  const sidebarRef = useRef<HTMLElement>(null);
  const listRef = useRef<HTMLUListElement>(null);
  const { data, loading, saving, error } = view;
  const tasks = data ? (history ? data.history : data.items) : [];

  useEffect(() => {
    void store.refresh();
    const refresh = () => {
      if (document.visibilityState === 'visible') void store.refresh();
    };
    const interval = window.setInterval(refresh, 60_000);
    window.addEventListener('focus', refresh);
    window.addEventListener('online', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => {
      store.stop();
      window.clearInterval(interval);
      window.removeEventListener('focus', refresh);
      window.removeEventListener('online', refresh);
      document.removeEventListener('visibilitychange', refresh);
    };
  }, [store]);

  useEffect(() => {
    const sidebar = sidebarRef.current;
    const list = listRef.current;
    if (!sidebar || !list || !data || history || saving || error) return;
    let frame = 0;
    const measure = () => {
      cancelAnimationFrame(frame);
      frame = requestAnimationFrame(() => {
        if (window.matchMedia('(max-width: 620px)').matches) return;
        let overflow = sidebar.scrollHeight - sidebar.clientHeight;
        if (overflow <= 1) return;
        const ids: string[] = [];
        for (const row of list.querySelectorAll<HTMLElement>('li[data-completed="true"]')) {
          if (overflow <= 1) break;
          ids.push(row.dataset.taskId!);
          overflow -= row.getBoundingClientRect().height;
        }
        if (ids.length) void store.archive(ids);
      });
    };
    const observer = new ResizeObserver(measure);
    observer.observe(sidebar);
    observer.observe(list);
    window.addEventListener('resize', measure);
    measure();
    return () => {
      cancelAnimationFrame(frame);
      observer.disconnect();
      window.removeEventListener('resize', measure);
    };
  }, [data, history, saving, error, expanded, store]);

  return (
    <aside ref={sidebarRef} className={`sidebar${mobileOpen ? ' adaptation-open' : ''}`} aria-label="Адаптация">
      <nav className="section-tabs" aria-label="Разделы">
        <button className="section-tab selected adaptation-desktop-tab" aria-current="page">Адаптация <span>—</span></button>
        <button className="section-tab selected adaptation-toggle" aria-current="page"
          aria-expanded={mobileOpen} aria-controls="adaptation-content"
          onClick={() => setMobileOpen(open => !open)}>Адаптация <span>—</span></button>
        <button className="section-tab" disabled title="Задачи пока не подключены">Задачи <span>—</span></button>
      </nav>

      <div id="adaptation-content">
        <h1>Адаптация</h1>
        <section className="progress-card" aria-labelledby="progress-title">
          <div className="progress-details">
            <p id="progress-title">Прогресс адаптации</p>
            <strong>{data ? `${data.progress.completed} из ${data.progress.total}` : '— из —'}</strong>
            <div className="progress-track" role="progressbar" aria-label="Прогресс адаптации"
              aria-valuemin={0} aria-valuemax={100} aria-valuenow={data?.progress.percent}
              aria-valuetext={data ? `${data.progress.completed} из ${data.progress.total} пунктов` : 'Загрузка'}>
              <div className="progress-fill" style={{ width: `${data?.progress.percent ?? 0}%` }} />
            </div>
            {data && <small className="adaptation-period">Сейчас: {data.current_stage_label}</small>}
          </div>
          <img className="progress-art" src="/progress.png" alt="" />
        </section>

        <section className="checklist" aria-labelledby="checklist-title" aria-busy={loading || saving}>
          <div className="section-heading">
            <h2 id="checklist-title">{history ? 'История' : 'Чек-лист'}</h2>
            <button className="text-button checklist-history" onClick={() => setHistory(value => !value)}
              disabled={!data}>
              {history ? <ArrowLeft size={15} aria-hidden="true" /> : <History size={15} aria-hidden="true" />}
              {history ? 'К чек-листу' : `История${data ? ` · ${data.history.length}` : ''}`}
            </button>
          </div>

          {error && <div className="error-banner checklist-error" role="alert">
            <p>{error}</p>
            <button className="text-button" onClick={() => void store.refresh()} disabled={loading || saving}>
              Повторить
            </button>
          </div>}
          {loading && <div className="loading" role="status"><LoaderCircle className="spin" size={18} aria-hidden="true" />Загружаем чек-лист…</div>}

          {data && <ul ref={listRef} className="checklist-items">
            {tasks.map(task => (
              <li key={task.id} data-task-id={task.id} data-completed={task.completed}>
                <div className={`checklist-item${task.completed ? ' checklist-item-completed' : ''}`}>
                  <input className="checkbox" type="checkbox" checked={task.completed} disabled={saving}
                    aria-label={`${task.completed ? 'Снять отметку' : 'Отметить выполненным'}: ${task.title}`}
                    onChange={event => void store.update(task.id, event.target.checked)} />
                  <button className="checklist-content" disabled={!task.description}
                    aria-expanded={task.description ? expanded === task.id : undefined}
                    aria-controls={task.description ? `task-description-${task.id}` : undefined}
                    onClick={() => setExpanded(value => value === task.id ? null : task.id)}>
                    <span className="checklist-copy"><span>{task.title}</span><small>{task.stage_label}</small></span>
                    {task.description && (expanded === task.id
                      ? <ChevronDown size={17} aria-hidden="true" /> : <ChevronRight size={17} aria-hidden="true" />)}
                  </button>
                </div>
                {task.description && <p id={`task-description-${task.id}`} className="checklist-description"
                  hidden={expanded !== task.id}>{task.description}</p>}
              </li>
            ))}
            {tasks.length === 0 && <li className="checklist-empty">
              {history ? 'Здесь будут выполненные пункты — через 7 дней или когда в чек-листе не хватает места.'
                : data.progress.completed === data.progress.total ? 'Все пункты выполнены. Адаптация завершена!'
                  : 'Все доступные пункты выполнены.'}
            </li>}
          </ul>}
          <span className="sr-only" role="status">{saving ? 'Сохраняем отметку…'
            : data ? `Выполнено ${data.progress.completed} из ${data.progress.total} пунктов.` : ''}</span>
        </section>
      </div>
    </aside>
  );
}
