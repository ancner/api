import { QueryClient } from '@tanstack/react-query';
import { createApiClient, type ApiClient } from '@/lib/http';
import { createAuthTransport } from '@/features/auth/contracts';
import { createSession } from '@/features/auth/session';
import { createNegotiatedSession } from '@/features/auth/negotiated-session';
import { type CookieCoordinator } from '@/features/auth/cookie-coordination';

export function createApplicationSession(
  api: ApiClient = createApiClient(),
  coordination?: CookieCoordinator,
) {
  const queries = new QueryClient({
    defaultOptions: {
      queries: {
        retry: false,
        refetchOnWindowFocus: false,
        refetchOnReconnect: false,
        staleTime: 0,
      },
      mutations: { retry: false },
    },
  });
  const clear = () => {
    void queries.cancelQueries();
    queries.clear();
  };
  const session = coordination
    ? createSession(createAuthTransport(api), api, clear, coordination)
    : createNegotiatedSession(api, clear);
  return { session, queries };
}

export type ApplicationSession = ReturnType<typeof createApplicationSession>;
