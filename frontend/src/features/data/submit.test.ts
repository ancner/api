import { describe, expect, it, vi } from 'vitest';
import { ApiError } from '@/lib/http';
import type { ApplicationContext } from '@/app/context';
import { submitRecord } from './submit';

const owner = '3f2b8c1e-5d44-4b6a-9d0e-1a2b3c4d5e6f';
const type = '0b0a7a62-1b0f-4b51-9d6b-0c3cb3c4a1f1';
const submission = '7c9e6679-7425-40de-944b-e07fc1f90ae7';

const record = {
  id: '9b1deb4d-3b7d-4bad-9bdd-2b0d7b3dcb6d',
  type_id: type,
  owner_id: owner,
  submission_id: submission,
  seq: 1,
  created_at: '2026-10-24T00:00:00+00:00',
  projection: {},
  status: 'unused',
};

function session(
  request: (options: { method: string; path: string }) => unknown,
) {
  return {
    request: vi.fn(
      async (options: {
        method: string;
        path: string;
        schema: { parse: (v: unknown) => unknown };
      }) => {
        const value = await request(options);
        return options.schema.parse(value);
      },
    ),
  } as unknown as ApplicationContext['session'] & {
    request: ReturnType<typeof vi.fn>;
  };
}

describe('submitRecord', () => {
  it('posts the raw envelope and returns the stored record', async () => {
    const s = session(() => record);
    const result = await submitRecord(
      s,
      owner,
      type,
      { name: 'a' },
      true,
      submission,
    );
    expect(result).toEqual({ status: 'ok', record });
    const call = s.request.mock.calls[0]?.[0] as {
      body: string;
      method: string;
    };
    expect(call.method).toBe('POST');
    expect(JSON.parse(call.body)).toEqual({
      type_id: type,
      submission_id: submission,
      payload: { name: 'a' },
    });
  });

  it.each([
    ['DATA_DUPLICATE', 'duplicate'],
    ['DATA_TYPE_NOT_ACTIVE', 'inactive'],
    ['VALIDATION_FAILED', 'invalid'],
    ['FORBIDDEN_THING', 'error'],
  ])('classifies %s as %s without retrying', async (code, status) => {
    const s = session(() => {
      throw new ApiError(409, code);
    });
    const result = await submitRecord(s, owner, type, {}, true, submission);
    expect(result.status).toBe(status);
    expect(s.request).toHaveBeenCalledTimes(1);
  });

  it('looks an interrupted submission up by id instead of resending it', async () => {
    const s = session((options) => {
      if (options.method === 'POST')
        throw new ApiError(0, 'NETWORK_UNAVAILABLE');
      return { items: [record], total: 1, page: 1, page_size: 20 };
    });
    const result = await submitRecord(s, owner, type, {}, true, submission);
    expect(result.status).toBe('ok');
    expect(
      s.request.mock.calls.filter((c) => c[0].method === 'POST'),
    ).toHaveLength(1);
  });

  it('reports unknown when it cannot confirm, and never resends', async () => {
    const empty = session((options) => {
      if (options.method === 'POST')
        throw new ApiError(0, 'NETWORK_UNAVAILABLE');
      return { items: [], total: 0, page: 1, page_size: 20 };
    });
    expect(
      (await submitRecord(empty, owner, type, {}, true, submission)).status,
    ).toBe('unknown');
    const noRead = session(() => {
      throw new ApiError(0, 'NETWORK_UNAVAILABLE');
    });
    expect(
      (await submitRecord(noRead, owner, type, {}, false, submission)).status,
    ).toBe('unknown');
    expect(noRead.request).toHaveBeenCalledTimes(1);
  });
});

describe('submitRecord server errors', () => {
  it('treats a 5xx as unknown (the write may have happened), never as a plain failure', async () => {
    const s = session((options) => {
      if (options.method === 'POST') throw new ApiError(503, 'SERVICE_BUSY');
      return { items: [], total: 0, page: 1, page_size: 20 };
    });
    expect(
      (await submitRecord(s, owner, type, {}, true, submission)).status,
    ).toBe('unknown');
    expect(
      s.request.mock.calls.filter((c) => c[0].method === 'POST'),
    ).toHaveLength(1);
  });
});
