import { useEffect, useReducer, useRef } from 'react';
import type { KeyboardEvent } from 'react';
import { boardSize, initialSnake, snakeReducer } from '../snake';
import type { Direction } from '../snake';

const controls = [
  { direction: 'up', key: 'ArrowUp' },
  { direction: 'left', key: 'ArrowLeft' },
  { direction: 'down', key: 'ArrowDown' },
  { direction: 'right', key: 'ArrowRight' },
] as const;

export function SnakeGame({ requestStatus, onClose }: { requestStatus?: string; onClose: () => void }) {
  const [game, dispatch] = useReducer(snakeReducer, undefined, initialSnake);
  const field = useRef<HTMLDivElement>(null);
  const touch = useRef<{ x: number; y: number } | null>(null);
  const finished = game.phase === 'lost' || game.phase === 'won';

  const settled = ['completed', 'failed', 'paused'].includes(requestStatus ?? '');
  useEffect(() => { field.current?.focus({ preventScroll: true }); }, []);

  useEffect(() => {
    if (game.phase !== 'running' || settled) return;
    function pauseWhenHidden() {
      if (document.hidden) dispatch({ type: 'pause' });
    }
    document.addEventListener('visibilitychange', pauseWhenHidden);
    pauseWhenHidden();
    const timer = window.setInterval(() => dispatch({ type: 'tick', random: Math.random() }), 150);
    return () => {
      window.clearInterval(timer);
      document.removeEventListener('visibilitychange', pauseWhenHidden);
    };
  }, [game.phase, settled]);

  function turn(direction: Direction) {
    if (settled) return;
    if (finished) dispatch({ type: 'restart' });
    else if (game.phase === 'paused') dispatch({ type: 'toggle' });
    dispatch({ type: 'turn', direction });
  }

  function handleKey(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key === 'Escape' || (settled && event.key === 'Enter')) {
      event.preventDefault(); onClose(); return;
    }
    const control = controls.find(item => item.key === event.key);
    if (!control) return;
    event.preventDefault();
    turn(control.direction);
  }

  const requestNotice = requestStatus === 'completed' ? 'Ответ готов.'
    : requestStatus === 'failed' ? 'Не удалось получить ответ.'
    : requestStatus === 'paused' ? 'Ответ на паузе.' : '';

  return <div className="snake-inline">
    <div ref={field} className="snake-board" tabIndex={0} role="application"
      aria-label="Змейка. Стрелки или свайп для игры, Escape для закрытия."
      onKeyDown={handleKey} onBlur={() => dispatch({ type: 'pause' })}
      onPointerDown={event => {
        if (!event.isPrimary) return;
        event.currentTarget.setPointerCapture(event.pointerId);
        touch.current = { x: event.clientX, y: event.clientY };
      }}
      onPointerCancel={() => { touch.current = null; }}
      onPointerUp={event => {
        if (!event.isPrimary) return;
        const start = touch.current;
        touch.current = null;
        if (!start) return;
        const x = event.clientX - start.x;
        const y = event.clientY - start.y;
        if (settled) { onClose(); return; }
        event.currentTarget.focus({ preventScroll: true });
        if (Math.max(Math.abs(x), Math.abs(y)) < 12) {
          if (finished) dispatch({ type: 'restart' });
          return;
        }
        turn(Math.abs(x) > Math.abs(y) ? (x > 0 ? 'right' : 'left') : (y > 0 ? 'down' : 'up'));
      }}>
      {game.food && <span className="snake-food" style={{ gridArea: `${game.food.y + 1} / ${game.food.x + 1}` }} />}
      {game.snake.map(({ x, y }, index) =>
        <span key={y * boardSize + x} className={index === 0 ? 'snake-head' : 'snake-body'}
          style={{ gridArea: `${y + 1} / ${x + 1}` }} />)}
      <span className="snake-score" aria-label="Счёт">{game.snake.length - 3}</span>
      {(settled || game.phase !== 'running') && <span className="snake-overlay" role="status">
        {requestNotice || (finished ? 'Ещё раз? Коснись поля' : 'Стрелки или свайп')}
        {settled && <small>Коснись поля, чтобы вернуться</small>}
      </span>}
    </div>
  </div>;
}
