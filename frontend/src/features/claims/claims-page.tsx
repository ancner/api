import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useNavigate, useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { MetadataPagination } from '@/features/identity/metadata-pagination';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { ListSummary } from '@/features/data/list-summary';
import { StatisticsPanel } from '@/features/data/statistics-panel';
import { ClaimForm } from './claim-form';
import {
  claimError,
  claimFilters,
  claimPageSchema,
  identifier,
  permitsClaim,
} from './contracts';

export function ClaimsPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { session, busy } = useApplication();
  const navigate = useNavigate();
  const [page, setPage] = useState(1);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [message, setMessage] = useState<string>();
  const read = permitsClaim(profile, 'data.claim.read');
  const raw = permitsClaim(profile, 'data.claim.payload.read');
  const rows = useQuery({
    queryKey: ['data', authority, 'claims', filters, page],
    enabled: read,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-claims',
        params: { ...filters, page, page_size: 20 },
        signal,
        schema: claimPageSchema.refine(
          (v) =>
            v.page === page &&
            v.page_size === 20 &&
            v.items.every(
              (row) =>
                (!filters.type_id || row.type_id === filters.type_id) &&
                (!filters.request_id || row.request_id === filters.request_id),
            ),
        ),
      }),
  });
  if (!read && !raw && !permitsClaim(profile, 'data.claim'))
    return <p role="alert">当前账号没有领取相关权限。</p>;
  return (
    <main className="mt-8 space-y-6">
      <h1 className="text-3xl font-semibold">我的领取</h1>
      <ClaimForm
        profile={profile}
        onSaved={() => {
          if (read) void rows.refetch();
        }}
      />
      {(read || raw) && (
        <section className="panel space-y-4">
          <h2 className="text-xl font-semibold">按领取记录编号打开</h2>
          <form
            className="space-y-3"
            onSubmit={(e) => {
              e.preventDefault();
              const id = String(
                new FormData(e.currentTarget).get('id') ?? '',
              ).trim();
              if (!identifier.safeParse(id).success) {
                setMessage('请输入有效的领取记录编号。');
                return;
              }
              navigate(`/claims/${id}`);
            }}
          >
            <Field
              id="claim-open-id"
              name="id"
              label="领取记录编号"
              disabled={busy}
            />
            <Button type="submit" disabled={busy}>
              打开领取记录
            </Button>
          </form>
        </section>
      )}
      {message && <p role="alert">{message}</p>}
      {read && (
        <section className="panel space-y-4">
          <h2 className="text-xl font-semibold">自身领取记录</h2>
          <p>
            仅显示当前账号的终态，包括本次未分配；管理员也不能查询他人领取记录。
          </p>
          <form
            className="grid gap-3 sm:grid-cols-2"
            onReset={() => {
              setMessage(undefined);
              setFilters({});
              setPage(1);
            }}
            onSubmit={(e) => {
              e.preventDefault();
              const checked = claimFilters.safeParse(
                Object.fromEntries(
                  Array.from(new FormData(e.currentTarget).entries())
                    .map(([k, v]) => [k, String(v).trim()])
                    .filter(([, v]) => v),
                ),
              );
              if (!checked.success) {
                setMessage('筛选编号必须是UUIDv4。');
                return;
              }
              setMessage(undefined);
              setPage(1);
              setFilters(checked.data);
            }}
          >
            <Field
              id="claims-filter-type"
              name="type_id"
              label="筛选领取类型编号"
              disabled={busy}
            />
            <Field
              id="claims-filter-request"
              name="request_id"
              label="核对历史领取编号"
              disabled={busy}
            />
            <Button type="submit" disabled={busy}>
              查询自身领取记录
            </Button>
            <Button type="reset" variant="outline" disabled={busy}>
              重置领取筛选
            </Button>
          </form>
          <ListSummary
            filters={filters}
            labels={{ type_id: '类型编号', request_id: '请求编号' }}
            scope="查询范围：仅当前账号的永久领取请求终态；本次未分配不表示全局无库存。"
            total={
              !rows.isFetching && !rows.isError ? rows.data?.total : undefined
            }
            unit="领取请求"
          />
          <Button
            variant="outline"
            disabled={busy || rows.isFetching}
            onClick={() => void rows.refetch()}
          >
            刷新领取记录
          </Button>
          {rows.isPending || rows.isFetching ? (
            <p role="status">正在读取领取记录…</p>
          ) : rows.isError ? (
            <p role="alert">{claimError(rows.error)}</p>
          ) : (
            <>
              {rows.data.items.length === 0 && (
                <p>
                  {rows.data.total === 0
                    ? '当前条件下没有领取记录。'
                    : '当前页没有领取记录，请翻页或刷新列表核对。'}
                </p>
              )}
              <ul className="space-y-3">
                {rows.data.items.map((row) => (
                  <li className="rounded-md border p-3" key={row.id}>
                    <Link
                      className="break-all underline"
                      to={`/claims/${row.id}`}
                    >
                      {row.id}
                    </Link>
                    <p>
                      {row.outcome === 'allocated'
                        ? '已永久分配'
                        : '本次未分配'}
                    </p>
                    <p className="break-all text-xs">
                      类型：{row.type_id} · 领取编号：{row.request_id}
                    </p>
                    <p className="text-xs">UTC：{row.created_at}</p>
                  </li>
                ))}
              </ul>
              <MetadataPagination
                label="领取分页"
                page={page}
                pageSize={20}
                total={rows.data.total}
                disabled={busy || rows.isFetching}
                onPage={setPage}
              />
            </>
          )}
        </section>
      )}
      <StatisticsPanel profile={profile} kind="claims" />
    </main>
  );
}
