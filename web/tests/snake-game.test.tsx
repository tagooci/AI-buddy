import { act, fireEvent, render, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { SnakeGame } from '../src/components/SnakeGame';
import { initialSnake, snakeReducer } from '../src/snake';

test('встроенная игра ставится на паузу и сообщает о готовом ответе', () => {
  vi.useFakeTimers();
  vi.spyOn(Math, 'random').mockReturnValue(0);
  const onClose = vi.fn();
  const view = render(<SnakeGame onClose={onClose} />);
  const game = screen.getByRole('application', { name: /Змейка/ });
  const score = () => screen.getByLabelText('Счёт').textContent;
  expect(document.activeElement).toBe(game);
  expect(screen.getByRole('status').textContent).toBe('Стрелки или свайп');

  fireEvent.keyDown(game, { key: 'ArrowRight' });
  act(() => vi.advanceTimersByTime(750));
  expect(score()).toBe('1');

  fireEvent.blur(game);
  expect(screen.getByRole('status').textContent).toBe('Стрелки или свайп');
  act(() => vi.advanceTimersByTime(2_000));
  expect(score()).toBe('1');

  fireEvent.keyDown(game, { key: 'ArrowRight' });
  act(() => vi.advanceTimersByTime(2_000));
  expect(screen.getByText('Ещё раз? Коснись поля')).toBeTruthy();
  fireEvent.keyDown(game, { key: 'ArrowRight' });
  expect(score()).toBe('0');

  view.rerender(<SnakeGame requestStatus="completed" onClose={onClose} />);
  expect(screen.getByText('Ответ готов.')).toBeTruthy();
  act(() => vi.advanceTimersByTime(2_000));
  expect(score()).toBe('0');
  fireEvent.keyDown(game, { key: 'Enter' });
  expect(onClose).toHaveBeenCalledOnce();
});

test('отклоняет разворот и применяет два поворота на разных тиках', () => {
  const start = snakeReducer(initialSnake(), { type: 'toggle' });
  expect(snakeReducer(start, { type: 'turn', direction: 'left' })).toBe(start);
  const up = snakeReducer(start, { type: 'turn', direction: 'up' });
  const queued = snakeReducer(up, { type: 'turn', direction: 'left' });
  const first = snakeReducer(queued, { type: 'tick', random: 0 });
  expect(first.snake[0]).toEqual({ x: 5, y: 7 });
  const second = snakeReducer(first, { type: 'tick', random: 0 });
  expect(second.snake[0]).toEqual({ x: 4, y: 7 });
  expect(second.turns).toEqual([]);
});
