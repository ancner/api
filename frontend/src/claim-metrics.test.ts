import { describe, expect, it } from 'vitest';
import { claimMetrics, safeClaimMetrics } from '../e2e/claim-metrics';

const valid = () =>
  claimMetrics(
    {
      allocated: Array.from({ length: 64 }, (_, index) => index + 1),
      no_candidate: Array(32).fill(2),
      replay: Array(8).fill(3),
      conflict: [4],
    },
    100,
  );
describe('safe bounded claim measurement reporting', () => {
  it('reports the exact finite model with nearest-rank percentiles', () => {
    const measured = valid();
    expect(measured.new_requests).toBe(96);
    expect(measured.groups[0]?.duration_ms).toEqual({
      min: 1,
      p50: 32,
      p95: 61,
      p99: 64,
      max: 64,
    });
    expect(safeClaimMetrics(JSON.stringify(measured))).toEqual(measured);
  });
  it('rejects sensitive or unknown fields at every report level', () => {
    expect(
      safeClaimMetrics(
        JSON.stringify({ ...valid(), token: 'synthetic-secret' }),
      ),
    ).toBeUndefined();
    const measured = valid();
    measured.groups[0] = {
      ...measured.groups[0]!,
      ...{ password: 'synthetic-secret' },
    };
    expect(safeClaimMetrics(JSON.stringify(measured))).toBeUndefined();
  });
  it('rejects missing, repeated or contradictory totals and capacity claims', () => {
    for (const invalid of [
      { ...valid(), callers: 1000 },
      { ...valid(), new_requests: 97 },
      { ...valid(), groups: Array(4).fill(valid().groups[0]) },
      { ...valid(), groups: [] },
      { ...valid(), window_ms: 1 },
    ])
      expect(safeClaimMetrics(JSON.stringify(invalid))).toBeUndefined();
    expect(safeClaimMetrics('{malformed')).toBeUndefined();
    expect(safeClaimMetrics(' '.repeat(8001))).toBeUndefined();
  });
});
