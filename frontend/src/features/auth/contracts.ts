import { z } from 'zod';
import type { ApiClient } from '@/lib/http';

const csrf = z.string().min(1).max(512);
const expires = z.number().int().positive().max(86_400);
export const contextSchema = z.object({
  csrf_token: csrf,
  expires_in: expires,
});
const tokensSchema = z.object({
  access_token: z.string().min(1).max(8192),
  token_type: z.literal('Bearer'),
  expires_in: expires,
  must_change_password: z.boolean(),
});
export const loginSchema = tokensSchema.extend({ csrf_token: csrf });
export const refreshSchema = tokensSchema;
export type Context = z.infer<typeof contextSchema>;
export type Tokens = z.infer<typeof refreshSchema>;
export type LoginTokens = z.infer<typeof loginSchema>;

export interface AuthTransport {
  context(signal: AbortSignal): Promise<Context>;
  login(
    username: string,
    password: string,
    csrfToken: string,
    signal: AbortSignal,
  ): Promise<LoginTokens>;
  refresh(csrfToken: string, signal: AbortSignal): Promise<Tokens>;
  logout(csrfToken: string, signal: AbortSignal): Promise<void>;
}

export function createAuthTransport(api: ApiClient): AuthTransport {
  return {
    context: (signal) =>
      api.request({
        method: 'POST',
        path: '/auth/context',
        body: {},
        bootstrap: true,
        signal,
        schema: contextSchema,
      }),
    login: (username, password, csrfToken, signal) =>
      api.request({
        method: 'POST',
        path: '/auth/login',
        body: { username, password },
        csrfToken,
        signal,
        schema: loginSchema,
      }),
    refresh: (csrfToken, signal) =>
      api.request({
        method: 'POST',
        path: '/auth/refresh',
        body: {},
        csrfToken,
        signal,
        schema: refreshSchema,
      }),
    async logout(csrfToken, signal) {
      await api.request({
        method: 'POST',
        path: '/auth/logout',
        body: {},
        csrfToken,
        signal,
        schema: z.object({}),
      });
    },
  };
}
