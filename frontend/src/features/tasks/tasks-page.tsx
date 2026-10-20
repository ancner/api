import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext, useParams } from 'react-router';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { MetadataPagination } from '@/features/identity/metadata-pagination';
import { Button } from '@/components/ui/button';
import { CreateTask } from './create-task';
import {
  permitsTask,
  taskPageSchema,
  taskStates,
  stateLabels,
  taskError,
} from './contracts';

export function TasksPage() {
  const { id } = useParams();
  const profile = useOutletContext<Profile>();
  return <TaskList key={id} device={id} profile={profile} />;
}
function TaskList({
  device,
  profile,
}: {
  device: string | undefined;
  profile: Profile;
}) {
  const { session, busy } = useApplication();
  const authority = useDataBoundary(profile);
  const [page, setPage] = useState(1);
  const [status, setStatus] = useState('');
  const [create, setCreate] = useState(false);
  const allowed = z.uuidv4().safeParse(device).success && permitsTask(profile);
  const rows = useQuery({
    queryKey: ['data', authority, 'tasks', device, status, page],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/device-tasks',
        signal,
        params: {
          device_id: device!,
          page,
          page_size: 20,
          ...(status ? { status } : {}),
        },
        schema: taskPageSchema.refine(
          (v) =>
            v.page === page &&
            v.page_size === 20 &&
            v.items.every(
              (t) => t.device_id === device && (!status || t.status === status),
            ),
        ),
      }),
  });
  if (!allowed) return <p role="alert">无效设备编号或没有任务查看权限。</p>;
  return (
    <main className="mt-8 space-y-5">
      <h1 className="text-3xl font-semibold">设备任务</h1>
      <p className="break-all">指定设备：{device}</p>
      <Link className="nav-item" to={`/devices/${device}`}>
        返回设备资料
      </Link>
      <p>
        每台设备最多一个在途任务。结果未知仍占用资格；心跳在线不代表任务正在执行。以下为读取时快照，不自动刷新。
      </p>
      <label>
        任务事实状态
        <select
          aria-label="任务事实状态"
          className="ml-3 rounded border p-2"
          value={status}
          disabled={busy}
          onChange={(e) => {
            setStatus(e.target.value);
            setPage(1);
          }}
        >
          <option value="">全部状态</option>
          {taskStates.map((s) => (
            <option key={s} value={s}>
              {stateLabels[s]}
            </option>
          ))}
        </select>
      </label>
      <Button
        variant="outline"
        disabled={busy || rows.isFetching}
        onClick={() => void rows.refetch()}
      >
        读取当前任务列表
      </Button>
      {permitsTask(profile, 'task.manage') && !create && (
        <Button disabled={busy} onClick={() => setCreate(true)}>
          创建任务
        </Button>
      )}
      {create && <CreateTask device={device!} profile={profile} />}
      {rows.isFetching || rows.isPending ? (
        <p role="status">正在读取任务…</p>
      ) : rows.isError ? (
        <p role="alert">{taskError(rows.error)}</p>
      ) : (
        <section className="panel space-y-4">
          {!rows.data.items.length && (
            <p>
              {rows.data.total === 0
                ? '当前条件下没有任务。'
                : '当前页没有任务，请翻页或刷新列表核对。'}
            </p>
          )}
          {rows.data.items.map((t) => (
            <article key={t.id} className="border-b pb-3">
              <Link className="nav-item break-all" to={`/device-tasks/${t.id}`}>
                {t.task_type} · {t.id}
              </Link>
              <p>
                {stateLabels[t.status]} · 版本 {t.revision}
                {t.requires_manual_review ? ' · 结果未知，仍占用在途资格' : ''}
              </p>
              <p>服务器核对 UTC：{t.checked_at}</p>
            </article>
          ))}
          <MetadataPagination
            label="任务分页"
            page={page}
            total={rows.data.total}
            pageSize={20}
            disabled={busy || rows.isFetching}
            onPage={setPage}
          />
        </section>
      )}
    </main>
  );
}
