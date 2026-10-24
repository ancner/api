import { secureUuid } from '@/lib/uuid';
import { useState } from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { Link } from 'react-router';
import type { z } from 'zod';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { JsonField } from '@/features/data/json-field';
import { Field } from '@/components/field';
import { Button } from '@/components/ui/button';
import {
  createTaskForm,
  taskError,
  taskSchema,
  permitsTask,
  taskEnvelope,
} from './contracts';
import { useTaskSecrets } from './use-task-secrets';

export function CreateTask({
  device,
  profile,
}: {
  device: string;
  profile: Profile;
}) {
  const { session, busy } = useApplication();
  const operation = useSecretOperation();
  const [activity, setActivity] = useState<'create' | 'check'>('create');
  const [id] = useState(() => secureUuid());
  const [confirmed, setConfirmed] = useState(false);
  const [attempted, setAttempted] = useState(false);
  const [found, setFound] = useState(false);
  const [message, setMessage] = useState<string>();
  const form = useForm<z.infer<typeof createTaskForm>>({
    resolver: zodResolver(createTaskForm),
    defaultValues: { task_type: '', input: '' },
  });
  const secret = useTaskSecrets(() => {
    form.setValue('input', '');
    setConfirmed(false);
  });
  async function submit(value: z.infer<typeof createTaskForm>) {
    if (!confirmed || attempted || !permitsTask(profile, 'task.manage')) return;
    let body: string;
    try {
      body = taskEnvelope(
        {
          task_id: id,
          device_id: device,
          task_type: value.task_type,
          task_version: value.task_version,
          timeout_seconds: value.timeout_seconds,
        },
        'input',
        value.input,
      );
    } catch (error) {
      setMessage(taskError(error));
      return;
    }
    setAttempted(true);
    setConfirmed(false);
    form.setValue('input', '');
    const pending = secret.begin();
    await operation.run(async () => {
      setActivity('create');
      try {
        await session.request({
          method: 'POST',
          path: '/device-tasks',
          body,
          signal: pending.signal,
          schema: taskSchema.refine(
            (t) =>
              t.id === id &&
              t.device_id === device &&
              t.created_by === profile.id &&
              t.task_type === value.task_type &&
              t.task_version === value.task_version &&
              t.timeout_seconds === value.timeout_seconds &&
              t.status === 'queued' &&
              t.revision === 1,
          ),
        });
        if (secret.mounted()) await readCurrent();
      } catch (error) {
        if (secret.mounted()) setMessage(taskError(error));
      }
    });
  }
  async function readCurrent() {
    setActivity('check');
    try {
      await session.request({
        method: 'GET',
        path: `/device-tasks/${id}`,
        schema: taskSchema.refine(
          (t) =>
            t.id === id &&
            t.device_id === device &&
            t.created_by === profile.id &&
            t.task_type === form.getValues('task_type') &&
            t.task_version === form.getValues('task_version') &&
            t.timeout_seconds === form.getValues('timeout_seconds'),
        ),
      });
      if (secret.mounted()) {
        setFound(true);
        setMessage(
          '已找到原任务编号及创建资料；如需核对输入，请在详情中独立授权读取。',
        );
      }
    } catch (error) {
      if (secret.mounted()) setMessage(taskError(error));
    }
  }
  async function recover() {
    await operation.run(readCurrent);
  }
  return (
    <section className="panel space-y-4" aria-busy={operation.pending}>
      <h2 className="text-xl font-semibold">创建指定设备任务</h2>
      {operation.pending && (
        <p role="status">
          {activity === 'create'
            ? '正在创建任务，请勿重复提交；返回结果前尚不能确认创建成功。'
            : '正在按原任务编号只读核对，请稍候。'}
        </p>
      )}
      <Field
        id="task-create-id"
        label="任务编号（提交前请保存）"
        value={id}
        readOnly
      />
      <p>
        创建后设备、输入和期限不能修改。平台只交付控制协议，不执行脚本；请先确认设备程序支持该类型和版本。
      </p>
      <Link className="nav-item" to="/account">
        前往验证当前密码
      </Link>
      {(message ?? operation.message) && (
        <p role="alert">{message ?? operation.message}</p>
      )}
      {attempted ? (
        <>
          <p className="notice">
            本编号已尝试创建，仅可只读核对，不自动重发或更换编号。未查到不等于未提交；离开前请保存任务编号。
          </p>
          <Button disabled={busy} onClick={() => void recover()}>
            按原任务编号核对
          </Button>
          {found && (
            <Link className="nav-item" to={`/device-tasks/${id}`}>
              查看已核对任务
            </Link>
          )}
        </>
      ) : (
        <form
          noValidate
          className="space-y-3"
          onSubmit={(e) => {
            void form.handleSubmit(submit)(e);
          }}
          onChange={() => setConfirmed(false)}
        >
          <Field
            id="task-type"
            label="任务类型"
            disabled={busy}
            error={form.formState.errors.task_type?.message}
            {...form.register('task_type')}
          />
          <Field
            id="task-version"
            label="任务类型版本"
            type="number"
            disabled={busy}
            error={form.formState.errors.task_version?.message}
            {...form.register('task_version', { valueAsNumber: true })}
          />
          <Field
            id="task-timeout"
            label="交付后期限（秒，30–86400）"
            type="number"
            disabled={busy}
            error={form.formState.errors.timeout_seconds?.message}
            {...form.register('timeout_seconds', { valueAsNumber: true })}
          />
          <JsonField
            id="task-input"
            label="任务输入 JSON"
            disabled={busy}
            error={form.formState.errors.input?.message}
            {...form.register('input')}
          />
          <label className="flex gap-2">
            <input
              type="checkbox"
              checked={confirmed}
              disabled={busy}
              onChange={(e) => {
                e.stopPropagation();
                setConfirmed(e.target.checked);
              }}
            />
            我已保存任务编号，核对设备、类型、版本、期限和输入
          </label>
          <Button type="submit" disabled={busy || !confirmed}>
            确认创建任务
          </Button>
        </form>
      )}
    </section>
  );
}
