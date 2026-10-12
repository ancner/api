import { AxiosHeaders, type AxiosAdapter } from 'axios';
import { afterEach, describe, expect, it, vi } from 'vitest';
import { createApiClient } from '@/lib/http';
import { createAuthTransport, loginSchema, refreshSchema } from './contracts';
import { createSession } from './session';

afterEach(() => vi.useRealTimers());

describe('approved auth wire contracts', () => {
  it('requires login CSRF but accepts refresh without a new CSRF field', () => {
    const tokens = {
      access_token: 'jwt',
      token_type: 'Bearer',
      expires_in: 600,
      must_change_password: false,
    };
    expect(loginSchema.safeParse(tokens).success).toBe(false);
    expect(refreshSchema.safeParse(tokens).success).toBe(true);
    expect(
      refreshSchema.safeParse({ ...tokens, must_change_password: 'false' })
        .success,
    ).toBe(false);
  });

  it('restores using actual envelopes and does not attach JWT to Cookie actions', async () => {
    vi.useFakeTimers();
    const requests: string[] = [];
    const adapter: AxiosAdapter = async (config) => {
      requests.push(config.url ?? '');
      expect(config.headers.get('Authorization')).toBeUndefined();
      expect(JSON.parse(config.data as string)).toEqual({});
      let data: unknown;
      if (config.url === '/auth/context') {
        expect(config.headers.get('X-CSRF-Bootstrap')).toBe('1');
        data = { csrf_token: 'stable-csrf', expires_in: 300 };
      } else {
        expect(config.url).toBe('/auth/refresh');
        expect(config.headers.get('X-CSRF-Token')).toBe('stable-csrf');
        data = {
          access_token: 'jwt',
          token_type: 'Bearer',
          expires_in: 600,
          must_change_password: false,
        };
      }
      return {
        status: 200,
        statusText: 'OK',
        data: { code: 200, message: 'success', data },
        config,
        headers: new AxiosHeaders(),
      };
    };
    const api = createApiClient(adapter);
    const session = createSession(createAuthTransport(api), api, vi.fn(), {
      run: (_signal, operation) => operation(),
    });
    await session.initialize();
    await session.refresh();
    expect(requests).toEqual([
      '/auth/context',
      '/auth/refresh',
      '/auth/refresh',
    ]);
    expect(session.store.getState().status).toBe('authenticated');
    session.clear();
  });
});
