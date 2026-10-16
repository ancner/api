import { useCallback, useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext, useParams } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { payloadSchema } from '@/features/data/contracts';
import { Button } from '@/components/ui/button';
import { claimError, claimSchema, identifier, permitsClaim } from './contracts';

export function ClaimPage() {
  const { id } = useParams();
  const profile = useOutletContext<Profile>();
  return <ClaimView key={id} id={id} profile={profile} />;
}
function ClaimView({
  id,
  profile,
}: {
  id: string | undefined;
  profile: Profile;
}) {
  const authority = useDataBoundary(profile);
  const { session } = useApplication();
  const valid = identifier.safeParse(id).success;
  const read = valid && permitsClaim(profile, 'data.claim.read');
  const raw = valid && permitsClaim(profile, 'data.claim.payload.read');
  const row = useQuery({
    queryKey: ['data', authority, 'claim', id],
    enabled: read,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/data-claims/${id}`,
        signal,
        schema: claimSchema.refine((v) => v.id === id),
      }),
  });
  if (!read && !raw)
    return <p role="alert">无效领取记录编号或没有领取查看权限。</p>;
  return (
    <main className="mt-8 space-y-5">
      <h1 className="text-3xl font-semibold">领取详情</h1>
      <Link className="nav-item" to="/claims">
        返回我的领取
      </Link>
      <p className="break-all">领取记录编号：{id}</p>
      {read &&
        (row.isPending ? (
          <p role="status">正在读取领取详情…</p>
        ) : row.isError ? (
          <p role="alert">{claimError(row.error)}</p>
        ) : (
          <section className="panel space-y-3">
            <p className="break-all">领取编号：{row.data.request_id}</p>
            <p className="break-all">类型：{row.data.type_id}</p>
            <p>UTC：{row.data.created_at}</p>
            {row.data.outcome === 'allocated' ? (
              <>
                <p>
                  已永久分配；归属不会因凭据更换、源提交者停用或类型暂停而转移。
                </p>
                <p className="break-all">数据记录编号：{row.data.record_id}</p>
              </>
            ) : (
              <p>本次未分配，结果永久保留；不代表全局没有数据。</p>
            )}
          </section>
        ))}
      {raw &&
        (!read || (row.isSuccess && row.data.outcome === 'allocated')) && (
          <ClaimOriginal id={id!} />
        )}
    </main>
  );
}
function ClaimOriginal({ id }: { id: string }) {
  const { session, busy } = useApplication();
  const operation = useSecretOperation();
  const [original, setOriginal] = useState<string>();
  const [message, setMessage] = useState<string>();
  const epoch = useRef(0);
  const alive = useRef(true);
  const controller = useRef<AbortController | undefined>(undefined);
  const cancelPending = useCallback(() => {
    epoch.current++;
    controller.current?.abort();
    controller.current = undefined;
  }, []);
  const clear = useCallback(() => {
    cancelPending();
    setOriginal(undefined);
    setMessage(undefined);
  }, [cancelPending]);
  useEffect(() => {
    alive.current = true;
    function hide() {
      if (document.visibilityState === 'hidden') clear();
    }
    document.addEventListener('visibilitychange', hide);
    return () => {
      alive.current = false;
      cancelPending();
      document.removeEventListener('visibilitychange', hide);
    };
  }, [clear, cancelPending]);
  async function read() {
    clear();
    const current = epoch.current;
    const abort = new AbortController();
    controller.current = abort;
    await operation.run(async () => {
      try {
        const value = await session.request({
          method: 'GET',
          path: `/data-claims/${id}/payload`,
          signal: abort.signal,
          schema: payloadSchema,
        });
        if (
          alive.current &&
          current === epoch.current &&
          document.visibilityState !== 'hidden'
        )
          setOriginal(JSON.stringify(value, null, 2));
      } catch (error) {
        if (alive.current && current === epoch.current)
          setMessage(claimError(error));
      }
    });
  }
  return (
    <section className="panel space-y-4">
      <h2 className="text-xl font-semibold">领取数据原文</h2>
      <p>
        仅本人已分配数据，需独立权限和近期密码验证；每次读取记录审计。离开或隐藏标签页即清除。
      </p>
      <Link className="nav-item" to="/account">
        前往验证当前密码
      </Link>
      {(message ?? operation.message) && (
        <p role="alert">{message ?? operation.message}</p>
      )}
      {original === undefined ? (
        <Button disabled={busy} onClick={() => void read()}>
          查看领取原文
        </Button>
      ) : (
        <pre
          aria-label="领取原文"
          className="overflow-auto whitespace-pre-wrap break-all"
        >
          {original}
        </pre>
      )}
      <Button variant="outline" onClick={clear}>
        隐藏并清除领取原文
      </Button>
    </section>
  );
}
