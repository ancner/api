import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import type { z } from 'zod';
import { useOutletContext } from 'react-router';
import { useStore } from 'zustand';
import { z as schema } from 'zod';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { passwordForm } from './forms';
import { permits, type Profile } from './profile';
import { uncertainWrite } from './feedback';
import { useSecretOperation } from './use-secret-operation';

export function PasswordPage() {
  const profile = useOutletContext<Profile>();
  const { session, setNotice } = useApplication();
  const status = useStore(session.store, (state) => state.status);
  const operation = useSecretOperation();
  const form = useForm<z.infer<typeof passwordForm>>({
    resolver: zodResolver(passwordForm),
    defaultValues: {
      current_password: '',
      new_password: '',
      confirm_password: '',
    },
  });
  if (!permits(profile, 'profile.password.change'))
    return (
      <p role="alert" className="notice mt-8">
        当前账号没有修改密码的权限。
      </p>
    );
  const required =
    status === 'password_change_required' || profile.must_change_password;
  const submit = form.handleSubmit(
    async ({ current_password, new_password }) => {
      form.reset();
      setNotice(undefined);
      await operation.run(async () => {
        try {
          await session.request({
            method: 'PUT',
            path: '/me/password',
            cookie: true,
            body: { current_password, new_password },
            schema: schema.object({}),
          });
          setNotice('密码已修改。所有登录会话已退出，请使用新密码重新登录。');
          session.clear();
        } catch (error: unknown) {
          if (uncertainWrite(error)) {
            setNotice(
              '密码修改结果尚未确认，请重新登录核对。不要重复提交修改。',
            );
            session.clear();
          }
          throw error;
        }
      });
    },
  );
  return (
    <main className="mt-8 space-y-6">
      <div>
        <p className="eyebrow">账号安全</p>
        <h1 className="text-3xl font-semibold tracking-tight">
          {required ? '设置你的新密码' : '修改密码'}
        </h1>
        <p className="mt-3 text-sm text-muted-foreground">
          {required
            ? '当前使用临时密码，修改后才能继续其他操作。'
            : '修改成功后，你的所有登录会话都将退出。'}
        </p>
      </div>
      <section className="panel max-w-xl">
        {operation.message && (
          <p role="alert" className="notice mb-5">
            {operation.message}
          </p>
        )}
        <form
          onSubmit={(event) => {
            void submit(event);
          }}
          noValidate
          className="space-y-5"
        >
          <Field
            id="current-password"
            label={required ? '临时密码' : '当前密码'}
            type="password"
            autoComplete="current-password"
            disabled={operation.pending}
            error={form.formState.errors.current_password?.message}
            {...form.register('current_password')}
          />
          <Field
            id="new-password"
            label="新密码"
            hint="15–128个字符，避免常见密码、账号名及平台名称。"
            type="password"
            autoComplete="new-password"
            disabled={operation.pending}
            error={form.formState.errors.new_password?.message}
            {...form.register('new_password')}
          />
          <Field
            id="confirm-password"
            label="确认新密码"
            type="password"
            autoComplete="new-password"
            disabled={operation.pending}
            error={form.formState.errors.confirm_password?.message}
            {...form.register('confirm_password')}
          />
          <Button type="submit" disabled={operation.pending}>
            {operation.pending ? '正在修改…' : '保存新密码'}
          </Button>
        </form>
      </section>
    </main>
  );
}
