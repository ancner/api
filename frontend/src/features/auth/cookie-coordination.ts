import { ApiError } from '@/lib/http';

export interface CookieCoordinator {
  run<T>(signal: AbortSignal, operation: () => Promise<T>): Promise<T>;
}

export interface CookieLockManager {
  request<T>(
    name: string,
    options: { mode: 'exclusive'; signal: AbortSignal },
    operation: () => Promise<T>,
  ): Promise<T>;
}

export function isCoordinationFailure(error: unknown): error is ApiError {
  return (
    error instanceof ApiError &&
    error.status === 0 &&
    ['AUTH_COORDINATION_PENDING', 'AUTH_COORDINATION_UNAVAILABLE'].includes(
      error.code,
    )
  );
}

export function createBrowserCookieCoordinator(
  locks: CookieLockManager | undefined = globalThis.navigator?.locks,
  secure = globalThis.isSecureContext === true,
): CookieCoordinator {
  return {
    async run(signal, operation) {
      if (signal.aborted) throw new ApiError(0, 'REQUEST_CANCELLED');
      if (!secure || !locks)
        throw new ApiError(0, 'AUTH_COORDINATION_UNAVAILABLE');
      const waiting = new AbortController();
      let expired = false;
      let acquired = false;
      const timeout = setTimeout(() => {
        expired = true;
        waiting.abort();
      }, 10_000);
      try {
        return await locks.request(
          'api.auth.cookie.v1',
          {
            mode: 'exclusive',
            signal: AbortSignal.any([signal, waiting.signal]),
          },
          async () => {
            acquired = true;
            clearTimeout(timeout);
            if (signal.aborted) throw new ApiError(0, 'REQUEST_CANCELLED');
            return operation();
          },
        );
      } catch (error: unknown) {
        if (acquired) throw error;
        if (signal.aborted) throw new ApiError(0, 'REQUEST_CANCELLED');
        throw new ApiError(
          0,
          expired
            ? 'AUTH_COORDINATION_PENDING'
            : 'AUTH_COORDINATION_UNAVAILABLE',
        );
      } finally {
        clearTimeout(timeout);
      }
    },
  };
}
