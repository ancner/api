// @vitest-environment jsdom
import { describe, expect, it } from 'vitest';
import { createApplicationSession } from './session';

describe('browser session composition', () => {
  it('has no persistent credentials and explicitly disables implicit retries', () => {
    const localBefore = localStorage.length;
    const sessionBefore = sessionStorage.length;
    const { session, queries } = createApplicationSession();
    queries.setQueryData(['me'], { id: 'old-user' });
    session.clear();
    expect(queries.getQueryData(['me'])).toBeUndefined();
    expect(queries.getDefaultOptions()).toMatchObject({
      queries: {
        retry: false,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
      },
      mutations: { retry: false },
    });
    expect(localStorage.length).toBe(localBefore);
    expect(sessionStorage.length).toBe(sessionBefore);
    expect(session.store.getState()).toEqual({
      status: 'anonymous',
      expiresAt: null,
    });
  });
});
