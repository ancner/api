import { QueryClient } from '@tanstack/react-query';
import { createApiClient, type ApiClient } from '@/lib/http';
import { createAuthTransport } from '@/features/auth/contracts';
import { createSession } from '@/features/auth/session';

export function createApplicationSession(api: ApiClient = createApiClient()) {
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
  const session = createSession(createAuthTransport(api), api, () => {
    void queries.cancelQueries();
    queries.clear();
  });
  return { session, queries };
}

export type ApplicationSession = ReturnType<typeof createApplicationSession>;
