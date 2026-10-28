import axios, { type AxiosAdapter } from 'axios';
import { z } from 'zod';

export class ApiError extends Error {
  constructor(
    readonly status: number,
    readonly code: string,
    readonly requestId?: string,
  ) {
    super(code);
    this.name = 'ApiError';
  }
}

const envelope = z.object({
  code: z.number().int(),
  message: z.string(),
  // Method calls of a route answer with only code, message and (often) id: no data.
  data: z.unknown().optional(),
});
const rejection = z.object({ error_code: z.string().regex(/^[A-Z_]{1,64}$/) });

export interface ApiRequest<T> {
  method: 'GET' | 'POST' | 'PUT' | 'DELETE';
  path: string;
  schema: z.ZodType<T>;
  body?: unknown;
  params?: Record<string, string | number | readonly string[]>;
  signal?: AbortSignal;
  accessToken?: string;
  csrfToken?: string;
  bootstrap?: boolean;
  sessionTransport?: 'shared';
  refreshToken?: string;
  preloginToken?: string;
}

export interface ApiClient {
  request<T>(request: ApiRequest<T>): Promise<T>;
}

// Only this adapter sees Axios configuration/errors, which can contain secrets.
export function createApiClient(adapter?: AxiosAdapter): ApiClient {
  const client = axios.create({
    baseURL: '/api/v1',
    timeout: 15_000,
    withCredentials: true,
    validateStatus: () => true,
    ...(adapter ? { adapter } : {}),
  });
  return {
    async request<T>(request: ApiRequest<T>): Promise<T> {
      if (!/^\/(?:[a-zA-Z0-9_-]+\/)*[a-zA-Z0-9_-]+$/.test(request.path)) {
        throw new ApiError(0, 'INVALID_API_PATH');
      }
      if (
        (request.refreshToken ||
          request.preloginToken ||
          request.sessionTransport) &&
        (!request.sessionTransport ||
          !/^\/(?:auth\/(?:context|login|refresh|logout|reauthenticate)|me\/password|me\/sessions\/[a-f0-9-]{36}|users\/[a-f0-9-]{36}\/sessions\/[a-f0-9-]{36})$/.test(
            request.path,
          ) ||
          (request.preloginToken && request.path !== '/auth/login') ||
          (request.refreshToken && request.path === '/auth/login') ||
          (request.refreshToken && request.preloginToken))
      )
        throw new ApiError(0, 'AUTH_TRANSPORT_INVALID');
      try {
        const response = await client.request<unknown>({
          method: request.method,
          url: request.path,
          data: request.body,
          params: request.params,
          ...(Object.values(request.params ?? {}).some(Array.isArray)
            ? { paramsSerializer: { indexes: null } }
            : {}),
          signal: request.signal,
          headers: {
            'Content-Type': 'application/json',
            ...(request.accessToken
              ? { Authorization: `Bearer ${request.accessToken}` }
              : {}),
            ...(request.csrfToken ? { 'X-CSRF-Token': request.csrfToken } : {}),
            ...(request.bootstrap ? { 'X-CSRF-Bootstrap': '1' } : {}),
            ...(request.sessionTransport
              ? { 'X-Session-Transport': request.sessionTransport }
              : {}),
            ...(request.refreshToken
              ? { 'X-Refresh-Token': request.refreshToken }
              : {}),
            ...(request.preloginToken
              ? { 'X-Prelogin-Token': request.preloginToken }
              : {}),
          },
        });
        const rawId: unknown = response.headers['x-request-id'];
        const requestId =
          typeof rawId === 'string' && /^[a-zA-Z0-9_-]{1,128}$/.test(rawId)
            ? rawId
            : undefined;
        const parsed = envelope.safeParse(response.data);
        if (!parsed.success || parsed.data.code !== response.status) {
          throw new ApiError(response.status, 'INVALID_RESPONSE', requestId);
        }
        if (response.status < 200 || response.status >= 300) {
          const error = rejection.safeParse(parsed.data.data);
          throw new ApiError(
            response.status,
            error.success ? error.data.error_code : 'REQUEST_REJECTED',
            requestId,
          );
        }
        const value = request.schema.safeParse(parsed.data.data);
        if (!value.success) {
          throw new ApiError(response.status, 'INVALID_RESPONSE', requestId);
        }
        return value.data;
      } catch (error: unknown) {
        if (error instanceof ApiError) throw error;
        // Never retain cause/config/response: even validation issues may echo input.
        throw new ApiError(
          0,
          request.signal?.aborted || axios.isCancel(error)
            ? 'REQUEST_CANCELLED'
            : 'NETWORK_UNAVAILABLE',
        );
      }
    },
  };
}
