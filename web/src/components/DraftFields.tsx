import { CalendarDays, Check, ChevronDown, ChevronLeft, ChevronRight, Clock3 } from 'lucide-react';
import { useEffect, useRef, useState } from 'react';
import { createPortal } from 'react-dom';

function usePicker(calendar = false) {
  const root = useRef<HTMLDivElement>(null);
  const panel = useRef<HTMLDivElement>(null);
  const [position, setPosition] = useState({ left: 0, top: 0, width: 0 });
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (!open) return;
    const close = (event: PointerEvent) => { if (!root.current?.contains(event.target as Node) && !panel.current?.contains(event.target as Node)) setOpen(false); };
    const scroll = (event: Event) => { if (!panel.current?.contains(event.target as Node)) setOpen(false); };
    document.addEventListener('pointerdown', close);
    window.addEventListener('scroll', scroll, true);
    return () => { document.removeEventListener('pointerdown', close); window.removeEventListener('scroll', scroll, true); };
  }, [open]);
  function toggle() {
    const rect = root.current?.getBoundingClientRect();
    const height = calendar ? 400 : 280;
    const upwards = Boolean(rect && window.innerHeight - rect.bottom < height && rect.top > height);
    if (rect) {
      const width = Math.min(calendar ? 320 : rect.width, window.innerWidth - 32);
      setPosition({ left: Math.max(16, Math.min(rect.left, window.innerWidth - width - 16)),
        top: Math.max(12, Math.min(upwards ? rect.top - height - 8 : rect.bottom + 8, window.innerHeight - height - 12)), width });
    }
    setOpen(!open);
  }
  return { root, panel, position, open, setOpen, toggle };
}

export function DraftSelect({ label, value, options, disabled, onChange }: {
  label: string; value: string; options: { id: string; label: string }[]; disabled: boolean; onChange: (value: string) => void;
}) {
  const { root, panel, position, open, setOpen, toggle } = usePicker();
  const trigger = useRef<HTMLButtonElement>(null);
  return <div className="draft-picker" ref={root} onKeyDown={event => {
    if (event.key === 'Escape') { setOpen(false); trigger.current?.focus(); }
    if (['ArrowDown', 'ArrowUp', 'Home', 'End'].includes(event.key)) {
      event.preventDefault();
      if (!open) { toggle(); return; }
      const rows = Array.from(panel.current?.querySelectorAll<HTMLButtonElement>('[role=option]') ?? []);
      const index = rows.findIndex(row => row === document.activeElement);
      const next = event.key === 'Home' ? 0 : event.key === 'End' ? rows.length - 1
        : index < 0 ? (event.key === 'ArrowDown' ? 0 : rows.length - 1)
          : (index + (event.key === 'ArrowDown' ? 1 : -1) + rows.length) % rows.length;
      rows[next]?.focus();
    }
  }}>
    <button ref={trigger} type="button" role="combobox" aria-label={label} aria-expanded={open} aria-haspopup="listbox"
      className={`draft-picker-trigger ${open ? 'is-open' : ''}`} disabled={disabled} onClick={toggle}>
      <span>{options.find(o => o.id === value)?.label ?? 'Выберите вариант'}</span><ChevronDown size={18} />
    </button>
    {open && !disabled && createPortal(<div ref={panel} className="draft-picker-panel" style={{ position: 'fixed', ...position, right: 'auto', zIndex: 100 }} role="listbox" aria-label={label}>
      {options.map(o => <button type="button" role="option" aria-selected={o.id === value} key={o.id}
        className={`draft-picker-option ${o.id === value ? 'selected' : ''}`} onClick={() => {
          onChange(o.id); setOpen(false); trigger.current?.focus();
        }}><span>{o.label}</span>{o.id === value && <Check size={17} />}</button>)}
    </div>, document.body)}
  </div>;
}

