import { useEffect, useState, useSyncExternalStore } from 'react';
import { ChevronDown, ChevronRight, LoaderCircle } from 'lucide-react';
import { adaptationApi } from '../api';
import { AdaptationStore } from '../adaptation-store';

export function Sidebar({ onHelp }: { onHelp?: (text: string) => void }) {
  const [store] = useState(() => new AdaptationStore(adaptationApi));
  const { data, loading, pending, errors, error } = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const [open, setOpen] = useState<Record<number, boolean>>({});
  const [expanded, setExpanded] = useState<string | null>(null);
  const [mobileOpen, setMobileOpen] = useState(false);
  const [hidden, setHidden] = useState<Record<number, string[]>>(() => {
    try { const value = JSON.parse(localStorage.getItem('adaptation-hidden') || '{}');
      return value && typeof value === 'object' && !Array.isArray(value)
        && Object.values(value).every(ids => Array.isArray(ids) && ids.every(id => typeof id === 'string')) ? value : {};
    } catch { return {}; }
  });
  useEffect(() => { try { localStorage.setItem('adaptation-hidden', JSON.stringify(hidden)); } catch { /* Optional preference. */ } }, [hidden]);
  const [undo, setUndo] = useState<{ id: string; completed: boolean } | null>(null);
  useEffect(() => {
    void store.refresh();
    const refresh = () => { if (document.visibilityState === 'visible') void store.refresh(); };
    const timer = window.setInterval(refresh, 60_000);
    window.addEventListener('focus', refresh);
    window.addEventListener('online', refresh);
    document.addEventListener('visibilitychange', refresh);
    return () => { store.stop(); clearInterval(timer); window.removeEventListener('focus', refresh);
      window.removeEventListener('online', refresh); document.removeEventListener('visibilitychange', refresh); };
  }, [store]);
  useEffect(() => { if (!undo) return; const timer = setTimeout(() => setUndo(null), 8000); return () => clearTimeout(timer); }, [undo]);
  const stages = data ? [...new Set(data.items.map(task => task.stage))].sort((a, b) => a - b) : [];
  const change = async (id: string, completed: boolean) => {
    const task = data?.items.find(item => item.id === id);
    if (task) setOpen(value => ({ ...value, [task.stage]: true }));
    await store.update(id, completed);
    if (!store.getSnapshot().errors[id]) setUndo({ id, completed: !completed });
  };
  return <aside className={`sidebar${mobileOpen ? ' adaptation-open' : ''}`} aria-label="Адаптация">
    <nav className="section-tabs" aria-label="Разделы">
      <button className="section-tab selected adaptation-desktop-tab" aria-current="page">Адаптация</button>
      <button className="section-tab selected adaptation-toggle" aria-expanded={mobileOpen} aria-controls="adaptation-content"
        onClick={() => setMobileOpen(value => !value)}>Адаптация</button>
    </nav>
    <div id="adaptation-content">
      <h1>Ваш план адаптации</h1>
      <section className="progress-card" aria-label="Прогресс адаптации">
        <div className="progress-details">
          <p>Выполнено</p><strong>{data ? `${data.progress.completed} из ${data.progress.total}` : 'Загрузка…'}</strong>
          <div className="progress-track" role="progressbar" aria-label="Прогресс адаптации" aria-valuemin={0} aria-valuemax={100} aria-valuenow={data?.progress.percent}>
            <div className="progress-fill" style={{ width: `${data?.progress.percent ?? 0}%` }} />
          </div>
          {data && <><small className="adaptation-period">Начало: {new Date(`${data.started_on}T12:00:00`).toLocaleDateString('ru-RU')}</small>
            <small className="adaptation-period">По плану сейчас: {data.current_stage_label}</small></>}
        </div><img className="progress-art" src="/progress.png" alt="" />
      </section>
      {loading && <p role="status"><LoaderCircle size={16} className="spin" /> Загружаем план…</p>}
      {error && <div role="alert" className="error-banner"><p>{error}</p><button onClick={() => void store.refresh()}>Повторить</button></div>}
      {undo && <div className="checklist-notice" role="status">Отметка сохранена. <button className="text-button" onClick={() => {
        void store.update(undo.id, undo.completed); setUndo(null);
      }}>Отменить</button></div>}
      {data && <section className="checklist" aria-label="Этапы адаптации">
        <div className="section-heading"><h2>Этапы</h2><button className="text-button" onClick={() => {
          setOpen(Object.fromEntries(stages.map(stage => [stage, true]))); setHidden({});
        }}>Показать весь план</button></div>
        {data.progress.completed === data.progress.total && <p role="status">Все пункты выполнены. Адаптация завершена!</p>}
        {stages.map(stage => {
          const tasks = data.items.filter(task => task.stage === stage);
          const completed = tasks.filter(task => task.completed).length;
          const isOpen = open[stage] ?? (stage === data.current_stage || (stage < data.current_stage && completed < tasks.length));
          return <section className="checklist-stage" key={stage}>
            <button className="stage-heading" aria-expanded={isOpen} aria-controls={`stage-${stage}`}
              onClick={() => setOpen(value => ({ ...value, [stage]: !isOpen }))}>
              {isOpen ? <ChevronDown size={18} /> : <ChevronRight size={18} />}
              <span>{tasks[0].stage_label}</span><small>{completed}/{tasks.length}{completed === tasks.length ? ' ✓' : ''}</small>
            </button>
            <div id={`stage-${stage}`} hidden={!isOpen}>
              {completed === tasks.length && <p className="stage-note">Этап выполнен.</p>}
              {completed > 0 && <button className="text-button stage-filter" onClick={() => setHidden(value => ({ ...value,
                [stage]: value[stage]?.length ? [] : tasks.filter(task => task.completed).map(task => task.id) }))}>
                {hidden[stage]?.length ? 'Показать' : 'Скрыть'} выполненные · {completed}
              </button>}
              <ul className="checklist-items">{tasks.filter(task => !task.completed || !hidden[stage]?.includes(task.id)).map(task => <li key={task.id}>
                <div className={`checklist-item${task.completed ? ' checklist-item-completed' : ''}`}>
                  <input type="checkbox" className="checkbox" checked={task.completed} disabled={pending.includes(task.id)}
                    aria-label={`${task.completed ? 'Снять отметку' : 'Выполнить'}: ${task.title}`}
                    onChange={event => void change(task.id, event.target.checked)} />
                  <button className="checklist-content" aria-expanded={expanded === task.id} aria-controls={`details-${task.id}`}
                    onClick={() => setExpanded(value => value === task.id ? null : task.id)}>
                    <span className="checklist-copy"><span>{task.title}</span></span>
                    {pending.includes(task.id) ? <LoaderCircle className="spin" size={16} /> : <ChevronDown size={16} />}
                  </button>
                </div>
                {errors[task.id] && <p role="alert" className="task-error">{errors[task.id]} <button className="text-button" onClick={() => void store.refresh()}>Обновить</button></p>}
                <div id={`details-${task.id}`} hidden={expanded !== task.id} className="checklist-description">
                  <p>{task.description || 'Отметьте пункт, когда выполните это действие.'}</p>
                  {task.completed_at && <p>Выполнено: {new Date(task.completed_at).toLocaleDateString('ru-RU')}</p>}
                  {onHelp && <button className="text-button" onClick={() => onHelp(`Помоги с пунктом адаптации «${task.title}». ${task.description}`)}>Помоги с этим пунктом</button>}
                </div>
              </li>)}</ul>
            </div>
          </section>;
        })}
      </section>}
    </div>
  </aside>;
}
