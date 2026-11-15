import { ArrowDown, ArrowLeft, ArrowRight, ArrowUp, X } from 'lucide-react';
import { useEffect, useReducer, useRef } from 'react';
import type { KeyboardEvent } from 'react';
import { boardSize, initialSnake, snakeReducer } from '../snake';
import type { Direction } from '../snake';

const controls = [
  { direction: 'up', key: 'ArrowUp', label: 'Вверх', Icon: ArrowUp },
  { direction: 'left', key: 'ArrowLeft', label: 'Влево', Icon: ArrowLeft },
  { direction: 'down', key: 'ArrowDown', label: 'Вниз', Icon: ArrowDown },
  { direction: 'right', key: 'ArrowRight', label: 'Вправо', Icon: ArrowRight },
] as const;

export function SnakeGame({ requestStatus, onClose }: { requestStatus?: string; onClose: () => void }) {
  const [game, dispatch] = useReducer(snakeReducer, undefined, initialSnake);
  const dialog = useRef<HTMLDialogElement>(null);
  const touch = useRef<{ x: number; y: number } | null>(null);
  const finished = game.phase === 'lost' || game.phase === 'won';

  useEffect(() => {
    const panel = dialog.current!;
    panel.showModal();
    return () => panel.close();
  }, []);

  useEffect(() => {
    if (game.phase !== 'running') return;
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
  }, [game.phase]);

  function turn(direction: Direction) {
    dispatch({ type: 'turn', direction });
  }

  function handleKey(event: KeyboardEvent<HTMLDialogElement>) {
    const control = controls.find(item => item.key === event.key);
    if (!control) return;
    event.preventDefault();
    turn(control.direction);
  }

  const requestNotice = requestStatus === 'completed' ? 'Ответ готов.'
    : requestStatus === 'failed' ? 'Не удалось получить ответ.'
    : requestStatus === 'paused' ? 'Ответ на паузе.' : '';

  return <dialog ref={dialog} className="snake-dialog" aria-labelledby="snake-title"
    onKeyDown={handleKey} onCancel={event => { event.preventDefault(); onClose(); }}>
    <header className="snake-header">
      <h2 id="snake-title">Змейка</h2>
      <button type="button" className="snake-icon" aria-label="Закрыть игру" onClick={onClose}><X size={21} /></button>
    </header>
    {requestNotice ? <div className="snake-notice" role="status">
      {requestNotice} <button type="button" className="text-button" onClick={onClose}>К чату</button>
    </div> : <p className="snake-waiting" role="status">Ждём ответ на ваш запрос…</p>}
    <div className="snake-score">Счёт · {game.snake.length - 3}</div>
    <div className="snake-board" aria-hidden="true"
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
        if (Math.max(Math.abs(x), Math.abs(y)) < 12) return;
        turn(Math.abs(x) > Math.abs(y) ? (x > 0 ? 'right' : 'left') : (y > 0 ? 'down' : 'up'));
      }}>
      {game.food && <span className="snake-food" style={{ gridArea: `${game.food.y + 1} / ${game.food.x + 1}` }} />}
      {game.snake.map(({ x, y }, index) =>
        <span key={y * boardSize + x} className={index === 0 ? 'snake-head' : 'snake-body'}
          style={{ gridArea: `${y + 1} / ${x + 1}` }} />)}
    </div>
    {finished && <p className="snake-result" role="status">{game.phase === 'won' ? 'Поле заполнено!' : 'Игра окончена'}</p>}
    <div className="snake-actions">
      <button type="button" className="snake-start" onClick={() => dispatch({ type: finished ? 'restart' : 'toggle' })}>
        {finished ? 'Играть снова' : game.phase === 'running' ? 'Пауза' : game.phase === 'paused' ? 'Продолжить' : 'Начать'}
      </button>
      <div className="snake-directions" aria-label="Управление">
        {controls.map(({ direction, label, Icon }) => <button type="button" className="snake-icon"
          key={direction} aria-label={label} disabled={finished || game.phase === 'paused'}
          onClick={() => turn(direction)}><Icon size={18} /></button>)}
      </div>
    </div>
  </dialog>;
}
