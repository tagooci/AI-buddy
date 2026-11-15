import { act, fireEvent, render, screen, within } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { App } from '../src/App';
import { answer, button, checklist, history, json, question } from './fixtures';

const composer = () => screen.getByRole('textbox', { name: 'Сообщение AI Buddy' }) as HTMLTextAreaElement;

test('открывает историю и принимает новый вопрос, пока обрабатывается предыдущий', async () => {
  const submitted: string[] = [];
  const fetch = vi.fn(async (url: string, init: RequestInit) => {
    if (url.startsWith('/api/adaptation')) return json(checklist());
    if (url === '/api/messages?limit=20') return json(history([question('Первый вопрос')]));
    if (url === '/api/messages/' + encodeURIComponent('Первый вопрос') + '/stop') {
      return json({ user_message: question('Первый вопрос', 'stopping') });
    }
    if (url.startsWith('/api/messages/') && init.method === 'GET') {
      return json({ user_message: question('Первый вопрос') });
    }
    if (url === '/api/messages' && init.method === 'POST') {
      const { text } = JSON.parse(String(init.body));
      submitted.push(text);
      return json({ user_message: question(text, 'completed'), assistant_message: answer('a2', { content: 'Ответ на второй' }) }, 202);
    }
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  await screen.findByText('Думаю');
  expect(button('Сбросить контекст').disabled).toBe(true);

  fireEvent.change(composer(), { target: { value: 'Второй вопрос' } });
  fireEvent.keyDown(composer(), { key: 'Enter', shiftKey: true });
  expect(submitted).toEqual([]);
  fireEvent.keyDown(composer(), { key: 'Enter' });
  await screen.findByText('Ответ на второй');
  expect(submitted).toEqual(['Второй вопрос']);
  expect(composer().value).toBe('');
  expect(screen.getByText('Думаю')).toBeTruthy();
  await act(async () => { fireEvent.click(button('Остановить агента')); });
  expect(fetch.mock.calls.some(([url]) => url.endsWith('/stop'))).toBe(true);
});

test('переключает чек-листы и сверяет отметку после потери ответа сервера', async () => {
  let committed = false;
  let firstRead = true;
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url === '/api/messages?limit=20') return json(history());
    if (url === '/api/adaptation?track=adaptation') {
      if (firstRead) { firstRead = false; return json({}, 503); }
      return json(checklist(committed));
    }
    if (url === '/api/adaptation?track=backend') return json(checklist(false, 'Проверить Backend'));
    if (url === '/api/adaptation/tasks/fixture?track=adaptation') {
      expect(init.method).toBe('PATCH');
      expect(JSON.parse(String(init.body))).toEqual({ completed: true, expected_completed: false });
      committed = true;
      throw new TypeError('fixture connection closed');
    }
    throw new Error(`Unexpected request: ${url}`);
  }));
  render(<App />);
  expect(await screen.findByText(/Не удалось обновить план/)).toBeTruthy();
  fireEvent.click(within(screen.getByRole('complementary')).getByRole('button', { name: 'Повторить' }));
  await screen.findByText('0 из 1');
  fireEvent.click(button('Открыть тестовый проект'));
  expect(screen.getByText('Инструкция для тестов').closest('[hidden]')).toBeNull();
  fireEvent.click(screen.getByRole('checkbox', { name: 'Выполнить: Открыть тестовый проект' }));
  expect(await screen.findByText(/Не удалось подтвердить изменение/)).toBeTruthy();
  expect((screen.getByRole('checkbox', { name: 'Снять отметку: Открыть тестовый проект' }) as HTMLInputElement).checked).toBe(true);
  expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('100');

  const tabs = within(screen.getByRole('navigation', { name: 'Разделы' }));
  fireEvent.click(tabs.getByRole('button', { name: 'Backend' }));
  expect(await screen.findByRole('heading', { name: 'Ваш Backend-план' })).toBeTruthy();
  expect(await screen.findByText('Проверить Backend')).toBeTruthy();
  expect(screen.getByRole('progressbar').getAttribute('aria-valuenow')).toBe('0');
});

test('восстанавливает отправку после перезагрузки с прежним ключом', async () => {
  const keys: string[] = [];
  vi.stubGlobal('fetch', vi.fn(async (url: string, init: RequestInit) => {
    if (url.startsWith('/api/adaptation')) return json(checklist());
    if (url === '/api/messages?limit=20') return json(history());
    if (url === '/api/messages' && init.method === 'POST') {
      keys.push(JSON.parse(String(init.body)).client_request_id);
      if (keys.length === 1) throw new TypeError('fixture connection closed');
      return json({ user_message: question('Где инструкция?', 'completed'), assistant_message: answer('a') });
    }
    throw new Error(`Unexpected request: ${url}`);
  }));
  const first = render(<App />);
  await screen.findByText('Привет! Я AI Buddy');
  fireEvent.change(composer(), { target: { value: 'Где инструкция?' } });
  fireEvent.click(button('Отправить сообщение'));
  await screen.findByRole('alert');
  expect(button('Повторить отправку')).toBeTruthy();
  first.unmount();

  render(<App />);
  await screen.findByText('Тестовый ответ');
  expect(keys).toHaveLength(2);
  expect(keys[1]).toBe(keys[0]);
  expect(screen.queryByRole('alert')).toBeNull();
});

