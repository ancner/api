import { createStore } from 'zustand/vanilla';
import { z } from 'zod';
import { ApiError, type ApiClient, type ApiRequest } from '@/lib/http';
import { loginSchema, refreshSchema } from './contracts';
import type { SessionView } from './session';
import {
  createSharedStorage,
  createSharedCoordinator,
  sharedSecrets,
  type SharedRecord,
  type SharedLease,
  type SharedSecrets,
  type SharedStorage,
} from './shared-storage';

const tokensSchema = refreshSchema.extend({
  transport: z.literal('shared'),
  refresh_token: sharedSecrets.shape.refresh_token,
  refresh_expires_at: sharedSecrets.shape.refresh_expires_at,
});
const signedInSchema = tokensSchema.extend({
  csrf_token: loginSchema.shape.csrf_token,
});
const contextSchema = z.object({
  transport: z.literal('shared'),
  prelogin_token: z.string().regex(/^[A-Za-z0-9_-]{43}$/),
  csrf_token: sharedSecrets.shape.csrf_token,
  expires_in: z.number().int().positive().max(300),
});
type SharedRequest<T> = Omit<
  ApiRequest<T>,
  'accessToken' | 'csrfToken' | 'bootstrap'
> & {
  cookie?: boolean;
  cookieMutation?: boolean;
};

