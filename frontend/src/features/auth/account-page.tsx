import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { z } from 'zod';
import { useOutletContext } from 'react-router';
import { useStore } from 'zustand';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { verifyForm } from './forms';
import { roleLabels, type Profile } from './profile';
import { useSecretOperation } from './use-secret-operation';

export function AccountPage() {
  const profile = useOutletContext<Profile>();
  const { session, setNotice } = useApplication();
  const status = useStore(session.store, (state) => state.status);
  const required =
    profile.must_change_password || status === 'password_change_required';
  const operation = useSecretOperation();
  const form = useForm<z.infer<typeof verifyForm>>({
    resolver: zodResolver(verifyForm),
    defaultValues: { password: '' },
  });
  const submit = form.handleSubmit(async ({ password }) => {
    form.reset();
    setNotice(undefined);
    await operation.run(async () => {
      await session.request({
        method: 'POST',
        path: '/auth/reauthenticate',
        cookie: true,
        body: { password },
        schema: z.object({}),
      });
      setNotice('密码验证完成，可以继续操作。');
    });
  });
  return (
    <main className="mt-8 space-y-7">
      <div>
        <p className="eyebrow">我的工作空间</p>
        <h1 className="text-3xl font-semibold tracking-tight">个人资料</h1>
        <p className="mt-3 text-sm text-muted-foreground">
          查看你的账号身份，管理登录安全。
        </p>
      </div>
      <section className="panel">
        <h2 className="text-base font-semibold">账号信息</h2>
        <dl className="mt-6 grid gap-6 sm:grid-cols-2">
          <div>
            <dt className="text-xs text-muted-foreground">当前角色</dt>
            <dd className="mt-2 text-sm font-medium">
              {roleLabels[profile.role]}
            </dd>
          </div>
          <div>
            <dt className="text-xs text-muted-foreground">密码状态</dt>
            <dd className="mt-2 text-sm font-medium">
              {required ? '临时密码，待修改' : '已设置'}
            </dd>
          </div>
          <div className="sm:col-span-2">
            <dt className="text-xs text-muted-foreground">账号编号</dt>
            <dd className="mt-2 break-all font-mono text-xs">{profile.id}</dd>
          </div>
        </dl>
      </section>
      {!required && (
        <section className="panel max-w-xl">
          <h2 className="font-semibold">敏感操作验证</h2>
          <p className="my-3 text-sm leading-6 text-muted-foreground">
            执行敏感操作前，验证当前密码。验证仅适用于本次登录。
          </p>
          {operation.message && (
            <p role="alert" className="notice mb-4">
              {operation.message}
            </p>
          )}
          <form
            onSubmit={(event) => {
              void submit(event);
            }}
            noValidate
            className="space-y-4"
          >
            <Field
              id="verify-password"
              label="当前密码"
              type="password"
              autoComplete="current-password"
              disabled={operation.pending}
              error={form.formState.errors.password?.message}
              {...form.register('password')}
            />
            <Button type="submit" disabled={operation.pending}>
              {operation.pending ? '正在验证…' : '验证密码'}
            </Button>
          </form>
        </section>
      )}
    </main>
  );
}
