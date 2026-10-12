import { createStore } from 'zustand/vanilla';
import { ApiError, type ApiClient, type ApiRequest } from '@/lib/http';
import type { AuthTransport, Tokens } from './contracts';
import {
  createBrowserCookieCoordinator,
  isCoordinationFailure,
  type CookieCoordinator,
} from './cookie-coordination';

type Status =
  | 'initializing'
  | 'anonymous'
  | 'authenticated'
  | 'password_change_required'
  | 'unavailable';
export interface SessionView {
  status: Status;
  expiresAt: number | null;
  coordinationFailure?: string;
}

export function createSession(
  transport: AuthTransport,
  api: ApiClient,
  clearQueries: () => void,
  coordination: CookieCoordinator = createBrowserCookieCoordinator(),
) {
  const store = createStore<SessionView>(() => ({
    status: 'initializing',
    expiresAt: null,
  }));
  let generation = 0;
  let accessToken: string | undefined;
  let csrfToken: string | undefined;
  let controller = new AbortController();
  let timer: ReturnType<typeof setTimeout> | undefined;
  let initialization: Promise<void> | undefined;
  let refreshing: Promise<void> | undefined;
  let closing: Promise<void> | undefined;
  let loginPending = false;
  // Cookie-changing operations must finish in order, even after local invalidation.
  let cookieQueue: Promise<unknown> = Promise.resolve();

  function exclusive<T>(
    operation: () => Promise<T>,
    signal = controller.signal,
  ): Promise<T> {
    const result = cookieQueue.then(() => coordination.run(signal, operation));
    cookieQueue = result.catch(() => undefined);
    return result;
  }

  function invalidate(status: Status, coordinationFailure?: string) {
    generation += 1;
    controller.abort();
    controller = new AbortController();
    clearTimeout(timer);
    accessToken = undefined;
    csrfToken = undefined;
    store.setState(
      {
        status,
        expiresAt: null,
        ...(coordinationFailure ? { coordinationFailure } : {}),
      },
      true,
    );
    clearQueries();
  }

  function assertCurrent(version: number) {
    if (version !== generation) throw new ApiError(0, 'REQUEST_CANCELLED');
  }

  function fail(error: unknown, version: number) {
    if (version === generation) {
      invalidate(
        error instanceof ApiError && error.status === 401
          ? 'anonymous'
          : 'unavailable',
        isCoordinationFailure(error) ? error.code : undefined,
      );
    }
  }

  function accept(tokens: Tokens, csrf: string, version: number) {
    assertCurrent(version);
    accessToken = tokens.access_token;
    csrfToken = csrf;
    const expiresAt = Date.now() + tokens.expires_in * 1000;
    store.setState(
      {
        status: tokens.must_change_password
          ? 'password_change_required'
          : 'authenticated',
        expiresAt,
      },
      true,
    );
    clearTimeout(timer);
    timer = setTimeout(
      () => {
        // Failure already clears identity; it must never become an unhandled rejection.
        void refresh().catch(() => undefined);
      },
      Math.max(1000, tokens.expires_in * 1000 - 30_000),
    );
  }

  async function context(version: number) {
    const signal = controller.signal;
    try {
      const value = await transport.context(signal);
      assertCurrent(version);
      return value;
    } catch (error: unknown) {
      assertCurrent(version);
      if (!(error instanceof ApiError) || error.status !== 401) throw error;
      // The first rejection clears an invalid Cookie. One fresh bootstrap is bounded.
      const value = await transport.context(signal);
      assertCurrent(version);
      return value;
    }
  }

  function initialize(): Promise<void> {
    if (initialization) return initialization;
    const version = generation;
    initialization = exclusive(async () => {
      assertCurrent(version);
      try {
        const value = await context(version);
        try {
          const tokens = await transport.refresh(
            value.csrf_token,
            controller.signal,
          );
          accept(tokens, value.csrf_token, version);
        } catch (error: unknown) {
          assertCurrent(version);
          if (!(error instanceof ApiError) || error.status !== 401) throw error;
          // No usable session: recreate prelogin context, never retry refresh.
          const prelogin = await context(version);
          csrfToken = prelogin.csrf_token;
          store.setState({ status: 'anonymous', expiresAt: null }, true);
        }
      } catch (error: unknown) {
        fail(error, version);
        throw error;
      }
    }).catch((error: unknown) => {
      fail(error, version);
      throw error;
    });
    return initialization;
  }

  function refresh(): Promise<void> {
    if (refreshing) return refreshing;
    if (!accessToken || !csrfToken || closing || loginPending) {
      return Promise.reject(new ApiError(401, 'AUTH_INVALID'));
    }
    const version = generation;
    const csrf = csrfToken;
    refreshing = exclusive(async () => {
      assertCurrent(version);
      try {
        const tokens = await transport.refresh(csrf, controller.signal);
        accept(tokens, csrf, version);
      } catch (error: unknown) {
        fail(error, version);
        throw error;
      }
    })
      .catch((error: unknown) => {
        fail(error, version);
        throw error;
      })
      .finally(() => {
        refreshing = undefined;
      });
    return refreshing;
  }

  async function login(username: string, password: string): Promise<void> {
    if (loginPending || closing || refreshing) {
      throw new ApiError(0, 'AUTH_OPERATION_PENDING');
    }
    loginPending = true;
    invalidate('initializing');
    const version = generation;
    try {
      await exclusive(async () => {
        assertCurrent(version);
        // context may describe an old session rather than a prelogin Cookie.
        // An explicit login must first recover uncertain refresh/account switches.
        const previous = await context(version);
        try {
          await transport.logout(previous.csrf_token, controller.signal);
        } catch (error: unknown) {
          assertCurrent(version);
          if (!(error instanceof ApiError) || error.status !== 401) throw error;
        }
        assertCurrent(version);
        // Only after old Cookie actions settle can a new prelogin be obtained.
        const value = await context(version);
        const tokens = await transport.login(
          username,
          password,
          value.csrf_token,
          controller.signal,
        );
        accept(tokens, tokens.csrf_token, version);
      });
    } catch (error: unknown) {
      fail(error, version);
      throw error;
    } finally {
      loginPending = false;
    }
  }

  function logout(): Promise<void> {
    if (closing) return closing;
    invalidate('anonymous');
    const version = generation;
    closing = exclusive(async () => {
      assertCurrent(version);
      try {
        // Bootstrap after pending Cookie operations have settled, then revoke it.
        const value = await context(version);
        await transport.logout(value.csrf_token, controller.signal);
        assertCurrent(version);
      } catch (error: unknown) {
        if (error instanceof ApiError && error.status === 401) return;
        fail(error, version);
        throw error;
      }
    })
      .catch((error: unknown) => {
        fail(error, version);
        throw error;
      })
      .finally(() => {
        closing = undefined;
      });
    return closing;
  }

  async function request<T>(
    options: Omit<ApiRequest<T>, 'accessToken' | 'csrfToken' | 'bootstrap'> & {
      cookie?: boolean;
      cookieMutation?: boolean;
    },
  ): Promise<T> {
    const version = generation;
    if (options.signal?.aborted) throw new ApiError(0, 'REQUEST_CANCELLED');
    if (!accessToken) throw new ApiError(401, 'AUTH_INVALID');
    const expiresAt = store.getState().expiresAt;
    if (
      refreshing ||
      (expiresAt !== null && expiresAt - Date.now() <= 30_000)
    ) {
      await refresh();
    }
    assertCurrent(version);
    const { cookie, cookieMutation, signal, ...operation } = options;
    try {
      const perform = async () => {
        assertCurrent(version);
        const result = await api.request({
          ...operation,
          accessToken,
          ...(cookie ? { csrfToken } : {}),
          signal: signal
            ? AbortSignal.any([signal, controller.signal])
            : controller.signal,
        });
        assertCurrent(version);
        return result;
      };
      return await (cookie || cookieMutation
        ? exclusive(
            perform,
            signal
              ? AbortSignal.any([signal, controller.signal])
              : controller.signal,
          )
        : perform());
    } catch (error: unknown) {
      // An old failure must not reach a view's unknown-write recovery for a new login.
      assertCurrent(version);
      if ((cookie || cookieMutation) && isCoordinationFailure(error))
        fail(error, version);
      if (
        version === generation &&
        error instanceof ApiError &&
        error.status === 401
      ) {
        invalidate('anonymous');
      }
      if (
        version === generation &&
        error instanceof ApiError &&
        error.code === 'AUTH_PASSWORD_CHANGE_REQUIRED'
      ) {
        store.setState({ status: 'password_change_required' });
        clearQueries();
      }
      throw error;
    }
  }

  return {
    store,
    initialize,
    login,
    refresh,
    logout,
    request,
    clear: () => invalidate('anonymous'),
  };
}
