import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { hasScope, type Profile } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { auditPageSchema } from './token-contracts';
import { MetadataPagination } from './metadata-pagination';

export function AuditPage() {
  const profile = useOutletContext<Profile>();
  const { session, busy } = useApplication();
  const [page, setPage] = useState(1);
  const allowed =
    profile.role === 'super_admin' &&
    hasScope(profile, 'audit.read') &&
    profile.ranges['audit.read']?.includes('all');
  const events = useQuery({
    queryKey: ['identity', 'audit', page],
    enabled: Boolean(allowed),
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/security/audit-events',
        params: { page, page_size: 20 },
        signal,
        schema: auditPageSchema.refine(
          (value) => value.page === page && value.page_size === 20,
        ),
      }),
  });
  if (!allowed)
    return (
      <p role="alert" className="notice mt-8">
        仅有全局审计查看权限的超级管理员可查看安全审计。
      </p>
    );
  return (
    <main className="mt-8 space-y-6" aria-busy={events.isFetching}>
      <div>
        <p className="eyebrow">安全记录</p>
        <h1 className="text-3xl font-semibold">安全审计</h1>
      </div>
      <p className="notice">
        只读查看最小审计元数据，不提供修改、删除或原始敏感详情。
      </p>
      <section className="panel">
        <div className="mb-5 flex items-center justify-between gap-3">
          <h2 className="font-semibold">审计记录</h2>
          <Button
            variant="outline"
            size="sm"
            disabled={busy || events.isFetching}
            onClick={() => {
              void events.refetch();
            }}
          >
            刷新审计
          </Button>
        </div>
        {events.isPending || events.isFetching ? (
          <p role="status">正在读取审计…</p>
        ) : events.isError ? (
          <p role="alert">{publicError(events.error)}</p>
        ) : (
          <>
            {events.data.items.length === 0 ? (
              <p className="py-6 text-sm text-muted-foreground">
                当前页没有审计记录。
              </p>
            ) : (
              <ul className="divide-y divide-border">
                {events.data.items.map((item) => (
                  <li key={item.id} className="space-y-3 py-5 text-sm">
                    <p className="break-all font-medium">
                      {item.action} · {item.outcome}
                    </p>
                    <p className="break-all text-xs text-muted-foreground">
                      发生时间（UTC）：{item.occurred_at}
                      <br />
                      操作主体：{item.actor_type} · {item.actor_id ?? '无'}
                      <br />
                      目标：{item.target_id ?? '无'}
                      <br />
                      关联请求：{item.request_id ?? '无'}
                      <br />
                      记录：{item.id}
                    </p>
                  </li>
                ))}
              </ul>
            )}
            <MetadataPagination
              label="审计分页"
              page={events.data.page}
              total={events.data.total}
              pageSize={events.data.page_size}
              disabled={busy || events.isFetching}
              onPage={setPage}
            />
          </>
        )}
      </section>
    </main>
  );
}
