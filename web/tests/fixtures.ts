import { screen } from '@testing-library/react';
import type { AdaptationChecklist, Message } from '../src/types';

type UserMessage = Extract<Message, { role: 'user' }>;
type AssistantMessage = Extract<Message, { role: 'assistant' }>;

export function question(id: string, status: UserMessage['status'] = 'processing'): UserMessage {
  return { id, role: 'user', content: id, status, created_at: '2030-05-01T12:00:00Z', sources: [] };
}

export function answer(id: string, fields: Partial<Omit<AssistantMessage, 'role'>> = {}): AssistantMessage {
  return {
    id, role: 'assistant', content: 'Тестовый ответ', status: 'answered',
    created_at: '2030-05-01T12:00:01Z', sources: [], ...fields,
  };
}

export function history(messages: Message[] = [], next_before: string | null = null) {
  return { messages, next_before, has_more: next_before !== null };
}

export function checklist(completed = false, title = 'Открыть тестовый проект'): AdaptationChecklist {
  return {
    audience: 'intern', started_on: '2030-05-01', current_stage: 0, current_stage_label: 'Первая неделя',
    progress: { completed: Number(completed), total: 1, percent: completed ? 100 : 0 },
    history: [],
    items: [{
      id: 'fixture', title, description: 'Инструкция для тестов', stage: 0, stage_label: 'Первая неделя',
      completed, completed_at: completed ? '2030-05-01T12:00:00Z' : null,
    }],
  };
}

export function json(value: unknown, status = 200) {
  return new Response(JSON.stringify(value), { status, headers: { 'Content-Type': 'application/json' } });
}

export function button(name: string) {
  return screen.getByRole('button', { name }) as HTMLButtonElement;
}
