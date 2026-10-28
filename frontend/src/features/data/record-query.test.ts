import { describe, expect, it } from 'vitest';
import type { DataType } from './contracts';
import { recordParams, timeBounds, type RecordQuery } from './record-query';

const base: RecordQuery = {
  route: '',
  type: '',
  status: '',
  range: 'all',
  from: '',
  to: '',
  q: '',
  order: 'asc',
  size: 20,
  owner: '',
  page: 1,
  fields: {},
};
const type = {
  definition: {
    fields: [
      { pointer: '/age', kinds: ['number'] },
      { pointer: '/vip', kinds: ['boolean'] },
      { pointer: '/name', kinds: ['string'] },
    ],
    projections: [
      { code: 'age', pointer: '/age' },
      { code: 'vip', pointer: '/vip' },
      { code: 'name', pointer: '/name' },
    ],
  },
} as unknown as DataType;

describe('record list filters', () => {
  it('sends nothing for the default view', () => {
    expect(recordParams(base, undefined)).toEqual({});
  });

  it('filters by route only until a model is chosen', () => {
    expect(recordParams({ ...base, route: 'r1' }, undefined)).toEqual({
      route_id: 'r1',
    });
    expect(
      recordParams({ ...base, route: 'r1', type: 't1' }, undefined),
    ).toEqual({ type_id: 't1' });
  });

  it('turns keyword, order and typed field filters into query parameters', () => {
    const params = recordParams(
      {
        ...base,
        type: 't1',
        q: ' alice ',
        order: 'desc',
        fields: { age: '30', vip: '是', name: 'Bob' },
      },
      type,
    );
    expect(params.q).toBe('alice');
    expect(params.order).toBe('desc');
    expect(JSON.parse(params.where ?? '{}')).toEqual({
      age: 30,
      vip: true,
      name: 'Bob',
    });
  });

  it('drops field filters when no model is selected', () => {
    expect(
      recordParams({ ...base, fields: { age: '30' } }, undefined).where,
    ).toBeUndefined();
  });

  it('builds time bounds from presets and from custom local times', () => {
    expect(timeBounds(base)).toEqual({});
    const week = timeBounds({ ...base, range: '7d' });
    expect(Date.now() - Date.parse(week.created_from ?? '')).toBeGreaterThan(
      6.9 * 86400000,
    );
    const custom = timeBounds({
      ...base,
      range: 'custom',
      from: '2026-10-01T08:00',
      to: '2026-10-02T08:00',
    });
    expect(
      Date.parse(custom.created_to ?? '') -
        Date.parse(custom.created_from ?? ''),
    ).toBe(86400000);
    // An inverted or half-typed range never reaches the server as an error.
    expect(
      timeBounds({
        ...base,
        range: 'custom',
        from: '2026-10-05T00:00',
        to: '2026-10-01T00:00',
      }).created_to,
    ).toBeUndefined();
    expect(timeBounds({ ...base, range: 'custom', from: 'garbage' })).toEqual(
      {},
    );
  });
});
