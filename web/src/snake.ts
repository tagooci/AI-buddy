export const boardSize = 16;
export type Direction = 'up' | 'down' | 'left' | 'right';
type Cell = { x: number; y: number };
type Game = {
  snake: Cell[];
  food: Cell | null;
  direction: Direction;
  turns: Direction[];
  phase: 'ready' | 'running' | 'paused' | 'lost' | 'won';
};
type Action =
  | { type: 'turn'; direction: Direction }
  | { type: 'tick'; random: number }
  | { type: 'toggle' }
  | { type: 'pause' }
  | { type: 'restart' };

const offsets: Record<Direction, Cell> = {
  up: { x: 0, y: -1 },
  down: { x: 0, y: 1 },
  left: { x: -1, y: 0 },
  right: { x: 1, y: 0 },
};

const sameCell = (a: Cell, b: Cell) => a.x === b.x && a.y === b.y;

export function initialSnake(): Game {
  return {
    snake: [{ x: 5, y: 8 }, { x: 4, y: 8 }, { x: 3, y: 8 }],
    food: { x: 10, y: 8 },
    direction: 'right',
    turns: [],
    phase: 'ready',
  };
}

export function snakeReducer(game: Game, action: Action): Game {
  switch (action.type) {
    case 'restart':
      return { ...initialSnake(), phase: 'running' };
    case 'toggle':
      if (game.phase === 'running') return { ...game, phase: 'paused', turns: [] };
      if (game.phase === 'ready' || game.phase === 'paused') return { ...game, phase: 'running' };
      return game;
    case 'pause':
      return game.phase === 'running' ? { ...game, phase: 'paused', turns: [] } : game;
    case 'turn': {
      if (game.phase !== 'running' && game.phase !== 'ready') return game;
      const last = game.turns.at(-1) ?? game.direction;
      if (action.direction === last) return { ...game, phase: 'running' };
      const current = offsets[last];
      const next = offsets[action.direction];
      if (game.turns.length === 2 || current.x * next.x + current.y * next.y < 0) return game;
      return { ...game, turns: [...game.turns, action.direction], phase: 'running' };
    }
    case 'tick': {
      if (game.phase !== 'running') return game;
      const direction = game.turns[0] ?? game.direction;
      const offset = offsets[direction];
      const head = { x: game.snake[0].x + offset.x, y: game.snake[0].y + offset.y };
      const eating = game.food !== null && sameCell(head, game.food);
      const body = eating ? game.snake : game.snake.slice(0, -1);
      if (head.x < 0 || head.y < 0 || head.x >= boardSize || head.y >= boardSize ||
          body.some(cell => sameCell(cell, head))) {
        return { ...game, phase: 'lost' };
      }
      const snake = [head, ...body];
      const moved = { ...game, snake, direction, turns: game.turns.slice(1) };
      if (!eating) return moved;
      const free = Array.from({ length: boardSize ** 2 }, (_, index) => ({
        x: index % boardSize, y: Math.floor(index / boardSize),
      })).filter(cell => !snake.some(segment => sameCell(segment, cell)));
      return free.length
        ? { ...moved, food: free[Math.floor(action.random * free.length)] }
        : { ...moved, food: null, phase: 'won' };
    }
  }
}
