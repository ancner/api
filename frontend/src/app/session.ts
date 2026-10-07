import { QueryClient } from '@tanstack/react-query';
import { createApiClient } from '@/lib/http';
import { createAuthTransport } from '@/features/auth/contracts';
import { createSession } from '@/features/auth/session';

export function createApplicationSession() {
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
  const api = createApiClient();
  const session = createSession(createAuthTransport(api), api, () => {
    void queries.cancelQueries();
    queries.clear();
  });
  return { session, queries };
}
