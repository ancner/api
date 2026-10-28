import { describe, expect, it } from 'vitest';
import { summarizeBatch } from './type-api';

describe('summarizeBatch', () => {
  it('separates done, skipped, non-empty and failed items', () => {
    const summary = summarizeBatch([
      { id: 'a', ok: true },
      { id: 'b', ok: false, error: 'DATA_POLICY_CHANGED' },
      { id: 'c', ok: false, error: 'DATA_TYPE_NOT_EMPTY', records: 4 },
      { id: 'd', ok: false, error: 'NOT_FOUND' },
    ]);
    expect(summary.done).toBe(1);
    expect(summary.skipped).toBe(1);
    expect(summary.failed).toBe(1);
    expect(summary.notEmpty).toEqual([
      { id: 'c', ok: false, error: 'DATA_TYPE_NOT_EMPTY', records: 4 },
    ]);
  });
});
