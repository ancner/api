import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { useReauth } from '@/features/auth/reauth';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { formatTime, typeIndex, useAllTypes } from '@/features/data/hooks';
import { recordSchema } from '@/features/data/contracts';
import { Button } from '@/components/ui/button';
import { ApiError } from '@/lib/http';
import { setPublication } from './api';
import { claimError, permitsClaim, publicationPageSchema } from './contracts';

const PAGE_SIZE = 20;

function RecordSummary({ id }: { id: string }) {
  const { session } = useApplication();
  const record = useQuery({
    queryKey: ['data', 'publication-record', id],
    staleTime: 60_000,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/data-records/${id}`,
        signal,
        schema: recordSchema,
      }),
  });
  if (!record.data)
    return <span className="text-muted-foreground">{id.slice(0, 8)}…</span>;
  const text = Object.entries(record.data.projection)
    .map(([k, v]) => `${k}：${String(v)}`)
    .join('  ');
  return (
    <Link to={`/data/${id}`} className="hover:text-primary hover:underline">
      {text || id.slice(0, 8) + '…'}
    </Link>
  );
}

export function PublicationsPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { session, queries } = useApplication();
  const { withReauth, dialog } = useReauth();
  const types = useAllTypes(profile);
  const typeMap = typeIndex(types.data);
  const [page, setPage] = useState(1);
  const [typeId, setTypeId] = useState('');
  const [status, setStatus] = useState('');
  const [pending, setPending] = useState<string>();
  const [message, setMessage] = useState<string>();
  const allowed = permitsClaim(profile, 'data.publish.manage');
  const rows = useQuery({
    queryKey: ['data', authority, 'publications', typeId, status, page],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-publications',
        signal,
        params: {
          ...(typeId ? { type_id: typeId } : {}),
          ...(status ? { status } : {}),
          page,
          page_size: PAGE_SIZE,
        },
        schema: publicationPageSchema.refine(
          (v) => v.page === page && v.page_size === PAGE_SIZE,
        ),
      }),
  });
  if (!allowed) return <p role="alert">当前账号没有发布管理权限。</p>;

  async function toggle(
    recordId: string,
    revision: number,
    to: 'published' | 'withdrawn',
  ) {
    setPending(recordId);
    setMessage(undefined);
    try {
      await withReauth(() => setPublication(session, recordId, to, revision));
      await queries.invalidateQueries({
        queryKey: ['data', authority, 'publications'],
      });
    } catch (error) {
      setMessage(
        error instanceof ApiError && error.code === 'REAUTH_CANCELLED'
          ? '已取消验证，操作未执行。'
          : claimError(error),
      );
    } finally {
      setPending(undefined);
    }
  }
  const total = rows.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  return (
    <main className="space-y-5">
      <div>
        <h1 className="page-title">发布管理</h1>
        <p className="page-desc">
          发布后的数据才可被他人领取。要发布新数据，请到“数据列表”勾选记录后点“发布选中”。
        </p>
      </div>
      {message && (
        <p role="alert" className="notice text-destructive">
          {message}
        </p>
      )}
      <section className="panel !p-0 overflow-hidden">
        <div className="flex flex-wrap items-center gap-3 border-b border-border p-4">
          <select
            aria-label="按数据模型筛选"
            className="select"
            value={typeId}
            onChange={(e) => {
              setTypeId(e.target.value);
              setPage(1);
            }}
          >
            <option value="">全部模型</option>
            {(types.data ?? []).map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}
              </option>
            ))}
          </select>
          <select
            aria-label="按状态筛选"
            className="select"
            value={status}
            onChange={(e) => {
              setStatus(e.target.value);
              setPage(1);
            }}
          >
            <option value="">全部状态</option>
            <option value="published">已发布</option>
            <option value="withdrawn">已撤回</option>
          </select>
          <span className="text-sm text-muted-foreground">共 {total} 条</span>
        </div>
        {rows.isPending ? (
          <p role="status" className="p-6 text-sm text-muted-foreground">
            正在读取…
          </p>
        ) : rows.isError ? (
          <p role="alert" className="p-6">
            {claimError(rows.error)}
          </p>
        ) : rows.data.items.length === 0 ? (
          <p className="p-10 text-center text-sm text-muted-foreground">
            还没有发布记录。
          </p>
        ) : (
          <div className="table-wrap !rounded-none !border-0">
            <table className="data-table">
              <thead>
                <tr>
                  <th>数据</th>
                  <th>数据模型</th>
                  <th>状态</th>
                  <th>更新时间</th>
                  <th />
                </tr>
              </thead>
              <tbody>
                {rows.data.items.map((row) => (
                  <tr key={row.record_id}>
                    <td className="max-w-sm truncate">
                      <RecordSummary id={row.record_id} />
                    </td>
                    <td>
                      <span className="badge badge-primary">
                        {typeMap.get(row.type_id)?.name ??
                          row.type_id.slice(0, 8)}
                      </span>
                    </td>
                    <td>
                      <span
                        className={
                          row.status === 'published'
                            ? 'badge badge-success'
                            : 'badge badge-warning'
                        }
                      >
                        {row.status === 'published' ? '已发布' : '已撤回'}
                      </span>
                    </td>
                    <td className="whitespace-nowrap text-muted-foreground">
                      {formatTime(row.updated_at)}
                    </td>
                    <td className="text-right">
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={pending === row.record_id}
                        onClick={() =>
                          void toggle(
                            row.record_id,
                            row.revision,
                            row.status === 'published'
                              ? 'withdrawn'
                              : 'published',
                          )
                        }
                      >
                        {row.status === 'published' ? '撤回' : '重新发布'}
                      </Button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {total > 0 && (
          <nav
            aria-label="发布分页"
            className="flex items-center justify-between gap-3 border-t border-border p-4"
          >
            <p className="text-xs text-muted-foreground">
              第 {page} / {pages} 页
            </p>
            <div className="flex gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={page <= 1}
                onClick={() => setPage(page - 1)}
              >
                上一页
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={page >= pages}
                onClick={() => setPage(page + 1)}
              >
                下一页
              </Button>
            </div>
          </nav>
        )}
      </section>
      {dialog}
    </main>
  );
}
