// @vitest-environment jsdom
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';
import { z } from 'zod';
import { ApiError, type ApiClient } from '@/lib/http';
import { createSharedSession } from './shared-session';
import {
  createSharedCoordinator,
  type SharedRecord,
  type SharedStorage,
} from './shared-storage';
import { secureUuid } from '@/lib/uuid';

function fixture() {
  let record: SharedRecord = {
    version: 1,
    installation_id: secureUuid(),
    origin: 'http://api.test',
    generation: secureUuid(),
    revision: 0,
    phase: 'signed_out',
  };
  const storage: SharedStorage = {
    async read() {
      return structuredClone(record);
    },
    async update(change) {
      record = change(structuredClone(record));
      return structuredClone(record);
    },
    signedOut(value) {
      return {
        version: 1,
        installation_id: value.installation_id,
        origin: value.origin,
        generation: secureUuid(),
        revision: 0,
        phase: 'signed_out',
      };
    },
  };
  let serial = 0;
  let current = '';
  const consumed = new Set<string>();
  const calls: string[] = [];
  const api: ApiClient = {
    async request(request) {
      calls.push(request.path);
      let data: unknown = {};
      if (request.path === '/auth/context')
        data = {
          transport: 'shared',
          prelogin_token: 'p'.repeat(43),
          csrf_token: 'c'.repeat(43),
          expires_in: 300,
        };
      if (request.path === '/auth/login' || request.path === '/auth/refresh') {
        if (request.path === '/auth/refresh') {
          if (
            !request.refreshToken ||
            request.refreshToken !== current ||
            consumed.has(request.refreshToken)
          )
            throw new ApiError(401, 'AUTH_INVALID');
          consumed.add(request.refreshToken);
        }
        serial += 1;
        current = `rfr1.${secureUuid()}.${'a'.repeat(43)}`;
        data = {
          access_token: `private-access-${serial}`,
          token_type: 'Bearer',
          expires_in: 600,
          must_change_password: false,
          transport: 'shared',
          refresh_token: current,
          refresh_expires_at: new Date(Date.now() + 3600_000).toISOString(),
          ...(request.path === '/auth/login'
            ? { csrf_token: 'c'.repeat(43) }
            : {}),
        };
      }
      if (request.path === '/me') data = { id: 'synthetic' };
      return request.schema.parse(data);
    },
  };
  return { api, storage, calls, consumed };
}

beforeEach(() => {
  vi.useFakeTimers();
  vi.stubGlobal('BroadcastChannel', undefined);
});
afterEach(() => {
  window.dispatchEvent(new Event('pagehide'));
  vi.clearAllTimers();
  vi.useRealTimers();
  vi.unstubAllGlobals();
});

