import { z } from 'zod';
import { createStore } from 'zustand/vanilla';
import { ApiError, type ApiClient } from '@/lib/http';
import { createAuthTransport } from './contracts';
import { createSession, type SessionView } from './session';
import { browserSharedSession } from './shared-session';
import { createBrowserCookieCoordinator } from './cookie-coordination';

const capability = z.object({
  state: z.enum(['pending', 'initializing', 'complete']),
  authentication: z
    .object({
      policy: z.literal('origin_scheme_v1'),
      https_transport: z.literal('cookie'),
      http_transport: z.literal('shared'),
      installation_id: z.uuid(),
    })
    .optional(),
});

// Select once from the deployment's public capability, never by a failed login.
export function createNegotiatedSession(
  api: ApiClient,
  clear: () => void,
): ReturnType<typeof createSession> {
  const store = createStore<SessionView>(() => ({
    status: 'initializing',
    expiresAt: null,
  }));
  let chosen: ReturnType<typeof createSession> | undefined;
  let selecting: Promise<ReturnType<typeof createSession>> | undefined;
  async function select() {
    if (!selecting)
      selecting = (async () => {
        let value: z.infer<typeof capability> | undefined;
        try {
          value = await api.request({
            method: 'GET',
            path: '/setup/status',
            schema: capability,
          });
        } catch (error) {
          if (!(error instanceof ApiError) || error.status !== 404) throw error;
        }
        chosen =
          value?.authentication && location.protocol === 'http:'
            ? browserSharedSession(
                api,
                clear,
                value.authentication.installation_id,
              )
            : createSession(
                createAuthTransport(api),
                api,
                clear,
                createBrowserCookieCoordinator(),
              );
        chosen.store.subscribe((state) => store.setState(state, true));
        return chosen;
      })().catch((error: unknown) => {
        selecting = undefined;
        throw error;
      });
    return selecting;
  }
  return {
    store,
    async initialize() {
      try {
        await (await select()).initialize();
      } catch (error) {
        store.setState(
          chosen?.store.getState() ?? {
            status: 'unavailable',
            expiresAt: null,
          },
          true,
        );
        throw error;
      }
    },
    async login(username, password) {
      return (await select()).login(username, password);
    },
    async logout() {
      return (await select()).logout();
    },
    async refresh() {
      return (await select()).refresh();
    },
    async request(options) {
      return (await select()).request(options);
    },
    clear() {
      if (chosen) chosen.clear();
      else {
        clear();
        store.setState({ status: 'anonymous', expiresAt: null }, true);
      }
    },
  };
}
