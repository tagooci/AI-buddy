import { act, fireEvent, render, screen } from '@testing-library/react';
import { expect, test, vi } from 'vitest';
import { SnakeGame } from '../src/components/SnakeGame';
import { initialSnake, snakeReducer } from '../src/snake';
import { button } from './fixtures';

test('игра ставится на паузу и сообщает о готовом ответе', () => {
  vi.useFakeTimers();
  const dialog = HTMLDialogElement.prototype;
  const showModal = dialog.showModal;
  const close = dialog.close;
  dialog.showModal = function () { this.setAttribute('open', ''); };
  dialog.close = function () { this.removeAttribute('open'); };
  const onClose = vi.fn();
  const view = render(<SnakeGame onClose={onClose} />);
  try {
    const game = screen.getByRole('dialog', { name: 'Змейка' });
    expect(screen.getByText('Ждём ответ на ваш запрос…')).toBeTruthy();
    fireEvent.keyDown(game, { key: 'ArrowRight' });
    act(() => vi.advanceTimersByTime(750));
    expect(screen.getByText('Счёт · 1')).toBeTruthy();
    fireEvent.click(button('Пауза'));
    act(() => vi.advanceTimersByTime(2_000));
    expect(screen.getByText('Счёт · 1')).toBeTruthy();
    fireEvent.click(button('Продолжить'));
    act(() => vi.advanceTimersByTime(2_000));
    expect(screen.getByText('Игра окончена')).toBeTruthy();
    fireEvent.click(button('Играть снова'));
    expect(screen.getByText('Счёт · 0')).toBeTruthy();

    view.rerender(<SnakeGame requestStatus="completed" onClose={onClose} />);
    expect(screen.getByText('Ответ готов.')).toBeTruthy();
    fireEvent.click(button('К чату'));
    expect(onClose).toHaveBeenCalledOnce();
  } finally {
    view.unmount();
    dialog.showModal = showModal;
    dialog.close = close;
  }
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
