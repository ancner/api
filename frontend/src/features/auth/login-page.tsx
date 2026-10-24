import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import type { z } from 'zod';
import { Navigate } from 'react-router';
import { useStore } from 'zustand';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { loginForm } from './forms';
import { useSecretOperation } from './use-secret-operation';
import { publicError } from './feedback';
import { ApiError } from '@/lib/http';

export function LoginPage() {
  const { session, notice, setNotice, ending } = useApplication();
  const status = useStore(session.store, (state) => state.status);
  const coordinationFailure = useStore(
    session.store,
    (state) => state.coordinationFailure,
  );
  const operation = useSecretOperation();
  const form = useForm<z.infer<typeof loginForm>>({
    resolver: zodResolver(loginForm),
    defaultValues: { username: '', password: '' },
  });
  if (status === 'authenticated') return <Navigate to="/dashboard" replace />;
  if (status === 'password_change_required')
    return <Navigate to="/password" replace />;

  const submit = form.handleSubmit(async ({ username, password }) => {
    form.reset({ username, password: '' });
    setNotice(undefined);
    await operation.run(() => session.login(username, password));
  });
  const message =
    operation.message ??
    (coordinationFailure
      ? publicError(new ApiError(0, coordinationFailure))
      : notice) ??
    (status === 'unavailable' ? '服务连接未恢复，请稍后重新登录。' : undefined);
  return (
    <main className="login-layout">
      <section className="login-intro" aria-label="平台介绍">
        <span className="brand-mark">A</span>
        <p className="eyebrow">API · TEAM WORKSPACE</p>
        <h1>
          团队的数据，
          <br />
          有序连接。
        </h1>
        <p className="text-muted-foreground leading-7">
          从一个安全的工作空间开始，
          <br />
          让每一次访问都有清晰的边界。
        </p>
        <p className="intro-footer">团队内部数据平台</p>
      </section>
      <section className="login-panel">
        <div className="w-full max-w-sm space-y-7">
          <div>
            <h2 className="text-2xl font-semibold tracking-tight">
              登录工作空间
            </h2>
            <p className="mt-2 text-sm text-muted-foreground">
              使用管理员为你创建的团队账号。
            </p>
          </div>
          {globalThis.location?.protocol === 'http:' && (
            <p role="note" className="notice">
              当前使用 HTTP 明文连接，密码和数据可能被截获；建议通过 HTTPS
              访问。
            </p>
          )}
          {message && (
            <p role="alert" className="notice">
              {message}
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
              id="username"
              label="账号"
              autoComplete="username"
              autoCapitalize="none"
              spellCheck={false}
              disabled={operation.pending || ending}
              error={form.formState.errors.username?.message}
              {...form.register('username')}
            />
            <Field
              id="password"
              label="密码"
              type="password"
              autoComplete="current-password"
              disabled={operation.pending || ending}
              error={form.formState.errors.password?.message}
              {...form.register('password')}
            />
            <Button
              className="w-full"
              type="submit"
              disabled={operation.pending || ending}
            >
              {ending
                ? '正在结束上次登录…'
                : operation.pending
                  ? '正在登录…'
                  : '登录'}
            </Button>
          </form>
          <p className="text-xs leading-6 text-muted-foreground">
            首次使用临时密码登录后，需要设置新密码。
            <br />
            如需开户或重置密码，请联系团队管理员。
          </p>
        </div>
      </section>
    </main>
  );
}
