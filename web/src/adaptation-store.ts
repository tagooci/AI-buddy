import { ApiFailure, type AdaptationApi } from './api';
import type { AdaptationChecklist } from './types';

interface AdaptationView {
  data?: AdaptationChecklist;
  loading: boolean;
  saving: boolean;
  error?: string;
}

export class AdaptationStore {
  private view: AdaptationView = { loading: true, saving: false };
  private listeners = new Set<() => void>();
  private generation = 0;
  private reading = false;

  constructor(private api: AdaptationApi) {}

  getSnapshot = () => this.view;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };

  private publish(view: AdaptationView) {
    this.view = view;
    this.listeners.forEach(listener => listener());
  }

  stop = () => {
    this.generation++;
    this.reading = false;
  };

  refresh = async () => {
    if (this.view.saving || this.reading) return;
    this.reading = true;
    const generation = ++this.generation;
    this.publish({ ...this.view, loading: !this.view.data });
    try {
      const data = await this.api.get();
      if (generation === this.generation) this.publish({ data, loading: false, saving: false });
    } catch {
      if (generation === this.generation) this.publish({
        ...this.view, loading: false,
        error: 'Не удалось обновить чек-лист. Проверьте подключение и повторите запрос.',
      });
    } finally {
      if (generation === this.generation) this.reading = false;
    }
  };

  update = async (id: string, completed: boolean) => {
    const previous = this.view.data;
    if (!previous || this.view.saving) return;
    const task = [...previous.items, ...previous.history].find(item => item.id === id);
    if (!task || task.completed === completed) return;
    const generation = ++this.generation;
    this.reading = false;
    const changed = { ...task, completed, completed_at: completed ? new Date().toISOString() : null };
    const count = previous.progress.completed + (completed ? 1 : -1);
    const items = previous.items.map(item => item.id === id ? changed : item);
    const history = previous.history.filter(item => item.id !== id);
    if (!items.some(item => item.id === id)) items.push(changed);
    const reopenFirstWeek = !completed && task.stage === 0;
    this.publish({ data: {
      ...previous,
      current_stage: reopenFirstWeek ? 0 : previous.current_stage,
      current_stage_label: reopenFirstWeek ? task.stage_label : previous.current_stage_label,
      items: reopenFirstWeek ? items.filter(item => item.stage === 0) : items,
      history: reopenFirstWeek ? history.filter(item => item.stage === 0) : history,
      progress: { ...previous.progress, completed: count, percent: Math.round(count * 100 / previous.progress.total) },
    }, loading: false, saving: true });
    try {
      const data = await this.api.update(id, completed);
      if (generation === this.generation) this.publish({ data, loading: false, saving: false });
    } catch (error) {
      if (generation !== this.generation) return;
      this.publish({ data: previous, loading: false, saving: false,
        error: error instanceof ApiFailure && error.status > 0 ? error.message
          : 'Не удалось подтвердить сохранение отметки. Обновите чек-лист и проверьте её состояние.',
      });
    }
  };

  archive = async (ids: string[]) => {
    const previous = this.view.data;
    if (!previous || this.view.saving) return;
    const tasks = previous.items.filter(item => ids.includes(item.id) && item.completed);
    if (!tasks.length) return;
    const generation = ++this.generation;
    this.reading = false;
    const removed = new Set(tasks.map(item => item.id));
    this.publish({ data: {
      ...previous,
      items: previous.items.filter(item => !removed.has(item.id)),
      history: [...tasks, ...previous.history].sort((a, b) =>
        Date.parse(b.completed_at!) - Date.parse(a.completed_at!)),
    }, loading: false, saving: true });
    try {
      const data = await this.api.archive([...removed]);
      if (generation === this.generation) this.publish({ data, loading: false, saving: false });
    } catch {
      if (generation === this.generation) this.publish({ data: previous, loading: false, saving: false,
        error: 'Не удалось перенести выполненные пункты в историю. Повторите запрос.',
      });
    }
  };
}
