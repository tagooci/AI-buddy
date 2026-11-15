import { fireEvent, render, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { App } from '../src/App';
import type { DraftPage } from '../src/types';
import { answer, button, checklist, history, json, question } from './fixtures';

const values = {
  summary: 'Тестовая заявка', kind_id: 'leave',
  starts_at: '2030-05-01T09:00:00+03:00', ends_at: '2030-05-03T18:00:00+03:00',
};

test('редактирует вид и время отсутствия, сохраняет часовой пояс и подтверждает заявку', async () => {
  let saved = values;
  let state = 'draft';
  const fetch = vi.fn(async (url: string, init: RequestInit) => {
    if (url.startsWith('/api/adaptation')) return json(checklist());
    if (url === '/api/messages?limit=20') return json(history([
      answer('preview', { content: '- Название: Старая заявка', confirmation: { state: 'draft', summary: saved.summary } }),
    ]));
    if (url.endsWith('/leave-edit')) {
      if (init.method === 'GET') return json({ values: saved, options: [
        { id: 'leave', label: 'Отпуск' }, { id: 'other', label: 'Другое' },
      ] });
      saved = JSON.parse(String(init.body));
      return json({ state, summary: saved.summary });
    }
    if (url.endsWith('/leave-decision')) {
      if (init.method === 'GET') return json({ state, summary: saved.summary });
      state = 'succeeded';
      return json({ user_message: question('Подтверждение', 'completed'), assistant_message: answer('receipt', { content: 'Заявка принята' }) });
    }
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  fireEvent.click(await screen.findByRole('button', { name: 'Изменить заявку' }));
  fireEvent.change(await screen.findByRole('textbox', { name: 'Название заявки' }), { target: { value: 'Новая заявка' } });
  const select = screen.getByRole('combobox', { name: 'Вид отсутствия' });
  fireEvent.keyDown(select, { key: 'ArrowDown' });
  fireEvent.keyDown(select, { key: 'End' });
  const other = screen.getByRole('option', { name: 'Другое' });
  expect(document.activeElement).toBe(other);
  fireEvent.click(other);
  fireEvent.click(button('Начало отсутствия'));
  fireEvent.click(button('Следующий месяц'));
  fireEvent.click(button('Предыдущий месяц'));
  fireEvent.click(button('2 мая 2030 г.'));
  fireEvent.change(screen.getByRole('combobox', { name: 'Часы: Начало отсутствия' }), { target: { value: '10' } });
  fireEvent.click(button('Сохранить изменения'));
  await screen.findByText('Название: Новая заявка');
  expect(saved).toEqual({ ...values, summary: 'Новая заявка', kind_id: 'other', starts_at: '2030-05-02T10:00:00+03:00' });

  fireEvent.click(button('Подтвердить'));
  await screen.findByText('Заявка принята');
  const confirmation = fetch.mock.calls.find(([url, init]) => url.endsWith('/leave-decision') && init.method === 'POST');
  expect(JSON.parse(String(confirmation?.[1].body))).toMatchObject({ decision: 'confirm', client_request_id: expect.any(String) });
});

test('обновляет список черновиков после удаления', async () => {
  let deleted = false;
  const fetch = vi.fn(async (url: string) => {
    if (url.startsWith('/api/adaptation')) return json(checklist());
    const page: DraftPage = deleted ? { draft_count: 0, drafts: [] } : {
      draft_count: 1, drafts: [{ id: 'fixture-draft', ...values, state: 'cancelled' }],
    };
    if (url === '/api/messages?limit=20') return json(history([answer('list', page)]));
    if (url === '/api/leave-drafts') return json(page);
    if (url === '/api/leave-drafts/fixture-draft/delete') {
      deleted = true;
      return json({ state: 'deleted' });
    }
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  expect(await screen.findByText('01.05.2030 09:00 — 03.05.2030 18:00')).toBeTruthy();
  fireEvent.click(button('Удалить'));
  await screen.findByText('Черновиков для удаления нет.');
  expect(screen.queryByText(values.summary)).toBeNull();
});
