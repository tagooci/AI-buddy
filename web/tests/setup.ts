import { cleanup } from '@testing-library/react';
import { afterEach, beforeEach, vi } from 'vitest';

beforeEach(() => {
  // Use jsdom's isolated storage even on Node versions with a global localStorage.
  vi.stubGlobal('localStorage', jsdom.window.localStorage);
});

afterEach(() => {
  cleanup();
  jsdom.window.localStorage.clear();
  vi.restoreAllMocks();
  vi.unstubAllGlobals();
  vi.useRealTimers();
});
