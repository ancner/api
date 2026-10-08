import { useEffect, useRef, useState } from 'react';
import { useForm, useWatch } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import type { z } from 'zod';
import { Link } from 'react-router';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { ApiError } from '@/lib/http';
import { uncertainWrite } from '@/features/auth/feedback';
import { roleLabels } from '@/features/auth/profile';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import {
  createdUserSchema,
  createUserForm,
  type RoleSummary,
} from './contracts';

export function CreateUser({
  roles,
  onClose,
}: {
  roles: RoleSummary[];
  onClose: (message: string) => Promise<void>;
}) {
  const { session } = useApplication();
  const operation = useSecretOperation();
  const [result, setResult] = useState<z.infer<typeof createdUserSchema>>();
  const [uncertain, setUncertain] = useState(false);
  const [revealed, setRevealed] = useState(false);
  // No response, secret or mutation arguments are retained outside this view.
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const form = useForm<z.infer<typeof createUserForm>>({
    resolver: zodResolver(createUserForm),
    defaultValues: {
      username: '',
      display_name: '',
      role_code: roles[0]?.code ?? 'user',
    },
  });
  const selectedCode = useWatch({ control: form.control, name: 'role_code' });
  const selected = roles.find((role) => role.code === selectedCode);
  async function close(message: string) {
    alive.current = false;
    setResult(undefined);
    form.reset();
    await onClose(message);
  }
  async function submit(values: z.infer<typeof createUserForm>) {
    if (!roles.some((role) => role.code === values.role_code)) {
      form.setError('role_code', { message: '请选择可授予的角色' });
      return;
    }
    await operation.run(async () => {
      try {
        const created = await session.request({
          method: 'POST',
          path: '/users',
          body: values,
          schema: createdUserSchema,
        });
        if (alive.current) {
          form.reset();
          setResult(created);
        }
      } catch (error: unknown) {
        if (
          alive.current &&
          (uncertainWrite(error) ||
            (error instanceof ApiError && error.code === 'REQUEST_CANCELLED'))
        ) {
          form.reset();
          setUncertain(true);
        }
        throw error;
      }
    });
  }
  if (result)
    return (
      <section className="panel max-w-xl space-y-5" aria-label="开户结果">
        <h2 className="text-xl font-semibold">用户已创建</h2>
        <p className="break-all text-sm">
          {result.display_name} · {result.username}
        </p>
        {result.temporary_password ? (
          <>
            <p className="notice">
              临时密码仅在此处交付一次，请通过安全方式交给本人。关闭或离开页面后无法再次查看；首次登录必须改密。
            </p>
            <Field
              id="created-password"
              label="临时密码"
              readOnly
              type={revealed ? 'text' : 'password'}
              value={result.temporary_password}
              autoComplete="off"
            />
            <Button
              variant="outline"
              aria-pressed={revealed}
              onClick={() => setRevealed(!revealed)}
            >
              {revealed ? '隐藏密码' : '显示密码'}
            </Button>
            <p className="break-all text-xs text-muted-foreground">
              有效期至 {result.password_expires_at}
            </p>
          </>
        ) : (
          <p className="notice">
            API用户没有登录密码，后续由受控Token管理流程提供访问凭据。
          </p>
        )}
        <Button
          onClick={() => {
            void close('用户已创建。临时密码交付视图已关闭。');
          }}
        >
          完成并清除交付信息
        </Button>
      </section>
    );
  if (uncertain)
    return (
      <section className="panel max-w-xl space-y-5">
        <h2 className="text-xl font-semibold">开户结果尚未确认</h2>
        <p role="alert" className="notice">
          不要重复提交开户。先按账号核对用户列表；如果已创建但临时密码未收到，使用受控密码重置流程恢复，不能再次获取原密码。
        </p>
        <Button
          onClick={() => {
            void close('请先核对账号是否已经创建，不要直接重复开户。');
          }}
        >
          核对用户列表
        </Button>
      </section>
    );
  return (
    <section className="panel max-w-xl space-y-5">
      <h2 className="text-xl font-semibold">创建团队账号</h2>
      {operation.message && (
        <p role="alert" className="notice">
          {operation.message}
        </p>
      )}
      <form
        noValidate
        onSubmit={(event) => {
          void form.handleSubmit(submit)(event);
        }}
        className="space-y-5"
      >
        <Field
          id="new-username"
          label="新账号"
          autoComplete="off"
          disabled={operation.pending}
          error={form.formState.errors.username?.message}
          {...form.register('username')}
        />
        <Field
          id="display-name"
          label="显示名称"
          disabled={operation.pending}
          error={form.formState.errors.display_name?.message}
          {...form.register('display_name')}
        />
        <div className="space-y-2">
          <label htmlFor="new-role" className="block text-sm font-medium">
            角色
          </label>
          <select
            id="new-role"
            disabled={operation.pending}
            className="h-10 w-full rounded-md border border-border bg-background px-3 text-sm"
            {...form.register('role_code')}
          >
            {roles.map((role) => (
              <option key={role.code} value={role.code}>
                {roleLabels[role.code]}
              </option>
            ))}
          </select>
          {form.formState.errors.role_code && (
            <p role="alert">{form.formState.errors.role_code.message}</p>
          )}
        </div>
        {selected?.requires_reauthentication && (
          <p className="notice">
            授予特权角色需先在
            <Link to="/account" className="underline">
              个人资料
            </Link>
            验证当前密码，然后重新进入开户。服务端会检查验证期限。
          </p>
        )}
        <p className="text-xs leading-6 text-muted-foreground">
          团队成员由服务端生成限时临时密码；API用户不设置密码。本操作不提供自助注册。
        </p>
        <div className="flex flex-wrap gap-3">
          <Button
            type="submit"
            disabled={operation.pending || roles.length === 0}
          >
            {operation.pending ? '正在创建…' : '确认创建'}
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={operation.pending}
            onClick={() => {
              void close('已取消开户。');
            }}
          >
            取消
          </Button>
        </div>
      </form>
    </section>
  );
}
