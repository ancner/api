import { afterEach, describe, expect, it, vi } from 'vitest';
import { ApiError, type ApiClient, type ApiRequest } from '@/lib/http';
import { z } from 'zod';
import { createSession } from './session';
import { uncertainWrite } from './feedback';
import {
  createBrowserCookieCoordinator,
  type CookieLockManager,
} from './cookie-coordination';

function deferred() {
  let release = () => {};
  const promise = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { promise, release };
}

function manager() {
  let queue: Promise<unknown> = Promise.resolve();
  const names: string[] = [];
  const locks: CookieLockManager = {
    request<T>(
      name: string,
      options: { signal: AbortSignal },
      operation: () => Promise<T>,
    ) {
      names.push(name);
      let acquired = false;
      const result = queue.then(async () => {
        if (options.signal.aborted)
          throw new DOMException('Cancelled', 'AbortError');
        acquired = true;
        return operation();
      });
      queue = result.catch(() => undefined);
      return new Promise<T>((resolve, reject) => {
        const abort = () => {
          if (!acquired) reject(new DOMException('Cancelled', 'AbortError'));
        };
        options.signal.addEventListener('abort', abort, { once: true });
        if (options.signal.aborted) abort();
        void result
          .then(resolve, reject)
          .finally(() => options.signal.removeEventListener('abort', abort));
      });
    },
  };
  return { locks, names };
}

