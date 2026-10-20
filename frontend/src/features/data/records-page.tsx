import { useDataBoundary } from './use-data-boundary';
import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { MetadataPagination } from '@/features/identity/metadata-pagination';
import {
  allows,
  dataError,
  recordPageSchema,
  recordFiltersSchema,
} from './contracts';
import { SubmitData } from './submit-data';
import { ListSummary } from './list-summary';
import { StatisticsPanel } from './statistics-panel';
export function RecordsPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { session, busy } = useApplication();
  const [page, setPage] = useState(1);
  const [filterError, setFilterError] = useState<string>();
  const [filters, setFilters] = useState<Record<string, string>>({});
  const allowed = allows(profile, 'data.read');
  const records = useQuery({
    queryKey: ['data', authority, 'records', filters, page],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-records',
        params: { ...filters, page, page_size: 20 },
        signal,
        schema: recordPageSchema.refine(
          (v) =>
            v.page === page &&
            v.page_size === 20 &&
            v.items.length <= 20 &&
            v.total >= v.items.length &&
            v.items.every(
              (item) =>
                allows(profile, 'data.read', item.owner_id) &&
                (!filters.type_id || item.type_id === filters.type_id) &&
                (!filters.owner_id || item.owner_id === filters.owner_id) &&
                (!filters.submission_id ||
                  (item.submission_id === filters.submission_id &&
                    (filters.owner_id || item.owner_id === profile.id))),
            ),
        ),
      }),
  });
  if (!allowed && !allows(profile, 'data.submit'))
    return <p role="alert">当前账号没有数据查看或接收权限。</p>;
  return (
    <main className="mt-8 space-y-6">
      <h1 className="text-3xl font-semibold">数据中心</h1>
      <SubmitData
        profile={profile}
        onSaved={() => {
          if (allowed) void records.refetch();
        }}
      />
      {allowed && (
        <section className="panel space-y-4">
          <h2 className="text-xl font-semibold">数据记录</h2>
          <form
            className="grid gap-3 sm:grid-cols-2"
            onReset={() => {
              setFilterError(undefined);
              setFilters({});
              setPage(1);
            }}
            onSubmit={(e) => {
              e.preventDefault();
              const values = new FormData(e.currentTarget);
              const checked = recordFiltersSchema.safeParse(
                Object.fromEntries(
                  Array.from(values.entries())
                    .filter(([, v]) => String(v).trim())
                    .map(([k, v]) => [k, String(v).trim()]),
                ),
              );
              if (!checked.success) {
                setFilterError(
                  '编号或时间格式有误；时间须含时区，结束须晚于开始。',
                );
                return;
              }
              setFilterError(undefined);
              setFilters(
                Object.fromEntries(
                  Object.entries(checked.data).filter(
                    (entry): entry is [string, string] =>
                      typeof entry[1] === 'string',
                  ),
                ),
              );
              setPage(1);
            }}
          >
            <Field
              id="filter-type"
              name="type_id"
              label="筛选类型编号"
              disabled={busy}
            />
            <Field
              id="filter-submission"
              name="submission_id"
              label="核对提交编号"
              disabled={busy}
            />
            {(profile.role === 'admin' || profile.role === 'super_admin') &&
              profile.ranges['data.read']?.includes('all') && (
                <Field
                  id="filter-owner"
                  name="owner_id"
                  label="筛选提交者编号"
                  disabled={busy}
                />
              )}
            <Field
              id="filter-from"
              name="created_from"
              label="开始时间（含时区）"
              disabled={busy}
            />
            <Field
              id="filter-to"
              name="created_to"
              label="结束时间（不含边界，含时区）"
              disabled={busy}
            />
            <Button type="submit" disabled={busy}>
              查询记录
            </Button>
            <Button type="reset" variant="outline" disabled={busy}>
              重置记录筛选
            </Button>
          </form>
          {filterError && <p role="alert">{filterError}</p>}
          <ListSummary
            filters={filters}
            labels={{
              type_id: '类型编号',
              owner_id: '提交者编号',
              submission_id: '提交编号',
              created_from: '开始时间（含边界）',
              created_to: '结束时间（不含边界）',
            }}
            scope={
              profile.principal_type === 'human' &&
              (profile.role === 'admin' || profile.role === 'super_admin') &&
              profile.ranges['data.read']?.includes('all') &&
              (!filters.submission_id || filters.owner_id)
                ? '查询范围：当前获准范围；提交者条件可进一步缩小范围。'
                : '查询范围：仅当前账号提交的记录。'
            }
            total={
              !records.isFetching && !records.isError
                ? records.data?.total
                : undefined
            }
            unit="数据记录"
          />
          <Button
            variant="outline"
            disabled={busy || records.isFetching}
            onClick={() => void records.refetch()}
          >
            刷新数据记录
          </Button>
          {records.isPending || records.isFetching ? (
            <p role="status">正在读取数据记录…</p>
          ) : records.isError ? (
            <p role="alert">
              {dataError(records.error) ?? publicError(records.error)}
            </p>
          ) : (
            <>
              {records.data.items.length === 0 && (
                <p>
                  {records.data.total === 0
                    ? '当前条件下没有数据记录。'
                    : '当前页没有数据记录，请翻页或刷新列表核对。'}
                </p>
              )}
              <ul className="space-y-3">
                {records.data.items.map((v) => (
                  <li key={v.id} className="rounded-md border p-3">
                    <Link
                      className="break-all text-sm underline"
                      to={`/data/${v.id}`}
                    >
                      {v.id}
                    </Link>
                    <p className="break-all text-xs">
                      类型：{v.type_id} · 提交者：{v.owner_id} · UTC：
                      {v.created_at}
                    </p>
                    <p className="break-all text-xs">
                      提交编号：{v.submission_id}
                    </p>
                    <pre className="overflow-auto text-xs">
                      {JSON.stringify(v.projection, null, 2)}
                    </pre>
                  </li>
                ))}
              </ul>
              <MetadataPagination
                label="数据分页"
                page={page}
                pageSize={20}
                total={records.data.total}
                disabled={busy || records.isFetching}
                onPage={setPage}
              />
            </>
          )}
        </section>
      )}
      <StatisticsPanel profile={profile} kind="records" />
    </main>
  );
}