test('подгружает старые сообщения и сбрасывает контекст с сохранением ленты', async () => {
  vi.stubGlobal('fetch', vi.fn(async (url: string) => {
    if (url.startsWith('/api/adaptation')) return json(checklist());
    if (url === '/api/messages?limit=20') return json(history([
      answer('recent', { sources: [
        { title: 'Тестовый Playbook', section: 'Старт', url: 'https://example.test/guide' },
        { title: 'Локальный источник', section: '', url: 'file:///fixture.md' },
      ] }),
    ], 'older'));
    if (url === '/api/messages?limit=20&before=older') return json(history([question('Ранний вопрос', 'completed')]));
    if (url === '/api/messages/reset-context') return json({ status: 'ok' });
    throw new Error(`Unexpected request: ${url}`);
  }));
  render(<App />);
  const link = await screen.findByRole('link', { name: /Тестовый Playbook/ });
  expect(link.getAttribute('href')).toBe('https://example.test/guide');
  expect(screen.queryByText('Локальный источник')).toBeNull();
  fireEvent.click(button('Загрузить предыдущие сообщения'));
  await screen.findByText('Ранний вопрос');
  fireEvent.click(button('Сбросить контекст'));
  await screen.findByText('Контекст сброшен');
  expect(screen.getByText('Ранний вопрос')).toBeTruthy();
});

test('находит готовый ответ вне страницы истории после повтора вопроса', async () => {
  vi.useFakeTimers();
  const failed = { ...question('fixture', 'failed'), content: 'Проверить PR', error_code: 'GITHUB_RATE_LIMIT' };
  let retrying = false;
  let finished = false;
  const fetch = vi.fn(async (url: string, init: RequestInit) => {
    if (url.startsWith('/api/adaptation')) return json(checklist());
    if (url === '/api/messages?limit=20') return json(history(retrying ? [] : [failed]));
    if (url === '/api/messages/fixture/retry') {
      expect(init.method).toBe('POST');
      expect(JSON.parse(String(init.body))).toEqual({ client_request_id: expect.any(String) });
      retrying = true;
      return json({ user_message: { ...failed, status: 'processing' } }, 202);
    }
    if (url === '/api/messages/fixture' && finished) return json({
      user_message: { ...failed, status: 'completed' },
      assistant_message: answer('finished', { content: 'PR проверен', processing_seconds: 3 }),
    });
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  await act(async () => {});
  expect(screen.getByText(/GitHub ограничил запросы/)).toBeTruthy();
  await act(async () => { fireEvent.click(button('Повторить')); });
  expect(screen.getByText('Думаю')).toBeTruthy();
  finished = true;
  await act(async () => { await vi.advanceTimersByTimeAsync(2_000); });
  expect(screen.getByText('PR проверен')).toBeTruthy();
  expect(screen.getByText('Время ответа · 3 с')).toBeTruthy();
  expect(screen.queryByText('Думаю')).toBeNull();
});

test('возобновляет приостановленный запрос и сообщает об ошибке сброса контекста', async () => {
  let paused = true;
  const fetch = vi.fn(async (url: string, init: RequestInit) => {
    if (url.startsWith('/api/adaptation')) return json(checklist());
    if (url === '/api/messages?limit=20') {
      return json(history(paused ? [question('paused', 'paused')] : []));
    }
    if (url === '/api/messages/paused/resume' && init.method === 'POST') {
      paused = false;
      return json({
        user_message: question('paused', 'completed'),
        assistant_message: answer('fixture-answer', { status: 'needs_clarification', processing_seconds: 0 }),
      });
    }
    if (url === '/api/messages/reset-context') return json({}, 503);
    throw new Error(`Unexpected request: ${url}`);
  });
  vi.stubGlobal('fetch', fetch);
  render(<App />);
  await screen.findByRole('button', { name: 'Продолжить работу агента' });
  expect(button('Сбросить контекст').disabled).toBe(true);
  fireEvent.click(button('Продолжить работу агента'));
  await screen.findByText('Нужно уточнение');
  expect(screen.getByText('Время ответа · менее 1 с')).toBeTruthy();
  fireEvent.click(button('Сбросить контекст'));
  await screen.findByText('Не удалось подтвердить сброс контекста');
  expect(screen.getByText('Тестовый ответ')).toBeTruthy();
});
