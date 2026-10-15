import { z } from 'zod';

export const measurementNames = [
  'write_race_success',
  'write_race_duplicate',
  'metadata_c1',
  'metadata_c4',
  'metadata_c8',
  'payload_c1',
] as const;
const milliseconds = z.number().finite().min(0).max(120_000);
const durations = z
  .object({
    min: milliseconds,
    p50: milliseconds,
    p95: milliseconds,
    p99: milliseconds,
    max: milliseconds,
  })
  .strict()
  .refine(
    (v) => v.min <= v.p50 && v.p50 <= v.p95 && v.p95 <= v.p99 && v.p99 <= v.max,
  );
const measurementSchema = z
  .object({
    name: z.enum(measurementNames),
    status: z.union([z.literal(200), z.literal(201), z.literal(409)]),
    concurrency: z.union([z.literal(1), z.literal(4), z.literal(8)]),
    count: z.number().int().min(1).max(128),
    wave_requests: z.number().int().min(1).max(128),
    records_before: z.number().int().min(0).max(6),
    records_after: z.number().int().min(0).max(6),
    payload_bytes: z.number().int().min(0).max(65536),
    warmup_requests: z.number().int().min(0).max(1),
    unexpected_errors: z.literal(0),
    percentile_method: z.literal('nearest-rank'),
    window_ms: milliseconds,
    duration_ms: durations,
  })
  .strict()
  .refine(
    (v) => v.count <= v.wave_requests && v.duration_ms.max <= v.window_ms,
  );
export type DataMeasurement = z.infer<typeof measurementSchema>;
const rounded = (value: number) => Math.round(value * 1000) / 1000;

export function summarize(samples: readonly number[]) {
  if (!samples.length || samples.some((v) => !Number.isFinite(v) || v < 0)) {
    throw new Error('Invalid measured samples');
  }
  const sorted = [...samples].sort((a, b) => a - b);
  const percentile = (value: number) =>
    rounded(sorted[Math.ceil(value * sorted.length) - 1]!);
  return {
    min: rounded(sorted[0]!),
    p50: percentile(0.5),
    p95: percentile(0.95),
    p99: percentile(0.99),
    max: rounded(sorted[sorted.length - 1]!),
  };
}

export function measurement(
  details: Omit<
    DataMeasurement,
    'count' | 'duration_ms' | 'percentile_method' | 'unexpected_errors'
  >,
  samples: readonly number[],
): DataMeasurement {
  return measurementSchema.parse({
    ...details,
    count: samples.length,
    window_ms: rounded(details.window_ms),
    duration_ms: summarize(samples),
    percentile_method: 'nearest-rank',
    unexpected_errors: 0,
  });
}

// Treat annotations as untrusted input. Never forward raw JSON or extra fields to CI logs.
export function safeMeasurements(text: string): DataMeasurement[] | undefined {
  if (text.length > 8192) return undefined;
  try {
    const parsed = z
      .array(measurementSchema)
      .length(measurementNames.length)
      .safeParse(JSON.parse(text));
    if (
      !parsed.success ||
      new Set(parsed.data.map((row) => row.name)).size !==
        measurementNames.length
    )
      return undefined;
    return parsed.data;
  } catch {
    return undefined;
  }
}
