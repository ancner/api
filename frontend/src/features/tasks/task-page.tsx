import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext, useParams } from 'react-router';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { jsonObject } from '@/features/data/contracts';
import { JsonField } from '@/features/data/json-field';
import { Button } from '@/components/ui/button';
import {
  taskSchema,
  taskError,
  taskUnknownWrite,
  permitsTask,
  stateLabels,
  resolutions,
  resolutionLabels,
  taskEnvelope,
  reasonLabels,
} from './contracts';
import { useTaskSecrets } from './use-task-secrets';

const progressLabels = {
  read: '正在读取任务原文，请稍候。',
  cancel: '正在提交任务取消，请勿重复操作。',
  reconcile: '正在提交人工结案，请勿重复操作。',
  verify: '修改请求已返回，正在读取当前任务资料，请稍候。',
};

export function TaskPage() {
  const { id } = useParams();
  const profile = useOutletContext<Profile>();
  return <TaskDetail key={id} id={id} profile={profile} />;
}
function TaskDetail({
  id,
  profile,
}: {
  id: string | undefined;
  profile: Profile;
}) {
  const { session, busy } = useApplication();
  const authority = useDataBoundary(profile);
  const operation = useSecretOperation();
  const [activity, setActivity] = useState<keyof typeof progressLabels>('read');
  const [original, setOriginal] = useState<string>();
  const [evidence, setEvidence] = useState('');
  const [stopped, setStopped] = useState(false);
  const [confirmed, setConfirmed] = useState<number>();
  const [resolution, setResolution] =
    useState<(typeof resolutions)[number]>('stopped_unknown');
  const [unknown, setUnknown] = useState<number>();
  const [stale, setStale] = useState(false);
  const [message, setMessage] = useState<string>();
  const secret = useTaskSecrets(() => {
    setOriginal(undefined);
    setEvidence('');
    setStopped(false);
    setConfirmed(undefined);
  });
  const allowed = z.uuidv4().safeParse(id).success && permitsTask(profile);
  const row = useQuery({
    queryKey: ['data', authority, 'task', id],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/device-tasks/${id}`,
        signal,
        schema: taskSchema.refine((t) => t.id === id),
      }),
  });
  async function refresh() {
    secret.clear();
    const current = await row.refetch();
    if (!secret.mounted() || !current.isSuccess) return;
    if (unknown !== undefined && current.data.revision <= unknown) {
      setMessage('尚未读到更高版本；旧请求仍可能提交，请继续只读核对。');
      return;
    }
    setUnknown(undefined);
    setStale(false);
    setMessage('已读取当前任务，请核对事实并重新确认。');
  }
  async function read(kind: string) {
    setOriginal(undefined);
    const pending = secret.begin();
    await operation.run(async () => {
      setActivity('read');
      try {
        const result = await session.request({
          method: 'GET',
          path: `/device-tasks/${id}/payload`,
          params: { kind },
          signal: pending.signal,
          schema: z.strictObject({
            task_id: z.literal(id!),
            kind: z.literal(kind),
            payload: z.record(z.string(), z.unknown()),
          }),
        });
        if (pending.current())
          setOriginal(JSON.stringify(result.payload, null, 2));
      } catch (error) {
        if (pending.current()) setMessage(taskError(error));
      }
    });
  }
  async function close(manual: boolean) {
    if (
      !row.data ||
      confirmed !== row.data.revision ||
      stale ||
      unknown !== undefined ||
      !permitsTask(profile, manual ? 'task.reconcile' : 'task.manage')
    )
      return;
    const before = row.data;
    let body: unknown = { expected_revision: before.revision };
    if (manual) {
      if (!stopped || !jsonObject(evidence)) {
        setMessage('请确认执行已停止并填写非空 JSON 核对证据。');
        return;
      }
      try {
        const value: unknown = JSON.parse(evidence);
        if (!value || Object.keys(value).length === 0) {
          setMessage('核对证据不能为空对象。');
          return;
        }
        body = taskEnvelope(
          {
            expected_revision: before.revision,
            execution_stopped: true,
            resolution,
          },
          'evidence',
          evidence,
        );
      } catch (error) {
        setMessage(taskError(error));
        return;
      }
    }
    secret.clear();
    setStale(true);
    setMessage(undefined);
    const pending = secret.begin();
    await operation.run(async () => {
      setActivity(manual ? 'reconcile' : 'cancel');
      try {
        await session.request({
          method: 'POST',
          path: `/device-tasks/${id}/${manual ? 'reconciliations' : 'cancellations'}`,
          body,
          signal: pending.signal,
          schema: taskSchema.refine(
            (t) =>
              t.id === id &&
              t.device_id === before.device_id &&
              t.revision === before.revision + 1 &&
              t.status === (manual ? 'reconciled' : 'cancelled'),
          ),
        });
        if (secret.mounted()) {
          setActivity('verify');
          await refresh();
        }
      } catch (error) {
        if (secret.mounted()) {
          if (taskUnknownWrite(error)) setUnknown(before.revision);
          setMessage(taskError(error));
        }
      }
    });
  }
  if (!allowed) return <p role="alert">无效任务编号或没有任务查看权限。</p>;
  const task = row.data;
  const locked = busy || row.isFetching || unknown !== undefined || stale;
  const manual = task && ['delivered', 'running'].includes(task.status);
  return (
    <main
      className="mt-8 space-y-5"
      aria-busy={operation.pending || row.isFetching}
    >
      <h1 className="text-3xl font-semibold">任务详情</h1>
      {operation.pending && <p role="status">{progressLabels[activity]}</p>}
      <Link className="nav-item" to="/account" onClick={() => secret.clear()}>
        前往验证当前密码
      </Link>
      {(message ?? operation.message) && (
        <p role="alert">{message ?? operation.message}</p>
      )}
      {unknown !== undefined && (
        <p className="notice">任务修改结果尚未确认，只读核对，不自动重发。</p>
      )}
      <Button
        variant="outline"
        disabled={busy || row.isFetching}
        onClick={() => void refresh()}
      >
        读取当前任务资料
      </Button>
      {row.isPending || row.isFetching ? (
        <p role="status">正在读取任务详情…</p>
      ) : row.isError ? (
        <p role="alert">{taskError(row.error)}</p>
      ) : (
        task && (
          <section className="panel space-y-4">
            <Link
              className="nav-item"
              to={`/devices/${task.device_id}/tasks`}
              onClick={() => secret.clear()}
            >
              返回此设备任务
            </Link>
            <p className="break-all">任务编号：{task.id}</p>
            <p className="break-all">设备编号：{task.device_id}</p>
            <p>
              {task.task_type} · 类型版本 {task.task_version} · 交付后期限{' '}
              {task.timeout_seconds} 秒
            </p>
            <p>
              事实状态：{stateLabels[task.status]} · 版本 {task.revision}
            </p>
            <p>
              服务器核对 UTC：{task.checked_at} · 期限 UTC：
              {task.deadline_at ?? '尚未交付'}
            </p>
            {task.requires_manual_review && (
              <p role="alert">
                结果未知，仍占用在途资格，禁止自动转派。原因：
                {reasonLabels[task.observation_reason ?? '']}
                。已有结果证据不等于结案。
              </p>
            )}
            <p className="break-all">
              交付编号：{task.delivery_id ?? '无'} · 执行实例：
              {task.instance_id ?? '无'}
            </p>
            <p className="break-all">
              回报编号：{task.report_id ?? '无'} · 回报：
              {task.report_outcome ?? '无'} · 人工结论：
              {task.resolution ?? '无'}
            </p>
            {permitsTask(profile, 'task.payload.read') && (
              <div className="space-y-3">
                <p>
                  原文须独立权限和近期密码验证，查看会记审计；隐藏页面或离开时清除。
                </p>
                {[
                  'input',
                  ...(task.has_result ? ['result'] : []),
                  ...(task.has_reconciliation ? ['reconciliation'] : []),
                ].map((kind) => (
                  <Button
                    key={kind}
                    variant="outline"
                    disabled={busy || row.isFetching}
                    onClick={() => void read(kind)}
                  >
                    {kind === 'input'
                      ? '查看任务输入'
                      : kind === 'result'
                        ? '查看任务结果'
                        : '查看核对证据'}
                  </Button>
                ))}
                {original !== undefined && (
                  <>
                    <pre
                      aria-label="任务原文"
                      className="overflow-auto whitespace-pre-wrap break-all"
                    >
                      {original}
                    </pre>
                    <Button variant="outline" onClick={() => secret.clear()}>
                      隐藏并清除任务原文
                    </Button>
                  </>
                )}
              </div>
            )}
            {task.revision < 2147483647 &&
              ((task.status === 'queued' &&
                permitsTask(profile, 'task.manage')) ||
                (manual && permitsTask(profile, 'task.reconcile'))) && (
                <section className="space-y-3">
                  {manual && (
                    <>
                      <p>
                        人工结案会释放在途资格，不能远程停止设备。确认之前必须在平台外核对执行已停止；此声明不代表平台验证了物理停止。
                      </p>
                      <label>
                        人工核对结论
                        <select
                          aria-label="人工核对结论"
                          value={resolution}
                          disabled={locked}
                          onChange={(e) => {
                            setResolution(e.target.value as typeof resolution);
                            setConfirmed(undefined);
                          }}
                        >
                          {resolutions.map((r, i) => (
                            <option key={r} value={r}>
                              {resolutionLabels[i]}
                            </option>
                          ))}
                        </select>
                      </label>
                      <JsonField
                        id="task-evidence"
                        label="人工核对证据 JSON（非空）"
                        value={evidence}
                        disabled={locked}
                        onChange={(e) => {
                          setEvidence(e.target.value);
                          setConfirmed(undefined);
                        }}
                      />
                      <label className="flex gap-2">
                        <input
                          type="checkbox"
                          checked={stopped}
                          disabled={locked}
                          onChange={(e) => {
                            setStopped(e.target.checked);
                            setConfirmed(undefined);
                          }}
                        />
                        我已在平台外核对设备执行已停止
                      </label>
                    </>
                  )}
                  <label className="flex gap-2">
                    <input
                      type="checkbox"
                      disabled={locked}
                      checked={confirmed === task.revision}
                      onChange={(e) =>
                        setConfirmed(
                          e.target.checked ? task.revision : undefined,
                        )
                      }
                    />
                    我已核对当前任务、版本及本次操作的影响
                  </label>
                  <Button
                    disabled={
                      locked ||
                      confirmed !== task.revision ||
                      (manual && (!stopped || !evidence))
                    }
                    onClick={() => void close(Boolean(manual))}
                  >
                    {manual ? '确认人工结案' : '确认取消未交付任务'}
                  </Button>
                </section>
              )}
          </section>
        )
      )}
    </main>
  );
}
