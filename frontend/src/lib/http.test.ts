import axios, { AxiosError, AxiosHeaders, type AxiosAdapter } from 'axios';
import { describe, expect, it, vi } from 'vitest';
import { z } from 'zod';
import { ApiError, createApiClient } from './http';

function response(
  status: number,
  data: unknown,
  id = 'request-1',
): AxiosAdapter {
  return async (config) => ({
    status,
    statusText: '',
    data,
    headers: new AxiosHeaders({ 'x-request-id': id }),
    config,
  });
}

describe('same-origin HTTP boundary', () => {
  it.each([
    'https://example.com/me',
    '//example.com/me',
    '/me/../tokens',
    '/me%2f..%2ftokens',
    '/me?next=https://example.com',
    '/me#token',
    '/me\\tokens',
  ])('rejects unsafe path %s before transport', async (path) => {
    const adapter = vi.fn(response(200, {}));
    await expect(
      createApiClient(adapter).request({
        method: 'GET',
        path,
        schema: z.unknown(),
        accessToken: 'secret',
      }),
    ).rejects.toMatchObject({ code: 'INVALID_API_PATH' });
    expect(adapter).not.toHaveBeenCalled();
  });

  it('sends explicit credential headers, fixed origin and JSON', async () => {
    const adapter = vi.fn(
      response(200, { code: 200, message: 'success', data: { ok: true } }),
    );
    const client = createApiClient(adapter);
    await expect(
      client.request({
        method: 'POST',
        path: '/auth/login',
        body: { username: 'fixture', password: 'test-secret' },
        csrfToken: 'csrf',
        schema: z.object({ ok: z.boolean() }),
      }),
    ).resolves.toEqual({ ok: true });
    const config = adapter.mock.calls[0]?.[0];
    expect(config).toMatchObject({
      baseURL: '/api/v1',
      url: '/auth/login',
      timeout: 15_000,
      withCredentials: true,
    });
    expect(config?.headers.get('Authorization')).toBeUndefined();
    expect(config?.headers.get('X-CSRF-Token')).toBe('csrf');
    expect(config?.headers.get('Origin')).toBeUndefined();
  });

  it('discards Axios error details and makes only one write attempt', async () => {
    const adapter = vi.fn(async () => {
      throw new AxiosError('password=private', 'ERR_NETWORK', undefined);
    });
    const error: unknown = await createApiClient(adapter)
      .request({ method: 'POST', path: '/users', schema: z.unknown() })
      .catch((value: unknown) => value);
    expect(error).toBeInstanceOf(ApiError);
    expect(error).toMatchObject({ status: 0, code: 'NETWORK_UNAVAILABLE' });
    expect(JSON.stringify(error)).not.toContain('private');
    expect(error).not.toHaveProperty('cause');
    expect(error).not.toHaveProperty('config');
    expect(adapter).toHaveBeenCalledTimes(1);
  });

  it.each([
    { code: 200, message: 'ok', data: { ok: 'bad-secret' } },
    { code: 201, message: 'ok', data: { ok: true } },
    { detail: 'sql-private' },
  ])('rejects a malformed success without exposing data', async (data) => {
    const client = createApiClient(response(200, data));
    await expect(
      client.request({
        method: 'GET',
        path: '/me',
        schema: z.object({ ok: z.boolean() }),
      }),
    ).rejects.toMatchObject({ code: 'INVALID_RESPONSE' });
  });

  it('preserves only public error code and safe request ID', async () => {
    const client = createApiClient(
      response(403, {
        code: 403,
        message: 'secret-message',
        data: { error_code: 'AUTH_REAUTH_REQUIRED', password: 'secret' },
      }),
    );
    const error: unknown = await client
      .request({ method: 'GET', path: '/me', schema: z.unknown() })
      .catch((value: unknown) => value);
    expect(error).toMatchObject({
      status: 403,
      code: 'AUTH_REAUTH_REQUIRED',
      requestId: 'request-1',
    });
    expect(JSON.stringify(error)).not.toContain('secret');
  });

  it('sanitizes error codes and request identifiers', async () => {
    const client = createApiClient(
      response(
        500,
        {
          code: 500,
          message: 'rejected',
          data: { error_code: 'token=secret' },
        },
        'cookie=secret',
      ),
    );
    await expect(
      client.request({ method: 'GET', path: '/me', schema: z.unknown() }),
    ).rejects.toMatchObject({ code: 'REQUEST_REJECTED', requestId: undefined });
  });
});

it('serializes only explicit arrays as repeated plain query keys and preserves scalar filters', async () => {
  const adapter = vi.fn(response(200, { code: 200, message: 'ok', data: {} }));
  const api = createApiClient(adapter);
  const ids = [
    '00000000-0000-4000-8000-000000000001',
    '00000000-0000-4000-8000-000000000002',
  ];
  await api.request({
    method: 'GET',
    path: '/device-presence',
    params: { device_id: ids },
    schema: z.object({}),
  });
  const array = new URL(
    axios.getUri(adapter.mock.calls[0]![0]),
    'https://platform.example.test',
  );
  expect(array.pathname).toBe('/api/v1/device-presence');
  expect([...array.searchParams.keys()]).toEqual(['device_id', 'device_id']);
  expect(array.searchParams.getAll('device_id')).toEqual(ids);
  await api.request({
    method: 'GET',
    path: '/devices',
    params: {
      page: 2,
      page_size: 20,
      code: 'fixture_device',
      status: 'active',
    },
    schema: z.object({}),
  });
  const scalar = adapter.mock.calls[1]![0];
  expect(scalar.paramsSerializer).toBeUndefined();
  const query = new URL(axios.getUri(scalar), 'https://platform.example.test')
    .searchParams;
  expect(Object.fromEntries(query)).toEqual({
    page: '2',
    page_size: '20',
    code: 'fixture_device',
    status: 'active',
  });
});