export function createSharedSession(
  api: ApiClient,
  clearQueries: () => void,
  storage: SharedStorage,
) {
  const store = createStore<SessionView>(() => ({
    status: 'initializing',
    expiresAt: null,
  }));
  const coordinator = createSharedCoordinator(storage);
  let epoch = 0;
  let access: string | undefined;
  let generation: string | undefined;
  let suppressedGeneration: string | undefined;
  let controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let refreshPending: Promise<void> | undefined;
  let initializePending: Promise<void> | undefined;
  let closing: Promise<void> | undefined;
  let loginPending = false;
  let disposed = false;
  let syncing = false;
  let channel: BroadcastChannel | undefined;
  try {
    channel = new BroadcastChannel('api.auth.http.shared.v1');
  } catch {
    /* Polling remains authoritative. */
  }
  const notify = () => {
    try {
      channel?.postMessage({ type: 'changed' });
    } catch {
      /* Read back instead. */
    }
  };
  function invalidate(status: SessionView['status'], code?: string) {
    epoch += 1;
    access = undefined;
    generation = undefined;
    controller.abort();
    controller = new AbortController();
    clearTimeout(timer);
    store.setState(
      {
        status,
        expiresAt: null,
        ...(code ? { coordinationFailure: code } : {}),
      },
      true,
    );
    clearQueries();
  }
  async function current(expected: string) {
    const value = await storage.read();
    if (generation && generation !== expected)
      throw new ApiError(0, 'REQUEST_CANCELLED');
    if (value.generation !== expected || value.phase === 'signed_out') {
      invalidate('anonymous');
      throw new ApiError(0, 'REQUEST_CANCELLED');
    }
    return value;
  }
  async function markFailed(
    error: unknown,
    lease: SharedLease | undefined,
    version: number,
  ) {
    if (
      lease &&
      error instanceof ApiError &&
      [401, 403].includes(error.status)
    ) {
      try {
        await coordinator.publish(lease);
        notify();
      } catch {
        /* A newer generation wins. */
      }
    }
    if (version !== epoch) return;
    invalidate(
      error instanceof ApiError && [401, 403].includes(error.status)
        ? 'anonymous'
        : 'unavailable',
      error instanceof ApiError ? error.code : 'AUTH_STORAGE_UNAVAILABLE',
    );
  }
  function accept(tokens: z.infer<typeof tokensSchema>, record: SharedRecord) {
    generation = record.generation;
    access = tokens.access_token;
    store.setState(
      {
        status: tokens.must_change_password
          ? 'password_change_required'
          : 'authenticated',
        expiresAt: Date.now() + tokens.expires_in * 1000,
      },
      true,
    );
    clearTimeout(timer);
    timer = setTimeout(
      () => {
        void refresh().catch(() => undefined);
      },
      Math.max(1000, tokens.expires_in * 1000 - 30_000),
    );
  }
  function credentials(lease: SharedLease): SharedSecrets {
    if (!('refresh_token' in lease)) throw new ApiError(401, 'AUTH_INVALID');
    return {
      refresh_token: lease.refresh_token,
      csrf_token: lease.csrf_token,
      refresh_expires_at: lease.refresh_expires_at,
    };
  }
  async function restore(expected?: string) {
    const version = epoch;
    let lease: SharedLease | undefined;
    try {
      const taken = await coordinator.take(
        'restore',
        controller.signal,
        expected,
      );
      if (taken.phase !== 'working') {
        invalidate('anonymous');
        return;
      }
      if (version !== epoch) throw new ApiError(0, 'REQUEST_CANCELLED');
      lease = taken;
      const secret = credentials(lease);
      const tokens = await api.request({
        method: 'POST',
        path: '/auth/refresh',
        body: {},
        schema: tokensSchema,
        sessionTransport: 'shared',
        refreshToken: secret.refresh_token,
        csrfToken: secret.csrf_token,
        signal: controller.signal,
      });
      const ready = await coordinator.publish(
        lease,
        sharedSecrets.parse({ ...tokens, csrf_token: secret.csrf_token }),
      );
      await current(ready.generation);
      if (version !== epoch) throw new ApiError(0, 'REQUEST_CANCELLED');
      accept(tokens, ready);
      notify();
    } catch (error) {
      await markFailed(error, lease, version);
      throw error;
    }
  }
  function refresh(): Promise<void> {
    if (!refreshPending)
      refreshPending = restore(generation).finally(() => {
        refreshPending = undefined;
      });
    return refreshPending;
  }
  function initialize() {
    if (!initializePending) initializePending = refresh();
    return initializePending;
  }
  async function login(username: string, password: string) {
    if (loginPending || closing || refreshPending)
      throw new ApiError(0, 'AUTH_OPERATION_PENDING');
    loginPending = true;
    suppressedGeneration = undefined;
    invalidate('initializing');
    const version = epoch;
    let lease: SharedLease | undefined;
    try {
      const taken = await coordinator.take('login', controller.signal);
      if (taken.phase === 'ready') {
        await restore(taken.generation);
        return;
      }
      if (taken.phase !== 'working')
        throw new ApiError(0, 'AUTH_RECOVERY_UNKNOWN');
      if (version !== epoch) throw new ApiError(0, 'REQUEST_CANCELLED');
      lease = taken;
      const context = await api.request({
        method: 'POST',
        path: '/auth/context',
        body: {},
        schema: contextSchema,
        sessionTransport: 'shared',
        bootstrap: true,
        signal: controller.signal,
      });
      if (version !== epoch) throw new ApiError(0, 'REQUEST_CANCELLED');
      const tokens = await api.request({
        method: 'POST',
        path: '/auth/login',
        body: { username, password },
        schema: signedInSchema,
        sessionTransport: 'shared',
        preloginToken: context.prelogin_token,
        csrfToken: context.csrf_token,
        signal: controller.signal,
      });
      const ready = await coordinator.publish(
        lease,
        sharedSecrets.parse(tokens),
      );
      await current(ready.generation);
      if (version !== epoch) throw new ApiError(0, 'REQUEST_CANCELLED');
      accept(tokens, ready);
      notify();
    } catch (error) {
      await markFailed(error, lease, version);
      throw error;
    } finally {
      loginPending = false;
    }
  }
  async function end() {
    const expected = generation;
    suppressedGeneration = expected;
    let captured: SharedSecrets | undefined;
    const deadline = Date.now() + 10_000;
    while (true) {
      let waited = false;
      await storage.update((value) => {
        if (expected && value.generation !== expected) return value;
        if (value.phase === 'working' && Date.now() < deadline) {
          waited = true;
          return value;
        }
        if (value.phase === 'ready') captured = value;
        return storage.signedOut(value);
      });
      if (!waited) break;
      await new Promise<void>((resolve) => setTimeout(resolve, 250));
    }
    invalidate('anonymous');
    notify();
    if (!captured) throw new ApiError(0, 'AUTH_LOGOUT_UNKNOWN');
    try {
      await api.request({
        method: 'POST',
        path: '/auth/logout',
        body: {},
        schema: z.object({}),
        sessionTransport: 'shared',
        refreshToken: captured.refresh_token,
        csrfToken: captured.csrf_token,
      });
    } catch {
      throw new ApiError(0, 'AUTH_LOGOUT_UNKNOWN');
    }
  }
  function logout() {
    if (!closing)
      closing = end()
        .catch((error: unknown) => {
          invalidate(
            'anonymous',
            error instanceof ApiError && error.code === 'AUTH_LOGOUT_UNKNOWN'
              ? error.code
              : 'AUTH_SHARED_LOGOUT_INCOMPLETE',
          );
          throw error;
        })
        .finally(() => {
          closing = undefined;
        });
    return closing;
  }
  async function request<T>(options: SharedRequest<T>): Promise<T> {
    if (options.signal?.aborted) throw new ApiError(0, 'REQUEST_CANCELLED');
    if (!generation || !access) throw new ApiError(401, 'AUTH_INVALID');
    const expected = generation;
    const version = epoch;
    await current(expected);
    if (
      refreshPending ||
      (store.getState().expiresAt ?? 0) - Date.now() <= 30_000
    )
      await refresh();
    await current(expected);
    const { cookie, cookieMutation, signal, ...operation } = options;
    let lease: SharedLease | undefined;
    try {
      if (cookie || cookieMutation) {
        const kind =
          options.path === '/me/password'
            ? 'password'
            : options.method === 'DELETE'
              ? 'revoke_self'
              : 'reauth';
        const taken = await coordinator.take(kind, controller.signal, expected);
        if (taken.phase !== 'working') throw new ApiError(401, 'AUTH_INVALID');
        lease = taken;
      }
      await current(expected);
      if (version !== epoch) throw new ApiError(0, 'REQUEST_CANCELLED');
      const result = await api.request({
        ...operation,
        accessToken: access,
        ...(cookie && lease
          ? {
              sessionTransport: 'shared' as const,
              refreshToken: credentials(lease).refresh_token,
              csrfToken: credentials(lease).csrf_token,
            }
          : {}),
        signal: signal
          ? AbortSignal.any([signal, controller.signal])
          : controller.signal,
      });
      if (version !== epoch) throw new ApiError(0, 'REQUEST_CANCELLED');
      await current(expected);
      if (version !== epoch) throw new ApiError(0, 'REQUEST_CANCELLED');
      if (lease) {
        const ended =
          lease.operation_kind === 'password' ||
          lease.operation_kind === 'revoke_self';
        await coordinator.publish(
          lease,
          ended ? undefined : credentials(lease),
        );
        if (ended) invalidate('anonymous');
        notify();
      }
      return result;
    } catch (error) {
      if (version !== epoch) throw new ApiError(0, 'REQUEST_CANCELLED');
      await current(expected);
      if (lease) await markFailed(error, lease, version);
      else if (error instanceof ApiError && error.status === 401) {
        await storage.update((value) =>
          value.generation === expected ? storage.signedOut(value) : value,
        );
        invalidate('anonymous');
        notify();
      }
      if (
        error instanceof ApiError &&
        error.code === 'AUTH_PASSWORD_CHANGE_REQUIRED'
      ) {
        store.setState({ status: 'password_change_required' });
        clearQueries();
      }
      throw error;
    }
  }
  async function synchronize() {
    if (disposed || syncing || loginPending || refreshPending || closing)
      return;
    syncing = true;
    try {
      const value = await storage.read();
      if (generation && value.generation !== generation)
        invalidate('anonymous');
      if (
        !generation &&
        value.phase === 'ready' &&
        value.generation !== suppressedGeneration
      )
        await refresh();
    } catch {
      invalidate('unavailable', 'AUTH_STORAGE_UNAVAILABLE');
    } finally {
      syncing = false;
    }
  }
  let interval = setInterval(() => {
    if (document.visibilityState === 'visible') void synchronize();
  }, 1000);
  if (channel)
    channel.onmessage = () => {
      void synchronize();
    };
  const visibility = () => {
    if (document.visibilityState === 'visible') void synchronize();
  };
  document.addEventListener('visibilitychange', visibility);
  window.addEventListener('pagehide', () => {
    disposed = true;
    clearInterval(interval);
    invalidate('initializing');
    channel?.close();
  });
  window.addEventListener('pageshow', (event) => {
    if (event.persisted) {
      disposed = false;
      interval = setInterval(() => {
        if (document.visibilityState === 'visible') void synchronize();
      }, 1000);
      void synchronize();
    }
  });
  function clear() {
    const expected = generation;
    suppressedGeneration = expected;
    invalidate('anonymous');
    if (expected)
      void storage
        .update((value) =>
          value.generation === expected ? storage.signedOut(value) : value,
        )
        .then(notify)
        .catch(() => undefined);
  }
  return { store, initialize, refresh, login, logout, request, clear };
}

export function browserSharedSession(
  api: ApiClient,
  clear: () => void,
  installation: string,
) {
  return createSharedSession(
    api,
    clear,
    createSharedStorage(installation, location.origin),
  );
}
