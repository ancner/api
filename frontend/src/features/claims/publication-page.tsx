import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext, useParams } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { allows } from '@/features/data/permissions';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { Button } from '@/components/ui/button';
import { ApiError } from '@/lib/http';
import {
  claimError,
  identifier,
  permitsClaim,
  publicationSchema,
  unknownWrite,
} from './contracts';

export function PublicationPage() {
  const { id } = useParams();
  const profile = useOutletContext<Profile>();
  return <PublicationView key={id} id={id} profile={profile} />;
}
function PublicationView({
  id,
  profile,
}: {
  id: string | undefined;
  profile: Profile;
}) {
  const authority = useDataBoundary(profile);
  const { session, busy } = useApplication();
  const operation = useSecretOperation();
  const alive = useRef(true);
  const [confirmed, setConfirmed] = useState(false);
  const [unknown, setUnknown] = useState<{ revision: number }>();
  const [stale, setStale] = useState(false);
  const [message, setMessage] = useState<string>();
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const allowed =
    identifier.safeParse(id).success &&
    permitsClaim(profile, 'data.publish.manage');
  const row = useQuery({
    queryKey: ['data', authority, 'publication', id],
    enabled: allowed,
    queryFn: async ({ signal }) => {
      try {
        return await session.request({
          method: 'GET',
          path: `/data-publications/${id}`,
          signal,
          schema: publicationSchema.refine((v) => v.record_id === id),
        });
      } catch (error) {
        if (
          error instanceof ApiError &&
          error.status === 404 &&
          error.code === 'RESOURCE_NOT_FOUND'
        )
          return null;
        throw error;
      }
    },
  });
  async function refresh() {
    setConfirmed(false);
    setMessage(undefined);
    const result = await row.refetch();
    if (!alive.current || !result.isSuccess) return;
    setStale(false);
    if (unknown) {
      if (result.data && result.data.revision > unknown.revision) {
        setUnknown(undefined);
        setMessage(
          '已核对当前版本，旧版本写入不会再生效；请按当前状态重新确认后续操作。',
        );
      } else
        setMessage(
          '暂未查到更高版本；旧请求仍可能提交，请稍后继续核对，不能重复写入。',
        );
    }
  }
  async function change(status: 'published' | 'withdrawn') {
    if (!confirmed || unknown || stale || !row.isSuccess || row.isFetching)
      return;
    const revision = row.data?.revision ?? 0;
    setMessage(undefined);
    setConfirmed(false);
    await operation.run(async () => {
      try {
        await session.request({
          method: 'PUT',
          path: `/data-publications/${id}`,
          body: { expected_revision: revision, status },
          schema: publicationSchema.refine(
            (v) =>
              v.record_id === id &&
              v.status === status &&
              v.revision === revision + 1 &&
              (!row.data || v.type_id === row.data.type_id),
          ),
        });
        if (alive.current) {
          setMessage(
            status === 'published'
              ? '已明确发布，可供永久领取。'
              : '已撤回；业务身份和代表记录仍永久保留。',
          );
          await row.refetch();
        }
      } catch (error) {
        if (!alive.current) return;
        if (unknownWrite(error)) setUnknown({ revision });
        else if (
          error instanceof ApiError &&
          error.code === 'DATA_PUBLICATION_CONFLICT'
        )
          setStale(true);
        setMessage(claimError(error));
      }
    });
  }
  if (!allowed) return <p role="alert">无效数据记录编号或没有发布管理权限。</p>;
  const publish =
    allows(profile, 'data.payload.read') &&
    profile.ranges['data.payload.read']?.includes('all');
  const locked =
    busy || row.isFetching || !confirmed || Boolean(unknown) || stale;
  return (
    <main
      className="mt-8 space-y-5"
      aria-busy={row.isFetching || operation.pending}
    >
      <h1 className="text-3xl font-semibold">发布设置</h1>
      <Link className="nav-item" to="/publications">
        返回发布管理
      </Link>
      <Link className="nav-item" to="/account">
        前往验证当前密码
      </Link>
      <p className="break-all">数据记录编号：{id}</p>
      {(message ?? operation.message) && (
        <p role="alert">{message ?? operation.message}</p>
      )}
      {unknown && (
        <p className="notice">
          发布结果尚未确认，只读取当前状态，不自动重新发送。
        </p>
      )}
      <Button
        variant="outline"
        disabled={busy || row.isFetching}
        onClick={() => void refresh()}
      >
        {unknown ? '核对发布结果' : '读取当前发布状态'}
      </Button>
      {row.isPending || row.isFetching ? (
        <p role="status">正在读取发布设置…</p>
      ) : row.isError ? (
        <p role="alert">{claimError(row.error)}</p>
      ) : (
        <section className="panel space-y-4">
          <p>
            {row.data
              ? `${row.data.status === 'published' ? '已发布' : '已撤回'} · 版本 ${row.data.revision}`
              : '尚无发布记录（首次发布使用版本0）。'}
          </p>
          <p>
            发布后其他账号可以永久取得原文。同一业务内容首次发布的代表记录不可替换；已分配数据不能撤回。
          </p>
          <label className="flex gap-3 text-sm">
            <input
              type="checkbox"
              checked={confirmed}
              disabled={busy || Boolean(unknown) || stale}
              onChange={(e) => setConfirmed(e.target.checked)}
            />
            我已核对当前状态并确认本次发布或撤回的影响
          </label>
          {row.data?.status !== 'published' ? (
            <>
              {!publish && <p>发布还需要全局数据原文读取权限。</p>}
              <Button
                disabled={locked || !publish}
                onClick={() => void change('published')}
              >
                确认发布
              </Button>
            </>
          ) : (
            <Button disabled={locked} onClick={() => void change('withdrawn')}>
              确认撤回
            </Button>
          )}
        </section>
      )}
    </main>
  );
}
