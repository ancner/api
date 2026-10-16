import { describe, expect, it } from 'vitest';
import type { Profile } from '@/features/auth/profile';
import { tokenForm } from '@/features/identity/token-contracts';
import { ApiError } from '@/lib/http';
import {
  claimFilters,
  claimPageSchema,
  claimSchema,
  permitsClaim,
  publicationSchema,
  unknownWrite,
} from './contracts';

const id = '00000000-0000-4000-8000-000000000001';
const row = {
  id,
  request_id: id,
  type_id: id,
  outcome: 'allocated',
  record_id: id,
  created_at: '2026-10-16T00:00:00Z',
};
describe('permanent claim boundaries', () => {
  it('rejects contradictory outcomes and unadvertised sensitive metadata', () => {
    expect(claimSchema.safeParse(row).success).toBe(true);
    for (const value of [
      { ...row, record_id: null },
      { ...row, outcome: 'no_candidate' },
      { ...row, fingerprint: 'private' },
      { ...row, payload: { password: 'private' } },
      { ...row, request_id: '00000000-0000-1000-8000-000000000001' },
    ])
      expect(claimSchema.safeParse(value).success).toBe(false);
    expect(
      claimSchema.safeParse({
        ...row,
        outcome: 'no_candidate',
        record_id: null,
      }).success,
    ).toBe(true);
  });
  it('rejects oversized or inconsistent pagination and foreign history selectors', () => {
    expect(
      claimPageSchema.safeParse({
        items: [row],
        total: 0,
        page: 1,
        page_size: 20,
      }).success,
    ).toBe(false);
    expect(
      claimPageSchema.safeParse({
        items: [row, row],
        total: 2,
        page: 1,
        page_size: 1,
      }).success,
    ).toBe(false);
    expect(claimFilters.safeParse({ owner_id: id }).success).toBe(false);
    expect(claimFilters.safeParse({ request_id: id }).success).toBe(true);
  });
  it('requires formal human action and exact self scope, without administrator bypass', () => {
    const p: Profile = {
      id,
      principal_type: 'human',
      role: 'super_admin',
      must_change_password: false,
      actions: ['data.claim.read', 'data.publish.manage'],
      ranges: { 'data.claim.read': ['all'], 'data.publish.manage': ['all'] },
    };
    expect(permitsClaim(p, 'data.claim.read')).toBe(false);
    expect(permitsClaim(p, 'data.publish.manage')).toBe(true);
    expect(permitsClaim({ ...p, role: 'admin' }, 'data.publish.manage')).toBe(
      false,
    );
    const own = {
      ...p,
      ranges: { ...p.ranges, 'data.claim.read': ['self' as const] },
    };
    expect(permitsClaim(own, 'data.claim.read')).toBe(true);
    expect(
      permitsClaim({ ...own, must_change_password: true }, 'data.claim.read'),
    ).toBe(false);
    expect(
      permitsClaim({ ...own, principal_type: 'machine' }, 'data.claim.read'),
    ).toBe(false);
    expect(permitsClaim({ ...own, actions: [] }, 'data.claim.read')).toBe(
      false,
    );
    expect(permitsClaim(own, 'data.claim.payload.read')).toBe(false);
  });
  it('requires bounded publication versions and excludes internal fingerprint or actor', () => {
    const p = {
      record_id: id,
      type_id: id,
      status: 'published',
      revision: 1,
      created_at: row.created_at,
      updated_at: row.created_at,
    };
    expect(publicationSchema.safeParse(p).success).toBe(true);
    for (const invalid of [
      { ...p, revision: 0 },
      { ...p, revision: 2147483648 },
      { ...p, creator_id: id },
    ])
      expect(publicationSchema.safeParse(invalid).success).toBe(false);
  });
  it('accepts each new token scope independently but never implies another scope', () => {
    for (const scope of [
      'data.claim',
      'data.claim.read',
      'data.claim.payload.read',
    ]) {
      const result = tokenForm.parse({
        name: 'caller',
        expires_in_days: 1,
        scopes: [scope],
      });
      expect(result.scopes).toEqual([scope]);
    }
    expect(
      tokenForm.safeParse({
        name: 'caller',
        expires_in_days: 1,
        scopes: ['data.claim', 'data.claim'],
      }).success,
    ).toBe(false);
    expect(
      tokenForm.safeParse({ name: 'caller', expires_in_days: 1, scopes: [] })
        .success,
    ).toBe(false);
  });
  it('does not treat cancellation, malformed success or server failure as a proven rollback', () => {
    for (const error of [
      new ApiError(0, 'REQUEST_CANCELLED'),
      new ApiError(201, 'INVALID_RESPONSE'),
      new ApiError(503, 'DATA_UNAVAILABLE'),
    ])
      expect(unknownWrite(error)).toBe(true);
    expect(unknownWrite(new ApiError(409, 'DATA_PUBLICATION_CONFLICT'))).toBe(
      false,
    );
    expect(unknownWrite(new ApiError(403, 'AUTH_REAUTH_REQUIRED'))).toBe(false);
  });
});