describe('cross-window cookie coordination', () => {
  afterEach(() => vi.useRealTimers());

  it('shares one exclusive resource across distinct adapters until response work settles', async () => {
    const { locks, names } = manager();
    const first = createBrowserCookieCoordinator(locks, true);
    const second = createBrowserCookieCoordinator(locks, true);
    const gate = deferred();
    const events: string[] = [];
    const held = first.run(new AbortController().signal, async () => {
      events.push('old-response');
      await gate.promise;
      events.push('applied');
    });
    const next = second.run(new AbortController().signal, async () => {
      events.push('new-login');
    });
    await vi.waitFor(() => expect(events).toEqual(['old-response']));
    gate.release();
    await Promise.all([held, next]);
    expect(events).toEqual(['old-response', 'applied', 'new-login']);
    expect(names).toEqual(['api.auth.cookie.v1', 'api.auth.cookie.v1']);
  });

  it('bounds only waiting to ten seconds and never starts the expired operation', async () => {
    vi.useFakeTimers();
    const { locks } = manager();
    const coordinator = createBrowserCookieCoordinator(locks, true);
    const gate = deferred();
    const held = coordinator.run(
      new AbortController().signal,
      () => gate.promise,
    );
    const operation = vi.fn(async () => undefined);
    const waiting = coordinator
      .run(new AbortController().signal, operation)
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await waiting).toMatchObject({ code: 'AUTH_COORDINATION_PENDING' });
    expect(operation).not.toHaveBeenCalled();
    gate.release();
    await held;
    await coordinator.run(new AbortController().signal, async () => undefined);
    expect(operation).not.toHaveBeenCalled();
  });

  it('does not end acquired work when the waiting timer would expire', async () => {
    vi.useFakeTimers();
    const { locks } = manager();
    const gate = deferred();
    const started = vi.fn();
    const held = createBrowserCookieCoordinator(locks, true).run(
      new AbortController().signal,
      async () => {
        started();
        await gate.promise;
      },
    );
    await vi.advanceTimersByTimeAsync(0);
    expect(started).toHaveBeenCalledOnce();
    await vi.advanceTimersByTimeAsync(20_000);
    gate.release();
    await held;
  });

  it('cancels a waiting caller without executing it later or stealing the held lock', async () => {
    const { locks } = manager();
    const coordinator = createBrowserCookieCoordinator(locks, true);
    const gate = deferred();
    const held = coordinator.run(
      new AbortController().signal,
      () => gate.promise,
    );
    const controller = new AbortController();
    const operation = vi.fn(async () => undefined);
    const waiting = coordinator
      .run(controller.signal, operation)
      .catch((error: unknown) => error);
    controller.abort();
    expect(await waiting).toMatchObject({ code: 'REQUEST_CANCELLED' });
    gate.release();
    await held;
    await coordinator.run(new AbortController().signal, async () => undefined);
    expect(operation).not.toHaveBeenCalled();
  });

  it.each([false, true])(
    'fails closed without usable secure browser locks (secure=%s)',
    async (secure) => {
      const operation = vi.fn(async () => undefined);
      await expect(
        createBrowserCookieCoordinator(undefined, secure).run(
          new AbortController().signal,
          operation,
        ),
      ).rejects.toMatchObject({ code: 'AUTH_COORDINATION_UNAVAILABLE' });
      expect(operation).not.toHaveBeenCalled();
    },
  );

  it('keeps a real service failure intact and releases for subsequent operations', async () => {
    const { locks } = manager();
    const coordinator = createBrowserCookieCoordinator(locks, true);
    const failure = new ApiError(503, 'AUTH_UNAVAILABLE');
    await expect(
      coordinator.run(new AbortController().signal, async () => {
        throw failure;
      }),
    ).rejects.toBe(failure);
    await expect(
      coordinator.run(new AbortController().signal, async () => 7),
    ).resolves.toBe(7);
    expect(uncertainWrite(failure)).toBe(true);
    expect(uncertainWrite(new ApiError(0, 'AUTH_COORDINATION_PENDING'))).toBe(
      false,
    );
    expect(uncertainWrite(new ApiError(500, 'AUTH_COORDINATION_PENDING'))).toBe(
      true,
    );
  });

  it('refuses initialization and login before transport when coordination is unavailable', async () => {
    const transport = {
      context: vi.fn(),
      login: vi.fn(),
      refresh: vi.fn(),
      logout: vi.fn(),
    };
    const api = { request: vi.fn() };
    const clear = vi.fn();
    const session = createSession(
      transport,
      api,
      clear,
      createBrowserCookieCoordinator(undefined, false),
    );
    await expect(session.initialize()).rejects.toMatchObject({
      code: 'AUTH_COORDINATION_UNAVAILABLE',
    });
    expect(session.store.getState()).toMatchObject({
      status: 'unavailable',
      coordinationFailure: 'AUTH_COORDINATION_UNAVAILABLE',
    });
    await expect(session.login('fixture', 'password')).rejects.toMatchObject({
      code: 'AUTH_COORDINATION_UNAVAILABLE',
    });
    expect(transport.context).not.toHaveBeenCalled();
    expect(transport.login).not.toHaveBeenCalled();
    expect(transport.refresh).not.toHaveBeenCalled();
    expect(transport.logout).not.toHaveBeenCalled();
    expect(clear).toHaveBeenCalled();
  });
  it('keeps reads concurrent but stops a JWT-only Cookie mutation before HTTP on lock timeout', async () => {
    vi.useFakeTimers();
    const { locks } = manager();
    const coordinator = createBrowserCookieCoordinator(locks, true);
    const tokens = {
      access_token: 'jwt-fixture',
      token_type: 'Bearer' as const,
      expires_in: 600,
      must_change_password: false,
    };
    const transport = {
      context: vi
        .fn()
        .mockResolvedValue({ csrf_token: 'csrf-fixture', expires_in: 300 }),
      refresh: vi.fn().mockResolvedValue(tokens),
      logout: vi.fn().mockResolvedValue(undefined),
      login: vi
        .fn()
        .mockResolvedValue({ ...tokens, csrf_token: 'csrf-fixture' }),
    };
    const calls: ApiRequest<unknown>[] = [];
    const api: ApiClient = {
      async request(options) {
        calls.push(options);
        return options.schema.parse({});
      },
    };
    const clear = vi.fn();
    const session = createSession(transport, api, clear, coordinator);
    await session.initialize();
    await session.request({
      method: 'PUT',
      path: '/users/self/role',
      schema: z.object({}),
      cookieMutation: true,
    });
    expect(calls[0]?.csrfToken).toBeUndefined();
    expect(calls[0]?.accessToken).toBe('jwt-fixture');
    const gate = deferred();
    const held = coordinator.run(
      new AbortController().signal,
      () => gate.promise,
    );
    await vi.advanceTimersByTimeAsync(0);
    await session.request({ method: 'GET', path: '/me', schema: z.object({}) });
    const waiting = session
      .request({
        method: 'PUT',
        path: '/users/self/role',
        schema: z.object({}),
        cookieMutation: true,
      })
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await waiting).toMatchObject({ code: 'AUTH_COORDINATION_PENDING' });
    expect(calls).toHaveLength(2);
    expect(session.store.getState()).toMatchObject({
      status: 'unavailable',
      expiresAt: null,
      coordinationFailure: 'AUTH_COORDINATION_PENDING',
    });
    expect(clear).toHaveBeenCalled();
    gate.release();
    await held;
    await session.login('fixture', 'password-fixture');
    expect(session.store.getState().coordinationFailure).toBeUndefined();
    session.clear();
  });
});
