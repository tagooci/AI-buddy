import assert from 'node:assert/strict';
import test from 'node:test';
import { boardSize, initialSnake, snakeReducer } from '../src/snake.ts';

const tick = (game: ReturnType<typeof initialSnake>, random = 0) =>
  snakeReducer(game, { type: 'tick', random });

test('repeated direction does not swallow a turn, and two fast turns run on separate ticks', () => {
  let game = initialSnake();
  for (const direction of ['right', 'up', 'down', 'left', 'down'] as const) {
    game = snakeReducer(game, { type: 'turn', direction });
  }
  game = tick(game);
  assert.deepEqual(game.snake[0], { x: 5, y: 7 });
  game = tick(game);
  assert.deepEqual(game.snake[0], { x: 4, y: 7 });
  assert.equal(game.turns.length, 0);
});

test('pausing clears queued turns and ticks do not move a paused snake', () => {
  let game = snakeReducer(initialSnake(), { type: 'turn', direction: 'up' });
  game = snakeReducer(game, { type: 'pause' });
  assert.equal(game.phase, 'paused');
  assert.equal(tick(game), game);
  assert.deepEqual(tick(snakeReducer(game, { type: 'toggle' })).snake[0], { x: 6, y: 8 });
});

test('wall collision ends the game and restart resets it', () => {
  let game = snakeReducer(initialSnake(), { type: 'restart' });
  for (let i = 0; i < boardSize; i++) game = tick(game);
  assert.equal(game.phase, 'lost');
  assert.deepEqual(snakeReducer(game, { type: 'restart' }), { ...initialSnake(), phase: 'running' });
});

test('moving onto the tail is legal only if it moves out of the way', () => {
  const game = {
    ...initialSnake(),
    phase: 'running' as const,
    direction: 'down' as const,
    snake: [{ x: 2, y: 1 }, { x: 1, y: 1 }, { x: 1, y: 2 }, { x: 2, y: 2 }],
  };
  assert.deepEqual(tick(game).snake[0], { x: 2, y: 2 });
  const longer = { ...game, snake: [...game.snake, { x: 2, y: 3 }] };
  assert.equal(tick(longer).phase, 'lost');
});

test('food never spawns on the snake, and eating the last free cell wins', () => {
  let game = snakeReducer(initialSnake(), { type: 'toggle' });
  for (let i = 0; i < 5; i++) game = tick(game, 0.999);
  assert.equal(game.snake.length, 4);
  assert.ok(!game.snake.some(cell => cell.x === game.food?.x && cell.y === game.food?.y));

  const food = { x: 1, y: 0 };
  const filled = tick({
    ...game, food, snake: Array.from({ length: boardSize ** 2 }, (_, i) => ({
      x: i % boardSize, y: Math.floor(i / boardSize),
    })).filter(cell => cell.x !== food.x || cell.y !== food.y),
  });
  assert.equal(filled.phase, 'won');
  assert.equal(filled.food, null);
  assert.equal(filled.snake.length, boardSize ** 2);
});
