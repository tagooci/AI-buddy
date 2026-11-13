import type { AdaptationApi } from './api';
import type { AdaptationChecklist } from './types';

interface AdaptationView {
  data?: AdaptationChecklist;
  loading: boolean;
  pending: string[];
  errors: Record<string, string>;
  error?: string;
}

export class AdaptationStore {
  private view: AdaptationView = { loading: true, pending: [], errors: {} };
  private listeners = new Set<() => void>();
  private generation = 0;
  private reading = false;
  private queue: Promise<void> = Promise.resolve();
  private api: AdaptationApi;
  constructor(api: AdaptationApi) { this.api = api; }
  getSnapshot = () => this.view;
  subscribe = (listener: () => void) => {
    this.listeners.add(listener);
    return () => { this.listeners.delete(listener); };
  };
  private publish(view: AdaptationView) {
    this.view = view;
    this.listeners.forEach(listener => listener());
  }
  stop = () => { this.generation++; this.reading = false; };
  refresh = async () => {
    if (this.view.pending.length || this.reading) return;
    this.reading = true;
    const generation = ++this.generation;
    try {
      const data = await this.api.get();
      if (generation === this.generation) this.publish({ ...this.view, data, loading: false, error: undefined });
    } catch {
      if (generation === this.generation) this.publish({ ...this.view, loading: false,
        error: 'Не удалось обновить план. Проверьте подключение и повторите.' });
    } finally { if (generation === this.generation) this.reading = false; }
  };
  update = (id: string, completed: boolean): Promise<void> => {
    if (!this.view.data || this.view.pending.includes(id)) return Promise.resolve();
    const task = this.view.data.items.find(item => item.id === id);
    if (!task || task.completed === completed) return Promise.resolve();
    this.generation++; this.reading = false;
    this.publish({ ...this.view, pending: [...this.view.pending, id], errors: { ...this.view.errors, [id]: '' } });
    const run = async () => {
      try {
        const data = await this.api.update(id, completed, task.completed);
        this.publish({ ...this.view, data });
      } catch {
        // A lost response may already have committed. Reconcile before another write.
        let data = this.view.data;
        try { data = await this.api.get(); } catch { /* Keep the last confirmed snapshot. */ }
        this.publish({ ...this.view, data, errors: { ...this.view.errors,
          [id]: 'Не удалось подтвердить изменение. Проверьте отметку и повторите при необходимости.' } });
      } finally {
        this.publish({ ...this.view, pending: this.view.pending.filter(value => value !== id) });
      }
    };
    this.queue = this.queue.then(run, run);
    return this.queue;
  };
}
