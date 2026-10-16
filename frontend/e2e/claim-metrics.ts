import { z } from 'zod';
import { summarize } from './data-metrics';

const ms = z.number().finite().min(0).max(180_000);
const row = z
  .strictObject({
    name: z.enum(['allocated', 'no_candidate', 'replay', 'conflict']),
    status: z.union([z.literal(200), z.literal(201), z.literal(409)]),
    concurrency: z.union([z.literal(1), z.literal(8), z.literal(32)]),
    count: z.number().int().min(1).max(192),
    duration_ms: z
      .strictObject({ min: ms, p50: ms, p95: ms, p99: ms, max: ms })
      .refine(
        (v) =>
          v.min <= v.p50 && v.p50 <= v.p95 && v.p95 <= v.p99 && v.p99 <= v.max,
      ),
  })
  .refine((v) =>
    v.name === 'replay'
      ? v.status === 200 && v.count === 8 && v.concurrency === 8
      : v.name === 'conflict'
        ? v.status === 409 && v.count === 1 && v.concurrency === 1
        : v.status === 201 && v.concurrency === 32,
  );
const schema = z
  .strictObject({
    identities: z.literal(64),
    callers: z.literal(32),
    backend_cpu: z.literal(1),
    backend_memory_mib: z.literal(512),
    db_pool_size: z.literal(5),
    db_max_overflow: z.literal(0),
    warmup_requests: z.literal(0),
    unexpected_errors: z.literal(0),
    percentile_method: z.literal('nearest-rank'),
    window_ms: ms,
    new_requests: z.number().int().min(96).max(192),
    groups: z.array(row).length(4),
  })
  .refine(
    (v) =>
      new Set(v.groups.map((item) => item.name)).size === 4 &&
      v.groups.find((item) => item.name === 'allocated')?.count === 64 &&
      v.groups
        .filter((item) => item.status === 201)
        .reduce((total, item) => total + item.count, 0) === v.new_requests &&
      v.groups.every((item) => item.duration_ms.max <= v.window_ms),
  );
export type ClaimMetrics = z.infer<typeof schema>;
export function claimMetrics(
  samples: Record<
    'allocated' | 'no_candidate' | 'replay' | 'conflict',
    number[]
  >,
  window: number,
) {
  return schema.parse({
    identities: 64,
    callers: 32,
    backend_cpu: 1,
    backend_memory_mib: 512,
    db_pool_size: 5,
    db_max_overflow: 0,
    warmup_requests: 0,
    unexpected_errors: 0,
    percentile_method: 'nearest-rank',
    window_ms: Math.ceil(window),
    new_requests: samples.allocated.length + samples.no_candidate.length,
    groups: (['allocated', 'no_candidate', 'replay', 'conflict'] as const).map(
      (name) => ({
        name,
        count: samples[name].length,
        duration_ms: summarize(samples[name]),
        status: name === 'replay' ? 200 : name === 'conflict' ? 409 : 201,
        concurrency: name === 'replay' ? 8 : name === 'conflict' ? 1 : 32,
      }),
    ),
  });
}
export function safeClaimMetrics(text: string): ClaimMetrics | undefined {
  if (text.length > 8000) return;
  try {
    const result = schema.safeParse(JSON.parse(text));
    return result.success ? result.data : undefined;
  } catch {
    return;
  }
}
