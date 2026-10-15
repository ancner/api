import { describe, expect, it } from 'vitest';
import {
  measurement,
  measurementNames,
  safeMeasurements,
  summarize,
} from '../e2e/data-metrics';

describe('bounded data measurement output', () => {
  it('uses nearest-rank quantiles without mutating samples or claiming extra resolution', () => {
    const samples = [8, 1, 6, 4, 2, 7, 3, 5];
    expect(summarize(samples)).toEqual({
      min: 1,
      p50: 4,
      p95: 8,
      p99: 8,
      max: 8,
    });
    expect(samples[0]).toBe(8);
    expect(summarize([2])).toEqual({ min: 2, p50: 2, p95: 2, p99: 2, max: 2 });
    for (const invalid of [[], [NaN], [Infinity], [-1]])
      expect(() => summarize(invalid)).toThrow('Invalid measured samples');
  });
  const rows = () =>
    measurementNames.map((name) =>
      measurement(
        {
          name,
          status: 200,
          concurrency: 1,
          wave_requests: 8,
          records_before: 3,
          records_after: 3,
          payload_bytes: 0,
          warmup_requests: 1,
          window_ms: 10,
        },
        [1, 2, 3],
      ),
    );
  it('accepts only the complete fixed set of bounded numeric cohorts', () => {
    expect(safeMeasurements(JSON.stringify(rows()))).toEqual(rows());
    const duplicate = rows();
    duplicate[0] = duplicate[1]!;
    expect(safeMeasurements(JSON.stringify(duplicate))).toBeUndefined();
  });
  it('refuses secret fields, invalid bounds, incomplete and malformed annotations', () => {
    const extra = rows().map((row) => ({
      ...row,
      payload: 'synthetic-secret',
    }));
    expect(safeMeasurements(JSON.stringify(extra))).toBeUndefined();
    for (const invalid of [
      'bad json',
      'x'.repeat(8193),
      JSON.stringify(rows().slice(1)),
      JSON.stringify(
        rows().map((row) => ({
          ...row,
          duration_ms: { ...row.duration_ms, max: -1 },
        })),
      ),
    ]) {
      expect(safeMeasurements(invalid)).toBeUndefined();
    }
  });
});
