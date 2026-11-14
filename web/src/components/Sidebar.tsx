import { useEffect, useState, useSyncExternalStore } from 'react';
import { ChevronDown, ChevronRight, LoaderCircle } from 'lucide-react';
import { adaptationApi } from '../api';
import { AdaptationStore } from '../adaptation-store';

export type Track = 'adaptation' | 'backend';
export function Sidebar({ track, onSelect }: { track: Track; onSelect: (track: Track) => void }) {
  return <SidebarPlan key={track} track={track} onSelect={onSelect} />;
}

function SidebarPlan({ track, onSelect }: { track: Track; onSelect: (track: Track) => void }) {
  const [store] = useState(() => new AdaptationStore({ ...adaptationApi,
    get: () => adaptationApi.get(track),
    update: (id, completed, expected) => adaptationApi.update(id, completed, expected, track),
  }));
  const { data, loading, pending, errors, error } = useSyncExternalStore(store.subscribe, store.getSnapshot);
  const [open, setOpen] = useState<Record<number, boolean>>({});
  const [expanded, setExpanded] = useState<string | null>(null);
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
  const stages = data ? [...new Set(data.items.map(task => task.stage))].sort((a, b) => a - b) : [];
  const isStageOpen = (stage: number) => open[stage] ?? (stage === data?.current_stage ||
    (stage < (data?.current_stage ?? 0) && !!data?.items.some(task => task.stage === stage && !task.completed)));
  const fullPlanOpen = stages.length > 0 && stages.every(isStageOpen);
  const change = async (id: string, completed: boolean) => {
    const task = data?.items.find(item => item.id === id);
    if (task) setOpen(value => ({ ...value, [task.stage]: true }));
    await store.update(id, completed);
  };
  return <aside className="sidebar adaptation-open" aria-label={track === 'backend' ? 'Backend' : 'Адаптация'}>
    <nav className="section-tabs checklist-tabs" aria-label="Чек-листы">
      {(['adaptation', 'backend'] as Track[]).map(value => <button key={value}
        className={`section-tab${track === value ? ' selected' : ''}`}
        aria-pressed={track === value} onClick={() => onSelect(value)}>
        {value === 'backend' ? 'Backend' : 'Адаптация'}
      </button>)}
    </nav>
    <div id="adaptation-content">
      <h1>{track === 'backend' ? 'Ваш Backend-план' : 'Ваш план адаптации'}</h1>
      <section className="progress-card" aria-label="Прогресс адаптации">
        <div className="progress-details">
          <p>Выполнено</p><strong>{data ? `${data.progress.completed} из ${data.progress.total}` : 'Загрузка…'}</strong>
          <div className="progress-track" role="progressbar" aria-label="Прогресс адаптации" aria-valuemin={0} aria-valuemax={100} aria-valuenow={data?.progress.percent}>
            <div className="progress-fill" style={{ width: `${data?.progress.percent ?? 0}%` }} />
          </div>
          {data && <><small className="adaptation-period">Начало: {new Date(`${data.started_on}T12:00:00`).toLocaleDateString('ru-RU')}</small>
            <small className="adaptation-period">По плану сейчас: {data.current_stage_label}</small></>}
        </div><img className={`progress-art${track === 'backend' ? ' progress-art-backend' : ''}`} src={track === 'backend' ? '/backend-progress.png' : '/progress.png'} alt="" />
      </section>
      {loading && <p role="status"><LoaderCircle size={16} className="spin" /> Загружаем план…</p>}
      {error && <div role="alert" className="error-banner"><p>{error}</p><button onClick={() => void store.refresh()}>Повторить</button></div>}
      {data && <section className="checklist" aria-label="Этапы адаптации">
        <div className="section-heading"><h2>Этапы</h2><button className="text-button plan-toggle" aria-expanded={fullPlanOpen} onClick={() => {
          setOpen(Object.fromEntries(stages.map(stage => [stage, !fullPlanOpen])));
        }}>{fullPlanOpen ? 'Скрыть весь план' : 'Показать весь план'}</button></div>
        {data.progress.completed === data.progress.total && <p role="status">{track === 'backend' ? 'Все пункты Backend выполнены!' : 'Все пункты выполнены. Адаптация завершена!'}</p>}
        {stages.map(stage => {
          const tasks = data.items.filter(task => task.stage === stage);
          const completed = tasks.filter(task => task.completed).length;
          const isOpen = isStageOpen(stage);
          return <section className="checklist-stage" key={stage}>
            <button className="stage-heading" aria-expanded={isOpen} aria-controls={`stage-${stage}`}
              onClick={() => setOpen(value => ({ ...value, [stage]: !isOpen }))}>
              {isOpen ? <ChevronDown size={18} /> : <ChevronRight size={18} />}
              <span>{tasks[0].stage_label}</span><small>{completed}/{tasks.length}{completed === tasks.length && <svg className="stage-check" width="14" height="14" viewBox="0 0 24 24" fill="none" aria-hidden="true"><path d="M4 10L9 15L19 5" stroke="currentColor" strokeWidth="2" strokeLinecap="square" strokeLinejoin="miter" /></svg>}</small>
            </button>
            <div id={`stage-${stage}`} hidden={!isOpen}>
              {completed === tasks.length && <p className="stage-note">Этап выполнен.</p>}
              <ul className="checklist-items">{tasks.map(task => <li key={task.id}>
                <div className={`checklist-item${task.completed ? ' checklist-item-completed' : ''}`}>
                  <input type="checkbox" className="checkbox" checked={task.completed} disabled={pending.includes(task.id)}
                    aria-label={`${task.completed ? 'Снять отметку' : 'Выполнить'}: ${task.title}`}
                    onChange={event => void change(task.id, event.target.checked)} />
                  {task.description.trim() ? <button className="checklist-content" aria-expanded={expanded === task.id} aria-controls={`details-${task.id}`}
                    onClick={() => setExpanded(value => value === task.id ? null : task.id)}>
                    <span className="checklist-copy"><span>{task.title}</span></span>
                    {pending.includes(task.id) ? <LoaderCircle className="spin" size={16} />
                      : expanded === task.id ? <ChevronDown size={16} /> : <ChevronRight size={16} />}
                  </button> : <div className="checklist-content">
                    <span className="checklist-copy"><span>{task.title}</span></span>
                    {pending.includes(task.id) && <LoaderCircle className="spin" size={16} />}
                  </div>}
                </div>
                {errors[task.id] && <p role="alert" className="task-error">{errors[task.id]} <button className="text-button" onClick={() => void store.refresh()}>Обновить</button></p>}
                {task.description.trim() && <div id={`details-${task.id}`} hidden={expanded !== task.id} className="checklist-description">
                  <p>{task.description}</p>
                  {task.completed_at && <p>Выполнено: {new Date(task.completed_at).toLocaleDateString('ru-RU')}</p>}
                </div>}
              </li>)}</ul>
            </div>
          </section>;
        })}
      </section>}
    </div>
  </aside>;
}
