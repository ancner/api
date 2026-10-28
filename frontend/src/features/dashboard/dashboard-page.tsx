import { useState } from 'react';
import { useQueries, useQuery } from '@tanstack/react-query';
import { Link, useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import { roleLabels, type Profile } from '@/features/auth/profile';
import {
  allows,
  recordPageSchema,
  recordStatuses,
} from '@/features/data/contracts';
import {
  formatTime,
  recordStatusLabels,
  typeIndex,
  useAllTypes,
} from '@/features/data/hooks';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { Icon, type IconName } from '@/components/layout/icons';

function Stat({
  label,
  value,
  hint,
}: {
  label: string;
  value: string;
  hint?: string;
}) {
  return (
    <div className="stat-card">
      <p className="text-sm text-muted-foreground">{label}</p>
      <p className="mt-2 text-3xl font-semibold tracking-tight">{value}</p>
      {hint && <p className="mt-1 text-xs text-muted-foreground">{hint}</p>}
    </div>
  );
}

function Shortcut({
  to,
  icon,
  title,
  text,
}: {
  to: string;
  icon: IconName;
  title: string;
  text: string;
}) {
  return (
    <Link
      to={to}
      className="flex items-start gap-3 rounded-xl border border-border bg-background p-4 transition-colors hover:border-primary"
    >
      <span className="rounded-lg bg-primary-soft p-2 text-primary">
        <Icon name={icon} className="size-5" />
      </span>
      <span>
        <span className="block font-medium">{title}</span>
        <span className="block text-sm text-muted-foreground">{text}</span>
      </span>
    </Link>
  );
}

export function DashboardPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { session } = useApplication();
  const types = useAllTypes(profile);
  const canRead = allows(profile, 'data.read');
  const typeMap = typeIndex(types.data);

  const count = (key: string, filters: Record<string, string>) => ({
    queryKey: ['data', authority, 'dashboard', key, filters],
    enabled: canRead,
    staleTime: 15_000,
    queryFn: ({ signal }: { signal: AbortSignal }) =>
      session.request({
        method: 'GET' as const,
        path: '/data-records',
        params: { ...filters, page: 1, page_size: 5 },
        signal,
        schema: recordPageSchema,
      }),
  });
  const [since] = useState(() =>
    new Date(Date.now() - 7 * 86400000).toISOString(),
  );
  const total = useQuery(count('total', {}));
  const week = useQuery(count('week', { created_from: since }));
  const byStatus = useQueries({
    queries: recordStatuses.map((value) =>
      count(`status-${value}`, { status: value }),
    ),
  });
  const perType = useQueries({
    queries: (types.data ?? [])
      .slice(0, 8)
      .map((t) => count(`type-${t.id}`, { type_id: t.id })),
  });

  const active = (types.data ?? []).filter((t) => t.status === 'active').length;
  const num = (n: number | undefined) =>
    n === undefined ? '—' : n.toLocaleString();
  const max = Math.max(1, ...perType.map((q) => q.data?.total ?? 0));

  return (
    <main className="space-y-6">
      <div>
        <h1 className="page-title">概览</h1>
        <p className="page-desc">
          欢迎回来，当前身份：{roleLabels[profile.role]}。
        </p>
      </div>

      {allows(profile, 'data.type.read') && (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          <Stat
            label="数据模型"
            value={num(types.data?.length)}
            hint={`${active} 个已启用`}
          />
          {canRead && (
            <>
              <Stat label="数据总量" value={num(total.data?.total)} />
              <Stat label="近 7 天新增" value={num(week.data?.total)} />
            </>
          )}
          <Stat label="我的角色" value={roleLabels[profile.role]} />
        </div>
      )}

      {canRead && (
        <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-4">
          {recordStatuses.map((value, index) => (
            <Link key={value} to={`/data?status=${value}`}>
              <Stat
                label={`${recordStatusLabels[value]}的数据`}
                value={num(byStatus[index]?.data?.total)}
              />
            </Link>
          ))}
        </div>
      )}

      <div className="grid gap-4 sm:grid-cols-2 lg:grid-cols-3">
        {allows(profile, 'data.type.manage') && (
          <Shortcut
            to="/data-types"
            icon="model"
            title="新建数据模型"
            text="定义要收集的字段与去重规则"
          />
        )}
        {(allows(profile, 'data.submit') || canRead) && (
          <Shortcut
            to="/data"
            icon="data"
            title="数据列表"
            text="查看、新增、批量导入数据"
          />
        )}
        <Shortcut
          to="/account"
          icon="profile"
          title="个人资料"
          text="账号信息与安全验证"
        />
      </div>

      {canRead && (types.data?.length ?? 0) > 0 && (
        <section className="panel space-y-4">
          <h2 className="text-base font-semibold">各模型数据量</h2>
          <ul className="space-y-3">
            {(types.data ?? []).slice(0, 8).map((t, i) => {
              const value = perType[i]?.data?.total;
              return (
                <li
                  key={t.id}
                  className="grid grid-cols-[10rem_1fr_4rem] items-center gap-3 text-sm"
                >
                  <Link
                    to={`/data?type=${t.id}`}
                    className="truncate hover:text-primary"
                  >
                    {t.name}
                  </Link>
                  <div className="h-2 overflow-hidden rounded-full bg-muted">
                    <div
                      className="h-full rounded-full bg-primary"
                      style={{ width: `${((value ?? 0) / max) * 100}%` }}
                    />
                  </div>
                  <span className="text-right tabular-nums">{num(value)}</span>
                </li>
              );
            })}
          </ul>
        </section>
      )}

      {canRead && (total.data?.items.length ?? 0) > 0 && (
        <section className="panel space-y-3 !p-0 overflow-hidden">
          <div className="flex items-center justify-between px-5 pt-5">
            <h2 className="text-base font-semibold">最近提交</h2>
            <Link to="/data" className="text-sm text-primary hover:underline">
              查看全部
            </Link>
          </div>
          <div className="table-wrap !rounded-none !border-x-0 !border-b-0">
            <table className="data-table">
              <tbody>
                {total.data?.items.map((row) => (
                  <tr key={row.id}>
                    <td className="whitespace-nowrap">
                      <span className="badge badge-primary">
                        {typeMap.get(row.type_id)?.name ??
                          row.type_id.slice(0, 8)}
                      </span>
                    </td>
                    <td className="max-w-md truncate text-muted-foreground">
                      {Object.entries(row.projection)
                        .map(([k, v]) => `${k}：${String(v)}`)
                        .join('  ') || '—'}
                    </td>
                    <td className="whitespace-nowrap text-right text-muted-foreground">
                      {formatTime(row.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </section>
      )}
    </main>
  );
}