const pad = (n: number) => String(n).padStart(2, '0');
const dayKey = (d: Date) => `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;

export function DraftDateTime({ label, value, disabled, onChange }: {
  label: string; value: string; disabled: boolean; onChange: (value: string) => void;
}) {
  const { root, panel, position, open, setOpen, toggle } = usePicker(true);
  const trigger = useRef<HTMLButtonElement>(null);
  const selected = value.slice(0, 10);
  const [month, setMonth] = useState(() => new Date(`${selected || dayKey(new Date())}T12:00:00`));
  const first = new Date(month.getFullYear(), month.getMonth(), 1, 12);
  const start = new Date(first); start.setDate(1 - (first.getDay() + 6) % 7);
  const days = Array.from({ length: 42 }, (_, index) => { const d = new Date(start); d.setDate(start.getDate() + index); return d; });
  const hours = value.slice(11, 13) || '09';
  const minutes = value.slice(14, 16) || '00';
  const display = selected ? new Date(`${selected}T12:00:00`).toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' }) : 'Выберите дату';
  function update(date: string, h = hours, m = minutes) { onChange(`${date}T${h}:${m}`); }
  return <div ref={root} className="draft-picker date-time-picker" onKeyDown={event => {
    if (event.key === 'Escape') { setOpen(false); trigger.current?.focus(); }
  }}>
    <button ref={trigger} type="button" className={`draft-picker-trigger ${open ? 'is-open' : ''}`} aria-label={label}
      aria-expanded={open} aria-haspopup="dialog" disabled={disabled} onClick={() => {
        if (!open && selected) setMonth(new Date(`${selected}T12:00:00`)); toggle();
      }}><CalendarDays size={19} /><span>{display}<small>{hours}:{minutes}</small></span><ChevronDown size={17} /></button>
    {open && !disabled && createPortal(<div ref={panel} className="draft-picker-panel calendar-panel" style={{ position: 'fixed', ...position, right: 'auto', zIndex: 100 }} role="dialog" aria-label={`Календарь: ${label}`}>
      <div className="calendar-heading">
        <button type="button" aria-label="Предыдущий месяц" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() - 1, 1, 12))}><ChevronLeft size={18} /></button>
        <strong>{month.toLocaleDateString('ru-RU', { month: 'long', year: 'numeric' })}</strong>
        <button type="button" aria-label="Следующий месяц" onClick={() => setMonth(new Date(month.getFullYear(), month.getMonth() + 1, 1, 12))}><ChevronRight size={18} /></button>
      </div>
      <div className="calendar-grid">
        {['Пн', 'Вт', 'Ср', 'Чт', 'Пт', 'Сб', 'Вс'].map(d => <span className="calendar-weekday" key={d}>{d}</span>)}
        {days.map(d => <button type="button" key={dayKey(d)} aria-label={d.toLocaleDateString('ru-RU', { day: 'numeric', month: 'long', year: 'numeric' })}
          aria-pressed={dayKey(d) === selected} className={`${d.getMonth() !== month.getMonth() ? 'other-month' : ''} ${dayKey(d) === selected ? 'selected' : ''} ${dayKey(d) === dayKey(new Date()) ? 'today' : ''}`}
          onClick={() => update(dayKey(d))}>{d.getDate()}</button>)}
      </div>
      <div className="calendar-time"><Clock3 size={17} /><span>Время</span>
        <select aria-label={`Часы: ${label}`} value={hours} onChange={e => update(selected || dayKey(month), e.target.value)}>
          {Array.from({ length: 24 }, (_, h) => <option key={h} value={pad(h)}>{pad(h)}</option>)}
        </select><span>:</span><select aria-label={`Минуты: ${label}`} value={minutes} onChange={e => update(selected || dayKey(month), hours, e.target.value)}>
          {Array.from({ length: 60 }, (_, m) => <option key={m} value={pad(m)}>{pad(m)}</option>)}
        </select>
      </div>
      <div className="calendar-footer"><button type="button" onClick={() => update(dayKey(new Date()))}>Сегодня</button>
        <button type="button" className="calendar-done" onClick={() => { setOpen(false); trigger.current?.focus(); }}>Готово</button></div>
    </div>, document.body)}
  </div>;
}
