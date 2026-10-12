import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { z } from 'zod';
import { ApiError, type ApiClient, type ApiRequest } from '@/lib/http';
import type { AuthTransport, LoginTokens, Tokens } from './contracts';
import { createSession } from './session';

const tokens: Tokens = {
  access_token: 'jwt-fixture',
  token_type: 'Bearer',
  expires_in: 600,
  must_change_password: false,
};
const loginTokens: LoginTokens = { ...tokens, csrf_token: 'session-csrf' };

function deferred<T>() {
  let resolve!: (value: T) => void;
  let reject!: (reason: unknown) => void;
  const promise = new Promise<T>((yes, no) => {
    resolve = yes;
    reject = no;
  });
  return { promise, resolve, reject };
}

function fixture() {
  const transport = {
    context: vi.fn<AuthTransport['context']>().mockResolvedValue({
      csrf_token: 'context-csrf',
      expires_in: 300,
    }),
    login: vi.fn<AuthTransport['login']>().mockResolvedValue(loginTokens),
    refresh: vi.fn<AuthTransport['refresh']>().mockResolvedValue(tokens),
    logout: vi.fn<AuthTransport['logout']>().mockResolvedValue(undefined),
  };
  const request = vi.fn<(options: ApiRequest<unknown>) => Promise<unknown>>();
  const api: ApiClient = {
    async request(options) {
      return options.schema.parse(await request(options));
    },
  };
  const clearQueries = vi.fn();
  return {
    transport,
    request,
    clearQueries,
    session: createSession(transport, api, clearQueries, {
      run: (_signal, operation) => operation(),
    }),
  };
}

