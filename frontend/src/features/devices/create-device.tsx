import { useEffect, useRef, useState } from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { Link } from 'react-router';
import type { z } from 'zod';
import type { Profile } from '@/features/auth/profile';
import { useApplication } from '@/app/context';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import {
  createDeviceForm,
  deviceSchema,
  devicePageSchema,
  deviceError,
  deviceUnknownWrite,
  type Device,
} from './contracts';

export function CreateDevice({
  profile,
  onClose,
}: {
  profile: Profile;
  onClose: () => void;
}) {
  const { session, busy } = useApplication();
  const operation = useSecretOperation();
  const alive = useRef(true);
  const [confirmed, setConfirmed] = useState(false);
  const [unknown, setUnknown] = useState<z.infer<typeof createDeviceForm>>();
  const [result, setResult] = useState<Device>();
  const [candidate, setCandidate] = useState<Device>();
  const [checked, setChecked] = useState(false);
  const [message, setMessage] = useState<string>();
  const form = useForm<z.infer<typeof createDeviceForm>>({
    resolver: zodResolver(createDeviceForm),
    defaultValues: { code: '', name: '' },
  });
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  async function submit(values: z.infer<typeof createDeviceForm>) {
    if (!confirmed || unknown) return;
    setConfirmed(false);
    await operation.run(async () => {
      try {
        const value = await session.request({
          method: 'POST',
          path: '/devices',
          body: values,
          schema: deviceSchema.refine(
            (d) =>
              d.code === values.code &&
              d.name === values.name &&
              d.created_by === profile.id &&
              d.status === 'active' &&
              d.revision === 1,
          ),
        });
        if (alive.current) {
          form.reset();
          setResult(value);
        }
      } catch (error) {
        if (alive.current) {
          if (deviceUnknownWrite(error)) setUnknown(values);
          setMessage(deviceError(error));
        }
      }
    });
  }
  async function reconcile() {
    if (!unknown) return;
    setCandidate(undefined);
    setChecked(false);
    await operation.run(async () => {
      try {
        const page = await session.request({
          method: 'GET',
          path: '/devices',
          params: { code: unknown.code, page: 1, page_size: 20 },
          schema: devicePageSchema.refine(
            (v) =>
              v.page === 1 &&
              v.page_size === 20 &&
              v.total <= 1 &&
              v.items.every((d) => d.code === unknown.code),
          ),
        });
        if (alive.current) {
          setCandidate(page.items[0]);
          setMessage(
            page.items.length
              ? '找到同代码的候选设备，请人工核对创建者、名称、时间和版本；这不证明本次请求已成功。'
              : '暂未查到原代码；请求仍可能提交，请稍后继续只读核对。',
          );
        }
      } catch (error) {
        if (alive.current) setMessage(deviceError(error));
      }
    });
  }
  return (
    <section className="panel space-y-4" aria-busy={operation.pending}>
      <h2 className="text-xl font-semibold">
        {result ? '设备已创建' : unknown ? '设备创建结果尚未确认' : '创建设备'}
      </h2>
      {operation.pending && (
        <p role="status">
          {unknown
            ? '正在按原代码只读核对，请稍候。'
            : '正在创建设备，请勿重复提交；返回结果前尚不能确认创建成功。'}
        </p>
      )}
      {(message ?? operation.message) && (
        <p role="alert">{message ?? operation.message}</p>
      )}
      {result ? (
        <>
          <p>
            {result.name} · {result.code}
          </p>
          <p>已创建专属主体，尚未签发 Token。</p>
          <Link className="nav-item" to={`/devices/${result.id}`}>
            查看新设备
          </Link>
        </>
      ) : unknown ? (
        <>
          <p className="notice">
            仅按原代码核对，不自动重发、不自动认领或发放凭据。
          </p>
          <p>原代码：{unknown.code}</p>
          <Button disabled={busy} onClick={() => void reconcile()}>
            按原代码核对
          </Button>
          {candidate && (
            <div className="space-y-3">
              <p>
                {candidate.code} · {candidate.name} · 版本 {candidate.revision}
              </p>
              <p className="break-all">
                创建者：{candidate.created_by} · UTC：{candidate.created_at}
              </p>
              {candidate.created_by === profile.id ? (
                <>
                  <label className="flex gap-2">
                    <input
                      type="checkbox"
                      checked={checked}
                      onChange={(e) => setChecked(e.target.checked)}
                    />
                    我已人工核对创建者与候选设备资料
                  </label>
                  {checked && (
                    <Link className="nav-item" to={`/devices/${candidate.id}`}>
                      打开已核对的候选设备
                    </Link>
                  )}
                </>
              ) : (
                <p>
                  候选设备由其他账号创建，不能认领本次结果，请交由管理员核对。
                </p>
              )}
            </div>
          )}
        </>
      ) : (
        <form
          noValidate
          className="space-y-4"
          onSubmit={(e) => {
            void form.handleSubmit(submit)(e);
          }}
        >
          <Field
            id="device-code"
            label="设备代码"
            disabled={busy}
            autoComplete="off"
            error={form.formState.errors.code?.message}
            {...form.register('code', { onChange: () => setConfirmed(false) })}
          />
          <p className="text-sm">
            3–64位小写字母、数字或下划线，以字母开头；创建后不能更改或复用。
          </p>
          <Field
            id="device-name"
            label="设备名称"
            disabled={busy}
            error={form.formState.errors.name?.message}
            {...form.register('name', { onChange: () => setConfirmed(false) })}
          />
          <label className="flex gap-2">
            <input
              type="checkbox"
              disabled={busy}
              checked={confirmed}
              onChange={(e) => setConfirmed(e.target.checked)}
            />
            我确认创建独立设备主体，之后单独签发凭据
          </label>
          <Button type="submit" disabled={busy || !confirmed}>
            确认创建设备
          </Button>
        </form>
      )}
      <Button variant="outline" disabled={busy} onClick={onClose}>
        返回设备目录
      </Button>
    </section>
  );
}
