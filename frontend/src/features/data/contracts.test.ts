import { describe, expect, it } from 'vitest';
import { AxiosHeaders, type AxiosAdapter } from 'axios';
import { z } from 'zod';
import { createApiClient } from '@/lib/http';
import type { Profile } from '@/features/auth/profile';
import { tokenForm } from '@/features/identity/token-contracts';
import { allows, payloadSchema, rawEnvelope, recordSchema } from './contracts';
const id = '00000000-0000-4000-8000-000000000001';
const peer = '00000000-0000-4000-8000-000000000002';
const profile: Profile = {
  id,
  principal_type: 'human',
  role: 'user',
  must_change_password: false,
  actions: ['data.read', 'data.payload.read', 'data.submit'],
  ranges: {
    'data.read': ['self'],
    'data.payload.read': ['self'],
    'data.submit': ['self'],
  },
};
describe('data scope and secret-free contracts', () => {
  it.each(['user', 'admin', 'super_admin'] as const)(
    'enforces %s read upper bound',
    (role) => {
      const value = {
        ...profile,
        role,
        ranges: {
          'data.read': ['all' as const],
          'data.payload.read': ['all' as const],
          'data.submit': ['self' as const],
        },
      };
      expect(allows(value, 'data.read', peer)).toBe(role !== 'user');
      expect(allows(value, 'data.payload.read', peer)).toBe(
        role === 'super_admin',
      );
      expect(allows(value, 'data.submit', peer)).toBe(false);
    },
  );
  it('refuses missing action/range, temporary and machine profiles', () => {
    expect(allows({ ...profile, actions: [] }, 'data.read')).toBe(false);
    expect(allows({ ...profile, ranges: {} }, 'data.read')).toBe(false);
    expect(
      allows({ ...profile, must_change_password: true }, 'data.read'),
    ).toBe(false);
    expect(allows({ ...profile, principal_type: 'machine' }, 'data.read')).toBe(
      false,
    );
  });
  it('strips confidential extras from metadata before caching', () => {
    const value = recordSchema.parse({
      id,
      type_id: peer,
      owner_id: id,
      submission_id: peer,
      seq: 1,
      created_at: '2026-10-14T00:00:00Z',
      projection: { region: 'west' },
      payload: 'synthetic-secret',
      fingerprint: 'private',
      nonce: 'private',
      encryption_key_id: 'private',
    });
    expect(Object.keys(value)).toEqual([
      'id',
      'seq',
      'type_id',
      'owner_id',
      'submission_id',
      'created_at',
      'status',
      'projection',
    ]);
    expect(JSON.stringify(value)).not.toContain('synthetic-secret');
  });
  it('rejects overlarge, nonobject and invalid original structures', () => {
    for (const value of [
      [],
      null,
      { n: Infinity },
      { n: Number.MAX_SAFE_INTEGER + 1 },
    ])
      expect(payloadSchema.safeParse(value).success).toBe(false);
    expect(
      payloadSchema.safeParse({ secret: { list: ['value', true, null] } })
        .success,
    ).toBe(true);
    expect(
      payloadSchema.safeParse({ nodes: Array(10001).fill(0) }).success,
    ).toBe(false);
  });
  it('preserves duplicate keys and number spelling in actual Axios transport', async () => {
    const text = '{"n":9007199254740993,"n":1e0}';
    let body: unknown;
    const adapter: AxiosAdapter = async (config) => {
      body = config.data;
      return {
        status: 200,
        statusText: '',
        headers: new AxiosHeaders(),
        config,
        data: { code: 200, message: 'success', data: {} },
      };
    };
    await createApiClient(adapter).request({
      method: 'POST',
      path: '/data-records',
      schema: z.object({}),
      body: rawEnvelope({ type_id: peer, submission_id: id }, 'payload', text),
    });
    expect(body).toBe(
      `{"type_id":"${peer}","submission_id":"${id}","payload":${text}}`,
    );
  });
  it('bounds complete UTF8 request rather than text character count', () => {
    expect(() =>
      rawEnvelope({}, 'payload', '{"s":"' + '界'.repeat(22000) + '"}'),
    ).toThrow('PAYLOAD_TOO_LARGE');
    expect(() => rawEnvelope({}, 'payload', '[]')).toThrow('VALIDATION_FAILED');
  });
  it('supports independently selected machine scopes without defaults or escalation', () => {
    expect(
      tokenForm.safeParse({ name: 'client', expires_in_days: 30, scopes: [] })
        .success,
    ).toBe(false);
    expect(
      tokenForm.safeParse({
        name: 'client',
        expires_in_days: 30,
        scopes: ['data.payload.read'],
      }).success,
    ).toBe(true);
    expect(
      tokenForm.safeParse({
        name: 'client',
        expires_in_days: 30,
        scopes: ['data.submit', 'data.read'],
      }).success,
    ).toBe(true);
    expect(
      tokenForm.safeParse({
        name: 'client',
        expires_in_days: 30,
        scopes: ['data.type.manage'],
      }).success,
    ).toBe(false);
    expect(
      tokenForm.safeParse({
        name: 'client',
        expires_in_days: 30,
        scopes: ['data.read', 'data.read'],
      }).success,
    ).toBe(false);
  });
});
