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
import {
  claimError,
  identifier,
  permitsClaim,
  publicationFilters,
  publicationPageSchema,
} from './contracts';

export function PublicationsPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { session, busy } = useApplication();
  const navigate = useNavigate();
  const [page, setPage] = useState(1);
  const [filters, setFilters] = useState<Record<string, string>>({});
  const [message, setMessage] = useState<string>();
  const allowed = permitsClaim(profile, 'data.publish.manage');
  const rows = useQuery({
    queryKey: ['data', authority, 'publications', filters, page],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-publications',
        signal,
        params: { ...filters, page, page_size: 20 },
        schema: publicationPageSchema.refine(
          (v) =>
            v.page === page &&
            v.page_size === 20 &&
            v.items.every(
              (row) =>
                (!filters.type_id || row.type_id === filters.type_id) &&
                (!filters.status || row.status === filters.status),
            ),
        ),
      }),
  });
  if (!allowed) return <p role="alert">当前账号没有发布管理权限。</p>;
  return (
    <main className="mt-8 space-y-6">
      <h1 className="text-3xl font-semibold">发布管理</h1>
      <p>
        明确发布后可被其他账号永久领取；同一业务内容的首次代表记录永久固定。
      </p>
      <Link className="nav-item" to="/account">
        前往验证当前密码
      </Link>
      <section className="panel space-y-4">
        <h2 className="text-xl font-semibold">管理一条源记录</h2>
        <form
          className="space-y-3"
          onSubmit={(e) => {
            e.preventDefault();
            const id = String(
              new FormData(e.currentTarget).get('id') ?? '',
            ).trim();
            if (!identifier.safeParse(id).success) {
              setMessage('请输入有效的数据记录编号。');
              return;
            }
            navigate(`/publications/${id}`);
          }}
        >
          <Field
            id="publication-record"
            name="id"
            label="待管理的数据记录编号"
            disabled={busy}
          />
          <Button type="submit" disabled={busy}>
            打开发布设置
          </Button>
        </form>
      </section>
      <section className="panel space-y-4">
        <h2 className="text-xl font-semibold">发布记录</h2>
        <form
          className="grid gap-3 sm:grid-cols-2"
          onReset={() => {
            setMessage(undefined);
            setFilters({});
            setPage(1);
          }}
          onSubmit={(e) => {
            e.preventDefault();
            const checked = publicationFilters.safeParse(
              Object.fromEntries(
                Array.from(new FormData(e.currentTarget).entries())
                  .map(([k, v]) => [k, String(v).trim()])
                  .filter(([, v]) => v),
              ),
            );
            if (!checked.success) {
              setMessage('请检查类型编号和发布状态。');
              return;
            }
            setMessage(undefined);
            setPage(1);
            setFilters(checked.data);
          }}
        >
          <Field
            id="publications-filter-type"
            name="type_id"
            label="筛选发布类型编号"
            disabled={busy}
          />
          <label className="space-y-2 text-sm">
            发布状态
            <select
              className="h-10 w-full rounded-md border bg-background px-3"
              name="status"
              disabled={busy}
            >
              <option value="">全部</option>
              <option value="published">已发布</option>
              <option value="withdrawn">已撤回</option>
            </select>
          </label>
          <Button type="submit" disabled={busy}>
            查询发布记录
          </Button>
          <Button type="reset" variant="outline" disabled={busy}>
            重置发布筛选
          </Button>
        </form>
        {message && <p role="alert">{message}</p>}
        <ListSummary
          filters={filters}
          labels={{ type_id: '类型编号', status: '发布状态' }}
          scope="查询范围：当前获准管理的发布记录；已发布不等于尚未领取。"
          total={
            !rows.isFetching && !rows.isError ? rows.data?.total : undefined
          }
          unit="发布记录"
        />
        <Button
          variant="outline"
          disabled={busy || rows.isFetching}
          onClick={() => void rows.refetch()}
        >
          刷新发布记录
        </Button>
        {rows.isPending || rows.isFetching ? (
          <p role="status">正在读取发布记录…</p>
        ) : rows.isError ? (
          <p role="alert">{claimError(rows.error)}</p>
        ) : (
          <>
            {!rows.data.items.length && (
              <p>
                {rows.data.total === 0
                  ? '当前条件下没有发布记录。'
                  : '当前页没有发布记录，请翻页或刷新列表核对。'}
              </p>
            )}
            <ul className="space-y-3">
              {rows.data.items.map((row) => (
                <li className="rounded-md border p-3" key={row.record_id}>
                  <Link
                    className="break-all underline"
                    to={`/publications/${row.record_id}`}
                  >
                    {row.record_id}
                  </Link>
                  <p>
                    {row.status === 'published' ? '已发布' : '已撤回'} · 版本{' '}
                    {row.revision}
                  </p>
                  <p className="break-all text-xs">
                    类型：{row.type_id} · UTC：{row.updated_at}
                  </p>
                </li>
              ))}
            </ul>
            <MetadataPagination
              label="发布分页"
              page={page}
              pageSize={20}
              total={rows.data.total}
              disabled={busy || rows.isFetching}
              onPage={setPage}
            />
          </>
        )}
      </section>
      <StatisticsPanel profile={profile} kind="publications" />
    </main>
  );
}