describe('HTTP shared session coordination', () => {
  it('does not silently restore the same browser login after shared logout storage fails', async () => {
    const f = fixture();
    let blocked = false;
    const storage: SharedStorage = {
      ...f.storage,
      async update(change) {
        if (blocked) throw new ApiError(0, 'AUTH_STORAGE_UNAVAILABLE');
        return f.storage.update(change);
      },
    };
    const a = createSharedSession(f.api, vi.fn(), storage);
    await a.initialize();
    await a.login('synthetic', 'synthetic-password');
    blocked = true;
    await expect(a.logout()).rejects.toMatchObject({
      code: 'AUTH_STORAGE_UNAVAILABLE',
    });
    expect(a.store.getState()).toMatchObject({
      status: 'anonymous',
      coordinationFailure: 'AUTH_SHARED_LOGOUT_INCOMPLETE',
    });
    blocked = false;
    const attempts = f.calls.length;
    await vi.advanceTimersByTimeAsync(2000);
    expect(f.calls.length).toBe(attempts);
    expect(a.store.getState().status).toBe('anonymous');
    // The failure must not claim that other pages or the server were logged out.
    expect((await f.storage.read()).phase).toBe('ready');
  });

  it('discards an old business response without clearing a newer explicit login', async () => {
    const f = fixture();
    let finish: ((value: unknown) => void) | undefined;
    const result = new Promise<unknown>((resolve) => {
      finish = resolve;
    });
    const api: ApiClient = {
      async request(request) {
        return request.path === '/me'
          ? request.schema.parse(await result)
          : f.api.request(request);
      },
    };
    const a = createSharedSession(api, vi.fn(), f.storage);
    await a.initialize();
    await a.login('synthetic', 'synthetic-password');
    const pending = a
      .request({
        method: 'GET',
        path: '/me',
        schema: z.object({ id: z.string() }),
      })
      .catch((error: unknown) => error);
    await vi.advanceTimersByTimeAsync(0);
    a.clear();
    await a.login('synthetic', 'synthetic-password');
    const generation = (await f.storage.read()).generation;
    finish?.({ id: 'old-private-result' });
    expect(await pending).toMatchObject({ code: 'REQUEST_CANCELLED' });
    expect(a.store.getState().status).toBe('authenticated');
    expect((await f.storage.read()).generation).toBe(generation);
  });

  it('preserves the original forced password change response behavior', async () => {
    const f = fixture();
    const api: ApiClient = {
      async request(request) {
        if (request.path === '/me')
          throw new ApiError(403, 'AUTH_PASSWORD_CHANGE_REQUIRED');
        return f.api.request(request);
      },
    };
    const a = createSharedSession(api, vi.fn(), f.storage);
    await a.initialize();
    await a.login('synthetic', 'synthetic-password');
    await expect(
      a.request({ method: 'GET', path: '/me', schema: z.object({}) }),
    ).rejects.toMatchObject({ code: 'AUTH_PASSWORD_CHANGE_REQUIRED' });
    expect(a.store.getState().status).toBe('password_change_required');
  });

  it('restores multiple pages serially without password replay or stale refresh reuse', async () => {
    const f = fixture();
    const a = createSharedSession(f.api, vi.fn(), f.storage);
    await a.initialize();
    await a.login('synthetic', 'synthetic-password');
    const generation = (await f.storage.read()).generation;
    const b = createSharedSession(f.api, vi.fn(), f.storage);
    const c = createSharedSession(f.api, vi.fn(), f.storage);
    const pending = Promise.all([b.initialize(), c.initialize()]);
    await vi.advanceTimersByTimeAsync(250);
    await pending;
    expect([a, b, c].map((s) => s.store.getState().status)).toEqual([
      'authenticated',
      'authenticated',
      'authenticated',
    ]);
    expect(f.calls.filter((p) => p === '/auth/login')).toHaveLength(1);
    expect(f.consumed.size).toBe(2);
    expect((await f.storage.read()).generation).toBe(generation);
    expect(JSON.stringify(await f.storage.read())).not.toContain(
      'private-access',
    );
    await a.logout();
    expect((await f.storage.read()).phase).toBe('signed_out');
    await expect(
      b.request({
        method: 'GET',
        path: '/me',
        schema: z.object({ id: z.string() }),
      }),
    ).rejects.toMatchObject({ code: 'REQUEST_CANCELLED' });
    expect(b.store.getState().status).toBe('anonymous');
  });

  it('does not steal an unknown operation or publish an old response after explicit recovery', async () => {
    const f = fixture();
    const first = createSharedCoordinator(f.storage);
    const next = createSharedCoordinator(f.storage);
    const signal = new AbortController().signal;
    const lease = await first.take('login', signal);
    expect(lease.phase).toBe('working');
    const waiting = next.take('restore', signal).catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await waiting).toMatchObject({ code: 'AUTH_RECOVERY_UNKNOWN' });
    expect((await f.storage.read()).generation).toBe(lease.generation);
    const recovery = next.take('login', signal);
    await vi.advanceTimersByTimeAsync(10_000);
    const replacement = await recovery;
    expect(replacement.generation).not.toBe(lease.generation);
    if (lease.phase !== 'working') throw new Error('fixture');
    await expect(first.publish(lease)).rejects.toMatchObject({
      code: 'REQUEST_CANCELLED',
    });
    expect((await f.storage.read()).generation).toBe(replacement.generation);
  });

  it('retains unknown consumption and never restores the old secret after a lost response', async () => {
    const f = fixture();
    const a = createSharedSession(f.api, vi.fn(), f.storage);
    await a.initialize();
    await a.login('synthetic', 'synthetic-password');
    const failing: ApiClient = {
      async request() {
        throw new ApiError(0, 'NETWORK_UNAVAILABLE');
      },
    };
    const b = createSharedSession(failing, vi.fn(), f.storage);
    await expect(b.initialize()).rejects.toMatchObject({
      code: 'NETWORK_UNAVAILABLE',
    });
    expect((await f.storage.read()).phase).toBe('working');
    const attempts = f.calls.length;
    const c = createSharedSession(f.api, vi.fn(), f.storage);
    const pending = c.initialize().catch((e: unknown) => e);
    await vi.advanceTimersByTimeAsync(10_000);
    expect(await pending).toMatchObject({ code: 'AUTH_RECOVERY_UNKNOWN' });
    expect(f.calls.length).toBe(attempts);
    const oldGeneration = (await f.storage.read()).generation;
    const recovered = c.login('synthetic', 'synthetic-password');
    await vi.advanceTimersByTimeAsync(5000);
    expect(f.calls.length).toBe(attempts);
    expect(c.store.getState().status).toBe('initializing');
    await vi.advanceTimersByTimeAsync(5000);
    await recovered;
    expect(c.store.getState().status).toBe('authenticated');
    expect((await f.storage.read()).generation).not.toBe(oldGeneration);
    expect(f.calls.filter((path) => path === '/auth/login')).toHaveLength(2);
  });
});
