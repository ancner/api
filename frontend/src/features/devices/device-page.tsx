import { useEffect, useRef, useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useForm, useWatch } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { Link, useOutletContext, useParams } from 'react-router';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import { hasScope, type Profile } from '@/features/auth/profile';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { PresencePanel } from './presence-panel';
import { permitsTask } from '@/features/tasks/contracts';
import {
  deviceSchema,
  renameDeviceForm,
  deviceError,
  deviceUnknownWrite,
  permitsDevice,
  type Device,
} from './contracts';

export function DevicePage() {
  const { id } = useParams();
  const profile = useOutletContext<Profile>();
  return <DeviceView key={id} id={id} profile={profile} />;
}
function DeviceView({
  id,
  profile,
}: {
  id: string | undefined;
  profile: Profile;
}) {
  const { session, busy } = useApplication();
  const authority = useDataBoundary(profile);
  const operation = useSecretOperation();
  const alive = useRef(true);
  const [confirmation, setConfirmation] = useState<number>();
  const [unknown, setUnknown] = useState<number>();
  const [stale, setStale] = useState(false);
  const [message, setMessage] = useState<string>();
  const allowed = z.uuidv4().safeParse(id).success && permitsDevice(profile);
  const row = useQuery({
    queryKey: ['data', authority, 'device', id],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: `/devices/${id}`,
        signal,
        schema: deviceSchema.refine((d) => d.id === id),
      }),
  });
  const form = useForm<z.infer<typeof renameDeviceForm>>({
    resolver: zodResolver(renameDeviceForm),
    values: { name: row.data?.name ?? '' },
  });
  const name = useWatch({ control: form.control, name: 'name' });
  const confirmed =
    confirmation !== undefined && confirmation === row.data?.revision;
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  async function refresh() {
    setConfirmation(undefined);
    const current = await row.refetch();
    if (!alive.current || !current.isSuccess) return;
    form.reset({ name: current.data.name });
    if (unknown !== undefined && current.data.revision <= unknown) {
      setMessage('暂未查到更高版本；旧请求仍可能提交，请稍后继续只读核对。');
      return;
    }
    setUnknown(undefined);
    setStale(false);
    setMessage('已读取当前资料，请核对当前状态并重新确认本次操作。');
  }
  async function change(value: string, status: boolean) {
    if (
      !row.data ||
      !confirmed ||
      unknown !== undefined ||
      stale ||
      !permitsDevice(profile, 'device.manage')
    )
      return;
    const before = row.data;
    setConfirmation(undefined);
    setMessage(undefined);
    setStale(true);
    await operation.run(async () => {
      try {
        await session.request({
          method: 'PUT',
          path: `/devices/${id}${status ? '/status' : ''}`,
          body: {
            expected_revision: before.revision,
            ...(status ? { status: value } : { name: value }),
          },
          schema: deviceSchema.refine(
            (d) =>
              sameIdentity(d, before) &&
              d.revision === before.revision + 1 &&
              d.name === (status ? before.name : value) &&
              d.status === (status ? value : before.status),
          ),
        });
        if (alive.current) {
          await refresh();
        }
      } catch (error) {
        if (!alive.current) return;
        if (deviceUnknownWrite(error)) setUnknown(before.revision);
        setMessage(deviceError(error));
      }
    });
  }
  if (!allowed) return <p role="alert">无效设备编号或没有设备查看权限。</p>;
  const locked = busy || row.isFetching || unknown !== undefined || stale;
  const editable = permitsDevice(profile, 'device.manage');
  return (
    <main
      className="mt-8 space-y-5"
      aria-busy={operation.pending || row.isFetching}
    >
      <h1 className="text-3xl font-semibold">设备资料</h1>
      <Link className="nav-item" to="/devices">
        返回设备管理
      </Link>
      <Link className="nav-item" to="/account">
        前往验证当前密码
      </Link>
      {(message ?? operation.message) && (
        <p role="alert">{message ?? operation.message}</p>
      )}
      {operation.pending && (
        <p role="status">正在提交设备修改并读取当前资料，请勿重复操作。</p>
      )}
      {unknown !== undefined && (
        <p className="notice">
          设备修改结果尚未确认，只读核对，不自动重新发送。
        </p>
      )}
      <Button
        variant="outline"
        disabled={busy || row.isFetching}
        onClick={() => void refresh()}
      >
        {unknown !== undefined ? '核对设备修改结果' : '读取当前设备资料'}
      </Button>
      {row.isPending || row.isFetching ? (
        <p role="status">正在读取设备资料…</p>
      ) : row.isError ? (
        <p role="alert">{deviceError(row.error)}</p>
      ) : (
        <section className="panel space-y-4">
          <h2 className="text-xl font-semibold">{row.data.name}</h2>
          <p>设备代码：{row.data.code}</p>
          <p>
            {row.data.status === 'active' ? '已启用' : '已停用'} · 版本{' '}
            {row.data.revision}
          </p>
          <p className="break-all">专属主体编号：{row.data.subject_id}</p>
          <p className="break-all">
            创建者：{row.data.created_by} · UTC：{row.data.created_at}
          </p>
          <p>
            停用会撤销全部凭据；重新启用不会恢复旧 Token。启停和更换 Token
            均不会释放或重新分配已领取数据。
          </p>
          <PresencePanel
            key={row.dataUpdatedAt}
            profile={profile}
            devices={[row.data]}
          />
          {permitsTask(profile) && (
            <Link className="nav-item" to={`/devices/${row.data.id}/tasks`}>
              管理此设备的任务
            </Link>
          )}
          {hasScope(profile, 'user.read') &&
            hasScope(profile, 'token.read') && (
              <Link
                className="nav-item"
                to={`/users/${row.data.subject_id}/tokens`}
              >
                管理此设备的 Token
              </Link>
            )}
          {editable && row.data.revision < 2147483647 ? (
            <>
              <form
                className="space-y-3"
                noValidate
                onSubmit={(e) => {
                  void form.handleSubmit((v) => change(v.name, false))(e);
                }}
              >
                <Field
                  id="device-rename"
                  label="新的设备名称"
                  disabled={locked}
                  error={form.formState.errors.name?.message}
                  {...form.register('name', {
                    onChange: () => setConfirmation(undefined),
                  })}
                />
                <label className="flex gap-2">
                  <input
                    type="checkbox"
                    disabled={locked}
                    checked={confirmed}
                    onChange={(e) =>
                      setConfirmation(
                        e.target.checked ? row.data.revision : undefined,
                      )
                    }
                  />
                  我已核对当前设备、版本及本次修改的影响
                </label>
                <Button
                  type="submit"
                  disabled={locked || !confirmed || name === row.data.name}
                >
                  确认修改设备名称
                </Button>
                <Button
                  type="button"
                  variant="outline"
                  disabled={locked || !confirmed}
                  onClick={() =>
                    void change(
                      row.data.status === 'active' ? 'disabled' : 'active',
                      true,
                    )
                  }
                >
                  {row.data.status === 'active'
                    ? '确认停用设备并撤销凭据'
                    : '确认重新启用设备'}
                </Button>
              </form>
            </>
          ) : editable ? (
            <p role="alert">设备版本已达上限，不能继续修改。</p>
          ) : null}
        </section>
      )}
    </main>
  );
}
function sameIdentity(current: Device, before: Device) {
  return (
    current.id === before.id &&
    current.subject_id === before.subject_id &&
    current.code === before.code &&
    current.created_by === before.created_by &&
    current.created_at === before.created_at
  );
}
