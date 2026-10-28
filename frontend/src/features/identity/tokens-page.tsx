import { permitsDevice } from '@/features/devices/contracts';
import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext, useParams } from 'react-router';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { hasScope, type Profile } from '@/features/auth/profile';
import { publicError, uncertainWrite } from '@/features/auth/feedback';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { ApiError } from '@/lib/http';
import { userSchema, visibleTarget, type UserMetadata } from './contracts';
import { tokenPageSchema } from './token-contracts';
import { IssueToken } from './issue-token';
import { RevealToken } from './reveal-token';
import { MetadataPagination } from './metadata-pagination';

export function TokensPage() {
  const profile = useOutletContext<Profile>();
  return <TokenList profile={profile} />;
}
export function UserTokensPage() {
  const profile = useOutletContext<Profile>();
  const { id } = useParams();
  const { session, busy } = useApplication();
  const enabled =
    z.string().uuid().safeParse(id).success &&
    hasScope(profile, 'user.read') &&
    hasScope(profile, 'token.read');
  const user = useQuery({
    queryKey: ['identity', 'user', id],
    enabled,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/users/${id}`,
        schema: userSchema.refine((value) => value.id === id),
        signal,
      }),
  });
  if (!enabled)
    return (
      <p role="alert" className="notice mt-8">
        无效用户编号或没有 Token 查看权限。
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
          disabled={busy || user.isFetching}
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
    !visibleTarget(profile, user.data, 'token.read')
  )
    return (
      <p role="alert" className="notice mt-8">
        该用户不在 Token 可见范围内。
      </p>
    );
  return <TokenList key={user.data.id} profile={profile} target={user.data} />;
}
function TokenList({
  profile,
  target,
}: {
  profile: Profile;
  target?: UserMetadata;
}) {
  const { session, queries, busy, setNotice } = useApplication();
  const owner = target ?? {
    id: profile.id,
    role_code: profile.role,
    principal_type: profile.principal_type,
  };
  const allowed = visibleTarget(profile, owner, 'token.read');
  const canIssue =
    visibleTarget(profile, owner, 'token.issue') &&
    profile.actions.includes('profile.read') &&
    (!target || target.status === 'active');
  const canRevoke = visibleTarget(profile, owner, 'token.revoke');
  const base = `/users/${owner.id}/tokens`;
  const [page, setPage] = useState(1);
  const [issuing, setIssuing] = useState(false);
  const [checking, setChecking] = useState(false);
  const [selection, setSelection] = useState<{
    item: z.infer<typeof tokenPageSchema>['items'][number];
    snapshot: z.infer<typeof tokenPageSchema> | undefined;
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
    queryKey: ['identity', 'tokens', owner.id, page],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: base,
        params: { page, page_size: 20 },
        signal,
        schema: tokenPageSchema.refine(
          (value) =>
            value.page === page &&
            value.page_size === 20 &&
            value.items.every((item) => item.user_id === owner.id),
        ),
      }),
  });
  const selected =
    !entries.isFetching &&
    entries.isSuccess &&
    selection?.snapshot === entries.data &&
    selection?.readAt === entries.dataUpdatedAt
      ? selection?.item
      : undefined;
  function setSelected(
    item?: z.infer<typeof tokenPageSchema>['items'][number],
  ) {
    setSelection(
      item
        ? { item, snapshot: entries.data, readAt: entries.dataUpdatedAt }
        : undefined,
    );
  }
  async function reread() {
    setSelected(undefined);
    setIssuing(false);
    setChecking(true);
    await queries.invalidateQueries({
      queryKey: ['identity', 'tokens', owner.id],
      refetchType: 'none',
    });
    const result = await entries.refetch();
    if (alive.current && result.isSuccess) {
      setUncertain(false);
      setChecking(false);
    }
  }
  async function revoke() {
    if (!selected || uncertain || !canRevoke || entries.isFetching) return;
    await operation.run(async () => {
      try {
        await session.request({
          method: 'DELETE',
          path: `${base}/${selected.id}`,
          schema: z.object({}),
        });
        if (alive.current) {
          setNotice('目标 API Token 已撤销。登录会话保持不变。');
          await reread();
        }
      } catch (error: unknown) {
        if (
          alive.current &&
          (uncertainWrite(error) ||
            (error instanceof ApiError && error.code === 'REQUEST_CANCELLED'))
        )
          setUncertain(true);
        throw error;
      }
    });
  }
  if (!allowed)
    return (
      <p role="alert" className="notice mt-8">
        当前账号没有 Token 查看权限。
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
        <p className="eyebrow">API 访问凭据</p>
        <h1 className="text-3xl font-semibold">
          {target ? '用户 API Token' : '我的 API Token'}
        </h1>
        {target && (
          <p className="mt-3 break-all text-sm text-muted-foreground">
            {target.display_name} · {target.username}
          </p>
        )}
      </div>
      {target?.device_managed && permitsDevice(profile) && (
        <Link className="nav-item" to={`/devices/${target.id}`}>
          返回设备资料
        </Link>
      )}
      {target?.device_managed && (
        <p className="notice">
          设备专属主体；凭据签发与撤销仅限具备设备管理权限的超级管理员。
        </p>
      )}
      {issuing && canIssue ? (
        <IssueToken
          owner={owner.id}
          actor={profile.id}
          actions={profile.actions.filter(
            (action) =>
              (!action.startsWith('data.claim') ||
                profile.ranges[action]?.includes('self')) &&
              (!action.startsWith('task.') ||
                (target?.device_managed === true &&
                  permitsDevice(profile, 'device.manage') &&
                  profile.ranges[action]?.includes(
                    action === 'task.pull' || action === 'task.execute'
                      ? 'machine'
                      : 'all',
                  ))) &&
              (action !== 'device.heartbeat' ||
                (target?.device_managed === true &&
                  permitsDevice(profile, 'device.manage') &&
                  profile.ranges[action]?.includes('machine'))),
          )}
          onClose={reread}
        />
      ) : (
        <>
          {canIssue && (
            <Button
              disabled={
                busy ||
                checking ||
                entries.isError ||
                (entries.isFetching && !entries.isPending) ||
                Boolean(selected) ||
                uncertain
              }
              onClick={() => setIssuing(true)}
            >
              签发 Token
            </Button>
          )}
          {operation.message && (
            <p role="alert" className="notice">
              {operation.message}
            </p>
          )}
          {uncertain ? (
            <section className="panel space-y-4">
              <p role="alert">
                撤销结果尚未确认，请先刷新 Token 核对，不要重复提交。
              </p>
              <Button
                disabled={busy || entries.isFetching}
                onClick={() => {
                  void reread();
                }}
              >
                刷新 Token 核对
              </Button>
            </section>
          ) : selected ? (
            <section className="panel space-y-4">
              <h2 className="font-semibold">确认撤销 Token</h2>
              <p className="notice break-all">
                {selected.name}：撤销不可恢复，调用方将失去此凭据的访问权限。
              </p>
              <div className="flex gap-3">
                <Button
                  disabled={operation.pending}
                  onClick={() => {
                    void revoke();
                  }}
                >
                  {operation.pending ? '正在撤销…' : '确认撤销 Token'}
                </Button>
                <Button
                  variant="outline"
                  disabled={operation.pending}
                  onClick={() => setSelected(undefined)}
                >
                  取消撤销 Token
                </Button>
              </div>
            </section>
          ) : null}
          <section className="panel">
            <div className="mb-5 flex items-center justify-between gap-3">
              <h2 className="font-semibold">Token 列表</h2>
              <Button
                variant="outline"
                size="sm"
                disabled={
                  entries.isFetching || busy || Boolean(selected) || uncertain
                }
                onClick={() => {
                  void reread();
                }}
              >
                刷新 Token
              </Button>
            </div>
            {entries.isPending || entries.isFetching ? (
              <p role="status">正在读取 Token…</p>
            ) : entries.isError ? (
              <p role="alert">{publicError(entries.error)}</p>
            ) : (
              <>
                {entries.data.items.length === 0 ? (
                  <p className="py-6 text-sm text-muted-foreground">
                    当前页没有 API Token。
                  </p>
                ) : (
                  <ul className="divide-y divide-border">
                    {entries.data.items.map((item) => (
                      <li key={item.id} className="space-y-3 py-5">
                        <div className="flex flex-wrap items-center justify-between gap-3">
                          <span className="break-all text-sm font-medium">
                            {item.name} ·{' '}
                            {item.revoked_at ? '已撤销' : '未撤销'}
                          </span>
                          {canRevoke && !item.revoked_at && (
                            <Button
                              variant="outline"
                              size="sm"
                              disabled={busy || Boolean(selected) || uncertain}
                              onClick={() => setSelected(item)}
                            >
                              撤销此 Token
                            </Button>
                          )}
                        </div>
                        <p className="break-all font-mono text-xs text-muted-foreground">
                          {item.id}
                        </p>
                        {profile.role === 'super_admin' &&
                          item.revealable &&
                          !item.revoked_at && (
                            <RevealToken ownerId={owner.id} item={item} />
                          )}
                        <p className="break-all text-xs text-muted-foreground">
                          权限：{item.scopes.join('、')}
                          <br />
                          有效期（UTC）：{item.expires_at}
                          <br />
                          签发者：{item.created_by}
                        </p>
                      </li>
                    ))}
                  </ul>
                )}
                <p className="mt-4 text-xs text-muted-foreground">
                  列表本身只含元数据；超级管理员可对新签发且未过期、未撤销的
                  Token
                  点“查看原文”（每次查看都会记入审计）。“未撤销”不保证仍在有效期内，实际访问由服务端判断。
                </p>
                <MetadataPagination
                  label="Token分页"
                  page={entries.data.page}
                  total={entries.data.total}
                  pageSize={entries.data.page_size}
                  disabled={
                    entries.isFetching || busy || Boolean(selected) || uncertain
                  }
                  onPage={setPage}
                />
              </>
            )}
          </section>
        </>
      )}
    </main>
  );
}
