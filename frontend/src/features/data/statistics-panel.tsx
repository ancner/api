import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { profileBoundary } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { allows, dataError } from './contracts';
import { permitsClaim } from '@/features/claims/permissions';

type Kind = 'records' | 'publications' | 'claims';
const instant = z.iso.datetime({ offset: true }).min(20).max(40);
const statisticFilters = z
  .strictObject({
    created_from: instant,
    created_to: instant,
    type_id: z.string().uuid().optional(),
    owner_id: z.string().uuid().optional(),
  })
  .refine((v) => {
    const span = Date.parse(v.created_to) - Date.parse(v.created_from);
    return span > 0 && span <= 31 * 86400000;
  });
type Filters = z.infer<typeof statisticFilters>;
const count = z.number().int().min(0).max(Number.MAX_SAFE_INTEGER);
function statisticSchema(kind: Kind) {
  const counts =
    kind === 'records'
      ? z.strictObject({ total: count })
      : kind === 'publications'
        ? z
            .strictObject({ total: count, published: count, withdrawn: count })
            .refine((v) => v.total === v.published + v.withdrawn)
        : z
            .strictObject({
              total: count,
              allocated: count,
              no_candidate: count,
            })
            .refine((v) => v.total === v.allocated + v.no_candidate);
  return z.strictObject({
    scope: z.enum(['self', 'all']),
    created_from: instant,
    created_to: instant,
    as_of: instant,
    counts,
  });
}
const labels: Record<string, string> = {
  total: '合计',
  published: '已发布',
  withdrawn: '已撤回',
  allocated: '已永久分配',
  no_candidate: '本次未分配',
};

export function StatisticsPanel({
  profile,
  kind,
}: {
  profile: Profile;
  kind: Kind;
}) {
  const { session, busy } = useApplication();
  const [window, setWindow] = useState(() => {
    const now = Date.now();
    return {
      created_from: new Date(now - 7 * 86400000).toISOString(),
      created_to: new Date(now).toISOString(),
    };
  });
  const [applied, setApplied] = useState<Filters>();
  const [message, setMessage] = useState<string>();
  const read =
    kind === 'records'
      ? allows(profile, 'data.read')
      : kind === 'publications'
        ? permitsClaim(profile, 'data.publish.manage')
        : permitsClaim(profile, 'data.claim.read');
  const all =
    kind === 'publications' ||
    (kind === 'records' &&
      ['admin', 'super_admin'].includes(profile.role) &&
      profile.ranges['data.read']?.includes('all'));
  const rows = useQuery({
    queryKey: ['data', profileBoundary(profile), 'statistics', kind, applied],
    enabled: read && applied !== undefined,
    queryFn: ({ signal }) => {
      if (!applied) throw new Error('Missing statistic window');
      const selected = applied;
      return session.request({
        method: 'GET',
        path: `/data-statistics/${kind}`,
        params: selected,
        signal,
        schema: statisticSchema(kind).refine(
          (v) =>
            Date.parse(v.created_from) === Date.parse(selected.created_from) &&
            Date.parse(v.created_to) === Date.parse(selected.created_to) &&
            v.scope === (all && !selected.owner_id ? 'all' : 'self'),
        ),
      });
    },
  });
  if (!read) return null;
  return (
    <section className="panel space-y-4" aria-label="数据统计概览">
      <h2 className="text-xl font-semibold">统计概览</h2>
      <p className="text-sm">
        与列表筛选独立；按创建时间统计，开始包含、结束不包含，最多31天。预填最近7天；修改条件或快捷填入后，点击查询才应用。数量不代表实时可领取库存。
      </p>
      {kind === 'publications' && (
        <p>
          统计窗口内首次发布的记录在查询时点的状态，不是发布事件趋势；需先验证当前密码。
        </p>
      )}
      {kind === 'claims' && (
        <p>
          仅统计当前账号的永久请求终态，重放不重复计数，本次未分配不表示全局无库存。
        </p>
      )}
      <form
        className="grid gap-3 sm:grid-cols-2"
        onSubmit={(event) => {
          event.preventDefault();
          const checked = statisticFilters.safeParse(
            Object.fromEntries(
              Array.from(new FormData(event.currentTarget).entries())
                .map(([key, value]) => [key, String(value).trim()])
                .filter(([, value]) => value),
            ),
          );
          if (
            !checked.success ||
            (kind !== 'records' &&
              checked.data.type_id &&
              !z.uuidv4().safeParse(checked.data.type_id).success)
          ) {
            setMessage(
              '请检查编号与含时区时间；时间窗口须大于零且不超过31天。',
            );
            return;
          }
          setMessage(undefined);
          if (JSON.stringify(applied) === JSON.stringify(checked.data))
            void rows.refetch();
          else setApplied(checked.data);
        }}
      >
        <Field
          id={`${kind}-stats-from`}
          name="created_from"
          label="统计开始时间（含时区）"
          value={window.created_from}
          onChange={(event) =>
            setWindow({ ...window, created_from: event.target.value })
          }
          disabled={busy}
        />
        <Field
          id={`${kind}-stats-to`}
          name="created_to"
          label="统计结束时间（含时区）"
          value={window.created_to}
          onChange={(event) =>
            setWindow({ ...window, created_to: event.target.value })
          }
          disabled={busy}
        />
        <Field
          id={`${kind}-stats-type`}
          name="type_id"
          label="统计类型编号（可选）"
          disabled={busy}
        />
        {kind === 'records' && all && (
          <Field
            id={`${kind}-stats-owner`}
            name="owner_id"
            label="统计提交者编号（可选）"
            disabled={busy}
          />
        )}
        <Button
          type="button"
          variant="outline"
          disabled={busy || rows.isFetching}
          onClick={() => {
            const now = Date.now();
            setWindow({
              created_from: new Date(now - 7 * 86400000).toISOString(),
              created_to: new Date(now).toISOString(),
            });
            setMessage(undefined);
          }}
        >
          填入最近7天（截至现在）
        </Button>
        <Button type="submit" disabled={busy || rows.isFetching}>
          查询统计
        </Button>
      </form>
      {message && <p role="alert">{message}</p>}
      {!applied ? (
        <p>尚未查询统计。</p>
      ) : rows.isFetching || rows.isPending ? (
        <p role="status">正在读取统计…</p>
      ) : rows.isError ? (
        <p role="alert">{dataError(rows.error) ?? publicError(rows.error)}</p>
      ) : (
        <div aria-label="统计结果" className="space-y-2 text-sm">
          <p>
            统计范围：
            {rows.data.scope === 'self' ? '单一主体' : '当前获准全部范围'}
            ；查询起点（UTC）：{rows.data.as_of}
          </p>
          <p className="break-all">
            已应用时间：{rows.data.created_from} 至 {rows.data.created_to}
            （结束不含边界）
          </p>
          <p className="break-all">
            已应用统计类型：{applied.type_id ?? '未指定（限当前授权范围）'}
          </p>
          {kind === 'records' && all && (
            <p className="break-all">
              已应用统计提交者：{applied.owner_id ?? '未指定（限当前授权范围）'}
            </p>
          )}
          <dl className="flex flex-wrap gap-6">
            {Object.entries(rows.data.counts).map(([key, value]) => (
              <div key={key}>
                <dt>{labels[key]}</dt>
                <dd className="text-xl font-semibold">{value}</dd>
              </div>
            ))}
          </dl>
        </div>
      )}
    </section>
  );
}