describe('memory session coordinator', () => {
  beforeEach(() => vi.useFakeTimers());
  afterEach(() => vi.useRealTimers());

  it('merges StrictMode-style initialization and uses stable context CSRF', async () => {
    const { session, transport } = fixture();
    const first = session.initialize();
    const second = session.initialize();
    expect(first).toBe(second);
    await first;
    expect(transport.context).toHaveBeenCalledTimes(1);
    expect(transport.refresh).toHaveBeenCalledExactlyOnceWith(
      'context-csrf',
      expect.any(AbortSignal),
    );
    expect(session.store.getState().status).toBe('authenticated');
    expect(JSON.stringify(session.store.getState())).not.toMatch(/jwt|csrf/);
  });

  it('recreates prelogin context after a rejected restoration, without looping', async () => {
    const { session, transport } = fixture();
    transport.context.mockRejectedValueOnce(new ApiError(401, 'AUTH_INVALID'));
    transport.refresh.mockRejectedValueOnce(new ApiError(401, 'AUTH_INVALID'));
    await session.initialize();
    expect(session.store.getState().status).toBe('anonymous');
    expect(transport.context).toHaveBeenCalledTimes(3);
    expect(transport.refresh).toHaveBeenCalledTimes(1);
  });

  it('gets a new one-use context for each explicit login attempt', async () => {
    const { session, transport } = fixture();
    transport.login.mockRejectedValueOnce(new ApiError(401, 'AUTH_INVALID'));
    await expect(session.login('fixture', 'wrong')).rejects.toMatchObject({
      status: 401,
    });
    await session.login('fixture', 'correct');
    expect(transport.context).toHaveBeenCalledTimes(4);
    expect(transport.login).toHaveBeenCalledTimes(2);
    expect(session.store.getState().status).toBe('authenticated');
  });

  it('does not submit a second login while the first is pending', async () => {
    const { session, transport } = fixture();
    const pending = deferred<LoginTokens>();
    transport.login.mockReturnValueOnce(pending.promise);
    const first = session.login('fixture', 'password');
    await expect(session.login('fixture', 'password')).rejects.toMatchObject({
      code: 'AUTH_OPERATION_PENDING',
    });
    pending.resolve(loginTokens);
    await first;
    expect(transport.login).toHaveBeenCalledTimes(1);
  });

  it('uses the temporary-session status without inventing permissions', async () => {
    const { session, transport } = fixture();
    transport.login.mockResolvedValueOnce({
      ...loginTokens,
      must_change_password: true,
    });
    await session.login('fixture', 'temporary');
    expect(session.store.getState().status).toBe('password_change_required');
  });

  it('merges concurrent refreshes and sends stable CSRF', async () => {
    const { session, transport } = fixture();
    await session.login('fixture', 'password');
    const pending = deferred<Tokens>();
    transport.refresh.mockReturnValueOnce(pending.promise);
    const first = session.refresh();
    const second = session.refresh();
    expect(first).toBe(second);
    pending.resolve(tokens);
    await Promise.all([first, second]);
    expect(transport.refresh).toHaveBeenCalledExactlyOnceWith(
      'session-csrf',
      expect.any(AbortSignal),
    );
  });

  it('clears an existing Cookie before explicit re-login and uses new prelogin CSRF', async () => {
    const { session, transport } = fixture();
    transport.context
      .mockResolvedValueOnce({ csrf_token: 'old-session', expires_in: 600 })
      .mockResolvedValueOnce({ csrf_token: 'new-prelogin', expires_in: 300 });
    await session.login('fixture', 'password');
    expect(transport.logout).toHaveBeenCalledExactlyOnceWith(
      'old-session',
      expect.any(AbortSignal),
    );
    expect(transport.login).toHaveBeenCalledExactlyOnceWith(
      'fixture',
      'password',
      'new-prelogin',
      expect.any(AbortSignal),
    );
  });

  it('accepts no old session but stops before login if cleanup is uncertain', async () => {
    const { session, transport } = fixture();
    transport.logout.mockRejectedValueOnce(new ApiError(401, 'AUTH_INVALID'));
    await session.login('fixture', 'password');
    transport.logout.mockRejectedValueOnce(
      new ApiError(0, 'NETWORK_UNAVAILABLE'),
    );
    await expect(session.login('fixture', 'password')).rejects.toMatchObject({
      code: 'NETWORK_UNAVAILABLE',
    });
    expect(transport.login).toHaveBeenCalledTimes(1);
    expect(session.store.getState().status).toBe('unavailable');
  });

  it('refreshes proactively once before expiration', async () => {
    const { session, transport } = fixture();
    await session.login('fixture', 'password');
    await vi.advanceTimersByTimeAsync(570_000);
    expect(transport.refresh).toHaveBeenCalledTimes(1);
    expect(session.store.getState().status).toBe('authenticated');
  });

  it.each([
    new ApiError(0, 'NETWORK_UNAVAILABLE'),
    new ApiError(503, 'AUTH_UNAVAILABLE'),
  ])(
    'does not retry an uncertain refresh or leave its JWT usable',
    async (error) => {
      const { session, transport, request, clearQueries } = fixture();
      await session.login('fixture', 'password');
      transport.refresh.mockRejectedValueOnce(error);
      await expect(session.refresh()).rejects.toBe(error);
      expect(session.store.getState().status).toBe('unavailable');
      await expect(
        session.request({ method: 'GET', path: '/me', schema: z.unknown() }),
      ).rejects.toMatchObject({ status: 401 });
      await vi.advanceTimersByTimeAsync(1_000_000);
      expect(transport.refresh).toHaveBeenCalledTimes(1);
      expect(request).not.toHaveBeenCalled();
      expect(clearQueries).toHaveBeenCalledTimes(2);
    },
  );

  it('discards a late refresh and waits before remote logout', async () => {
    const { session, transport } = fixture();
    await session.login('fixture', 'password');
    const pending = deferred<Tokens>();
    transport.refresh.mockReturnValueOnce(pending.promise);
    const refresh = session.refresh().catch((error: unknown) => error);
    await Promise.resolve();
    const logout = session.logout();
    expect(session.store.getState().status).toBe('anonymous');
    expect(transport.logout).toHaveBeenCalledTimes(1);
    pending.resolve({ ...tokens, access_token: 'late-jwt' });
    await expect(refresh).resolves.toMatchObject({ code: 'REQUEST_CANCELLED' });
    await logout;
    expect(transport.logout).toHaveBeenCalledTimes(2);
    expect(session.store.getState().status).toBe('anonymous');
  });

  it('does not restore a login completed after local cleanup', async () => {
    const { session, transport } = fixture();
    const pending = deferred<LoginTokens>();
    transport.login.mockReturnValueOnce(pending.promise);
    const login = session.login('fixture', 'password').catch((e: unknown) => e);
    await vi.waitFor(() => expect(transport.login).toHaveBeenCalledTimes(1));
    session.clear();
    pending.resolve(loginTokens);
    await expect(login).resolves.toMatchObject({ code: 'REQUEST_CANCELLED' });
    expect(session.store.getState().status).toBe('anonymous');
  });

  it('clears on API 401 without an interceptor refresh or request replay', async () => {
    const { session, transport, request } = fixture();
    await session.login('fixture', 'password');
    request.mockRejectedValueOnce(new ApiError(401, 'AUTH_INVALID'));
    await expect(
      session.request({ method: 'POST', path: '/users', schema: z.unknown() }),
    ).rejects.toMatchObject({ status: 401 });
    expect(session.store.getState().status).toBe('anonymous');
    expect(transport.refresh).not.toHaveBeenCalled();
    expect(request).toHaveBeenCalledTimes(1);
  });

  it('blocks late profile data from a previous identity', async () => {
    const { session, request } = fixture();
    await session.login('first', 'password');
    const pending = deferred<unknown>();
    request.mockReturnValueOnce(pending.promise);
    const result = session
      .request({ method: 'GET', path: '/me', schema: z.unknown() })
      .catch((error: unknown) => error);
    await session.login('second', 'password');
    pending.resolve({ id: 'first' });
    await expect(result).resolves.toMatchObject({ code: 'REQUEST_CANCELLED' });
    expect(session.store.getState().status).toBe('authenticated');
  });

  it('does not let a late 401 clear a newly authenticated identity', async () => {
    const { session, request } = fixture();
    await session.login('first', 'password');
    const pending = deferred<unknown>();
    request.mockReturnValueOnce(pending.promise);
    const result = session
      .request({ method: 'GET', path: '/me', schema: z.unknown() })
      .catch((error: unknown) => error);
    await session.login('second', 'password');
    pending.reject(new ApiError(401, 'AUTH_INVALID'));
    await result;
    expect(session.store.getState().status).toBe('authenticated');
  });

  it.each([
    new ApiError(503, 'AUTH_UNAVAILABLE'),
    new ApiError(403, 'AUTH_PASSWORD_CHANGE_REQUIRED'),
    new ApiError(0, 'NETWORK_UNAVAILABLE'),
  ])(
    'turns an old identity failure into cancellation before view recovery',
    async (failure) => {
      const { session, request } = fixture();
      await session.login('first', 'password');
      const pending = deferred<unknown>();
      request.mockReturnValueOnce(pending.promise);
      const result = session
        .request({
          method: 'PUT',
          path: '/users/fixture/role',
          schema: z.unknown(),
        })
        .catch((error: unknown) => error);
      await session.login('second', 'password');
      pending.reject(failure);
      await expect(result).resolves.toMatchObject({
        code: 'REQUEST_CANCELLED',
      });
      expect(session.store.getState().status).toBe('authenticated');
    },
  );

  it('does not pretend that failed server logout revoked the session', async () => {
    const { session, transport, request } = fixture();
    await session.login('fixture', 'password');
    transport.logout.mockRejectedValueOnce(
      new ApiError(503, 'AUTH_UNAVAILABLE'),
    );
    await expect(session.logout()).rejects.toMatchObject({ status: 503 });
    expect(session.store.getState().status).toBe('unavailable');
    await expect(
      session.request({ method: 'GET', path: '/me', schema: z.unknown() }),
    ).rejects.toMatchObject({ status: 401 });
    expect(request).not.toHaveBeenCalled();
  });

  it('sends JWT and only explicitly requested CSRF, combining cancellation', async () => {
    const { session, request } = fixture();
    await session.login('fixture', 'password');
    request.mockResolvedValue({});
    const signal = new AbortController();
    await session.request({
      method: 'PUT',
      path: '/me/password',
      cookie: true,
      signal: signal.signal,
      schema: z.unknown(),
    });
    expect(request.mock.calls[0]?.[0]).toMatchObject({
      accessToken: 'jwt-fixture',
      csrfToken: 'session-csrf',
    });
    signal.abort();
    expect(request.mock.calls[0]?.[0].signal?.aborted).toBe(true);
  });

  it('uses the new JWT for concurrent requests waiting on one refresh', async () => {
    const { session, transport, request } = fixture();
    await session.login('fixture', 'password');
    const pending = deferred<Tokens>();
    transport.refresh.mockReturnValueOnce(pending.promise);
    request.mockResolvedValue({});
    const refresh = session.refresh();
    const first = session.request({
      method: 'GET',
      path: '/me',
      schema: z.unknown(),
    });
    const second = session.request({
      method: 'GET',
      path: '/users',
      schema: z.unknown(),
    });
    expect(request).not.toHaveBeenCalled();
    pending.resolve({ ...tokens, access_token: 'new-jwt' });
    await Promise.all([refresh, first, second]);
    expect(transport.refresh).toHaveBeenCalledTimes(1);
    expect(request).toHaveBeenCalledTimes(2);
    expect(
      request.mock.calls.every(([call]) => call.accessToken === 'new-jwt'),
    ).toBe(true);
  });

  it('waits for Cookie writes before starting a refresh', async () => {
    const { session, transport, request } = fixture();
    await session.login('fixture', 'password');
    const pending = deferred<unknown>();
    request.mockReturnValueOnce(pending.promise);
    const writing = session.request({
      method: 'POST',
      path: '/auth/reauthenticate',
      cookie: true,
      schema: z.unknown(),
    });
    await Promise.resolve();
    const refreshing = session.refresh();
    await Promise.resolve();
    expect(transport.refresh).not.toHaveBeenCalled();
    pending.resolve({});
    await Promise.all([writing, refreshing]);
    expect(transport.refresh).toHaveBeenCalledTimes(1);
  });

  it('rejects canceled callers before refresh or transport work', async () => {
    const { session, transport, request } = fixture();
    await session.login('fixture', 'password');
    const cancel = new AbortController();
    cancel.abort();
    await expect(
      session.request({
        method: 'GET',
        path: '/me',
        schema: z.unknown(),
        signal: cancel.signal,
      }),
    ).rejects.toMatchObject({ code: 'REQUEST_CANCELLED' });
    expect(transport.refresh).not.toHaveBeenCalled();
    expect(request).not.toHaveBeenCalled();
  });

  it('respects server-required password change without replaying the rejected write', async () => {
    const { session, request, clearQueries } = fixture();
    await session.login('fixture', 'password');
    request.mockRejectedValueOnce(
      new ApiError(403, 'AUTH_PASSWORD_CHANGE_REQUIRED'),
    );
    await expect(
      session.request({
        method: 'POST',
        path: '/users',
        schema: z.unknown(),
      }),
    ).rejects.toMatchObject({ code: 'AUTH_PASSWORD_CHANGE_REQUIRED' });
    expect(session.store.getState().status).toBe('password_change_required');
    expect(clearQueries).toHaveBeenCalledTimes(2);
    expect(request).toHaveBeenCalledTimes(1);
  });
});
