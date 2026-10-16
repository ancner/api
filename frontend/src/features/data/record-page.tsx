import { useDataBoundary } from './use-data-boundary';
import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext, useParams } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { Button } from '@/components/ui/button';
import { allows, dataError, payloadSchema, recordSchema } from './contracts';
import { permitsClaim } from '@/features/claims/permissions';
export function RecordPage() {
  const { id } = useParams();
  const profile = useOutletContext<Profile>();
  return <RecordView key={id} id={id} profile={profile} />;
}
function RecordView({
  id,
  profile,
}: {
  id: string | undefined;
  profile: Profile;
}) {
  const authority = useDataBoundary(profile);
  const { session, busy } = useApplication();
  const operation = useSecretOperation();
  const [original, setOriginal] = useState<string>();
  const [message, setMessage] = useState<string>();
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const valid = recordSchema.shape.id.safeParse(id).success;
  const enabled = valid && allows(profile, 'data.read');
  const record = useQuery({
    queryKey: ['data', authority, 'record', id],
    enabled,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/data-records/${id}`,
        signal,
        schema: recordSchema.refine(
          (v) => v.id === id && allows(profile, 'data.read', v.owner_id),
        ),
      }),
  });
  async function read() {
    setOriginal(undefined);
    setMessage(undefined);
    await operation.run(async () => {
      try {
        const value = await session.request({
          method: 'GET',
          path: `/data-records/${id}/payload`,
          schema: payloadSchema,
        });
        if (alive.current) setOriginal(JSON.stringify(value, null, 2));
      } catch (error) {
        if (alive.current) setMessage(dataError(error) ?? publicError(error));
      }
    });
  }
  if (!enabled) return <p role="alert">无效记录编号或没有数据查看权限。</p>;
  return (
    <main className="mt-8 space-y-5">
      <h1 className="text-3xl font-semibold">数据详情</h1>
      <Link className="nav-item" to="/data">
        返回数据中心
      </Link>
      {record.isPending ? (
        <p role="status">正在读取数据详情…</p>
      ) : record.isError ? (
        <p role="alert">
          {dataError(record.error) ?? publicError(record.error)}
        </p>
      ) : (
        <section className="panel space-y-4">
          <p className="break-all">记录编号：{record.data.id}</p>
          <p className="break-all">类型：{record.data.type_id}</p>
          <p className="break-all">提交者：{record.data.owner_id}</p>
          <p className="break-all">提交编号：{record.data.submission_id}</p>
          <p>UTC：{record.data.created_at}</p>
          {permitsClaim(profile, 'data.publish.manage') && (
            <Link className="nav-item" to={`/publications/${record.data.id}`}>
              管理此记录发布
            </Link>
          )}
          <h2>可见投影</h2>
          <pre className="overflow-auto">
            {JSON.stringify(record.data.projection, null, 2)}
          </pre>
          {allows(profile, 'data.payload.read', record.data.owner_id) && (
            <>
              <p>原文需独立授权和近期密码验证；查看会记录审计。</p>
              <Link className="nav-item" to="/account">
                前往验证当前密码
              </Link>
              {(message ?? operation.message) && (
                <p role="alert">{message ?? operation.message}</p>
              )}
              {original === undefined ? (
                <Button
                  disabled={busy || record.isFetching}
                  onClick={() => void read()}
                >
                  查看数据原文
                </Button>
              ) : (
                <>
                  <pre
                    aria-label="数据原文"
                    className="overflow-auto whitespace-pre-wrap break-all"
                  >
                    {original}
                  </pre>
                  <Button
                    disabled={busy}
                    onClick={() => setOriginal(undefined)}
                  >
                    隐藏并清除原文
                  </Button>
                </>
              )}
            </>
          )}
        </section>
      )}
    </main>
  );
}
