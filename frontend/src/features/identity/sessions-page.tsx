import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext, useParams } from 'react-router';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { ApiError } from '@/lib/http';
import { hasScope, type Profile } from '@/features/auth/profile';
import { publicError, uncertainWrite } from '@/features/auth/feedback';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import {
  sessionPageSchema,
  userSchema,
  visibleTarget,
  type UserMetadata,
} from './contracts';

export function SessionsPage() {
  const profile = useOutletContext<Profile>();
  return <SessionList profile={profile} />;
}
export function UserSessionsPage() {
  const profile = useOutletContext<Profile>();
  const { id } = useParams();
  const { session, busy } = useApplication();
  const valid = z.string().uuid().safeParse(id).success;
  const enabled =
    valid &&
    hasScope(profile, 'user.read') &&
    hasScope(profile, 'session.read');
  const user = useQuery({
    queryKey: ['identity', 'user', id],
    enabled,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/users/${id}`,
        schema: userSchema,
        signal,
      }),
  });
  if (!enabled)
    return (
      <p role="alert" className="notice mt-8">
        无效用户编号或没有会话查看权限。
      </p>
    );
  if (user.isPending)
    return (
      <p role="status" className="mt-8">
        正在读取目标用户…
      </p>
    );
  if (user.isError)
    return (
      <section className="panel mt-8 space-y-4">
        <p role="alert">{publicError(user.error)}</p>
        <Button
          variant="outline"
          disabled={user.isFetching || busy}
          onClick={() => {
            void user.refetch();
          }}
        >
          重新读取目标用户
        </Button>
      </section>
    );
  if (
    !visibleTarget(profile, user.data) ||
    !visibleTarget(profile, user.data, 'session.read')
  )
    return (
      <p role="alert" className="notice mt-8">
        该用户不在会话可见范围内。
      </p>
    );
  return (
    <SessionList key={user.data.id} profile={profile} target={user.data} />
  );
}
function SessionList({
  profile,
  target,
}: {
  profile: Profile;
  target?: UserMetadata;
}) {
  const { session, queries, setNotice, busy } = useApplication();
  const owner = target ?? {
    id: profile.id,
    role_code: profile.role,
    principal_type: profile.principal_type,
  };
  const allowed = visibleTarget(profile, owner, 'session.read');
  const base = target ? `/users/${target.id}/sessions` : '/me/sessions';
  const [page, setPage] = useState(1);
  const [selection, setSelection] = useState<{
    item: z.infer<typeof sessionPageSchema>['items'][number];
    snapshot: z.infer<typeof sessionPageSchema> | undefined;
    readAt: number;
  }>();
  const [uncertain, setUncertain] = useState(false);
  const operation = useSecretOperation();
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const entries = useQuery({
    queryKey: ['identity', 'sessions', owner.id, base, page],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: base,
        params: { page, page_size: 20 },
        signal,
        schema: sessionPageSchema.refine(
          (value) =>
            value.page === page &&
            value.page_size === 20 &&
            (owner.id === profile.id ||
              value.items.every((item) => !item.is_current)),
        ),
      }),
  });
  const selected =
    !entries.isFetching &&
    selection?.snapshot === entries.data &&
    selection?.readAt === entries.dataUpdatedAt
      ? selection?.item
      : undefined;
  function setSelected(
    item?: z.infer<typeof sessionPageSchema>['items'][number],
  ) {
    setSelection(
      item
        ? { item, snapshot: entries.data, readAt: entries.dataUpdatedAt }
        : undefined,
    );
  }
  async function reread() {
    setSelected(undefined);
    await queries.invalidateQueries({
      queryKey: ['identity', 'sessions', owner.id],
      refetchType: 'none',
    });
    const result = await entries.refetch();
    if (alive.current && result.isSuccess) setUncertain(false);
  }
  async function revoke() {
    if (!selected || uncertain || entries.isFetching) return;
    const current = selected.is_current && owner.id === profile.id;
    await operation.run(async () => {
      try {
        await session.request({
          method: 'DELETE',
          path: `${base}/${selected.id}`,
          cookie: current,
          schema: z.object({}),
        });
        if (current) {
          setNotice('当前登录会话已撤销，请重新登录。');
          session.clear();
        } else if (alive.current) {
          setNotice('目标登录会话已撤销。');
          await reread();
        }
      } catch (error: unknown) {
        if (!alive.current) throw error;
        if (
          uncertainWrite(error) ||
          (error instanceof ApiError && error.code === 'REQUEST_CANCELLED')
        ) {
          if (current) {
            setNotice(
              '当前会话撤销结果尚未确认，本机登录已清除，请重新登录核对。',
            );
            session.clear();
          } else if (alive.current) setUncertain(true);
        }
        throw error;
      }
    });
  }
  if (!allowed)
    return (
      <p role="alert" className="notice mt-8">
        当前账号没有会话查看权限。
      </p>
    );
  return (
    <main
      className="mt-8 space-y-6"
      aria-busy={entries.isFetching || operation.pending}
    >
      {target && (
        <Link to={`/users/${target.id}`} className="text-sm underline">
          返回用户详情
        </Link>
      )}
      <div>
        <p className="eyebrow">登录安全</p>
        <h1 className="text-3xl font-semibold">
          {target ? '用户登录会话' : '我的登录会话'}
        </h1>
        {target && (
          <p className="mt-3 break-all text-sm text-muted-foreground">
            {target.display_name} · {target.username}
          </p>
        )}
      </div>
      {operation.message && (
        <p role="alert" className="notice">
          {operation.message}
        </p>
      )}
      {uncertain ? (
        <section className="panel space-y-4">
          <p role="alert">撤销结果尚未确认，请先刷新会话核对，不要重复提交。</p>
          <Button
            disabled={busy || entries.isFetching}
            onClick={() => {
              void reread();
            }}
          >
            刷新会话核对
          </Button>
        </section>
      ) : selected && !entries.isFetching && !entries.isError ? (
        <section className="panel space-y-4">
          <h2 className="font-semibold">确认撤销会话</h2>
          <p className="notice">
            {selected.is_current
              ? '这是当前登录，撤销成功后将退出本机。'
              : '该登录将失去访问权限。已撤销会话不会被恢复。'}
          </p>
          <div className="flex gap-3">
            <Button
              disabled={operation.pending}
              onClick={() => {
                void revoke();
              }}
            >
              {operation.pending ? '正在撤销…' : '确认撤销'}
            </Button>
            <Button
              variant="outline"
              disabled={operation.pending}
              onClick={() => setSelected(undefined)}
            >
              取消撤销
            </Button>
          </div>
        </section>
      ) : null}
      <section className="panel">
        <div className="mb-5 flex items-center justify-between gap-3">
          <h2 className="font-semibold">会话列表</h2>
          <Button
            variant="outline"
            size="sm"
            disabled={
              entries.isFetching || busy || Boolean(selected) || uncertain
            }
            onClick={() => {
              void entries.refetch();
            }}
          >
            刷新会话
          </Button>
        </div>
        {entries.isPending || entries.isFetching ? (
          <p role="status">正在读取会话…</p>
        ) : entries.isError ? (
          <p role="alert">{publicError(entries.error)}</p>
        ) : (
          <>
            {entries.data.items.length === 0 ? (
              <p className="py-6 text-sm text-muted-foreground">
                当前页没有登录会话。
              </p>
            ) : (
              <ul className="divide-y divide-border">
                {entries.data.items.map((item) => (
                  <li key={item.id} className="space-y-3 py-5">
                    <div className="flex flex-wrap items-center justify-between gap-3">
                      <span className="text-sm font-medium">
                        {item.is_current ? '当前登录' : '其他登录'} ·{' '}
                        {item.revoked_at ? '已撤销' : '未撤销'}
                      </span>
                      {visibleTarget(profile, owner, 'session.revoke') &&
                        !item.revoked_at && (
                          <Button
                            variant="outline"
                            size="sm"
                            disabled={busy || Boolean(selected) || uncertain}
                            onClick={() => setSelected(item)}
                          >
                            {item.is_current ? '撤销当前登录' : '撤销此登录'}
                          </Button>
                        )}
                    </div>
                    <p className="break-all font-mono text-xs text-muted-foreground">
                      {item.id}
                    </p>
                    <p className="break-all text-xs text-muted-foreground">
                      创建时间（UTC）：{item.created_at}
                      <br />
                      最长有效期（UTC）：{item.absolute_expires_at}
                    </p>
                  </li>
                ))}
              </ul>
            )}
            <nav
              aria-label="会话分页"
              className="mt-5 flex flex-wrap items-center justify-between gap-3 border-t border-border pt-5"
            >
              <p className="text-xs text-muted-foreground">
                第{entries.data.page}页 · 共{entries.data.total}项
              </p>
              <div className="flex gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={
                    page === 1 ||
                    entries.isFetching ||
                    busy ||
                    Boolean(selected) ||
                    uncertain
                  }
                  onClick={() => setPage(page - 1)}
                >
                  上一页
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={
                    page * entries.data.page_size >= entries.data.total ||
                    entries.isFetching ||
                    busy ||
                    Boolean(selected) ||
                    uncertain
                  }
                  onClick={() => setPage(page + 1)}
                >
                  下一页
                </Button>
              </div>
            </nav>
          </>
        )}
      </section>
    </main>
  );
}
