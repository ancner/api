import {
  useCallback,
  useEffect,
  useRef,
  useState,
  type ReactNode,
} from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import { z } from 'zod';
import { createApiClient, ApiError, type ApiClient } from '@/lib/http';
import { Field } from '@/components/field';
import { Button } from '@/components/ui/button';

const stateSchema = z.object({
  state: z.enum(['pending', 'initializing', 'complete']),
});
const fields = z
  .object({
    setup_code: z.string().min(32).max(256),
    username: z.string().min(1).max(100),
    display_name: z.string().min(1).max(100),
    password: z.string().min(15).max(128),
    confirmation: z.string(),
  })
  .refine((v) => v.password === v.confirmation, {
    path: ['confirmation'],
    message: '两次密码不一致。',
  });
const api = createApiClient();

export function DeploymentGate({
  children,
  client = api,
}: {
  children: ReactNode;
  client?: ApiClient;
}) {
  const [state, setState] = useState<
    'loading' | 'unavailable' | 'legacy' | z.infer<typeof stateSchema>['state']
  >('loading');
  const [busy, setBusy] = useState(false);
  const [unknown, setUnknown] = useState(false);
  const [message, setMessage] = useState<string>();
  const alive = useRef(true);
  const lock = useRef(false);
  const form = useForm<z.infer<typeof fields>>({
    resolver: zodResolver(fields),
    defaultValues: {
      setup_code: '',
      username: '',
      display_name: '',
      password: '',
      confirmation: '',
    },
  });
  const check = useCallback(
    async (signal?: AbortSignal) => {
      try {
        const value = await client.request({
          method: 'GET',
          path: '/setup/status',
          schema: stateSchema,
          signal,
        });
        if (alive.current && !signal?.aborted) {
          setState(value.state);
          setUnknown(value.state === 'initializing');
        }
      } catch (error) {
        if (alive.current && !signal?.aborted)
          setState(
            error instanceof ApiError && error.status === 404
              ? 'legacy'
              : 'unavailable',
          );
      }
    },
    [client],
  );
  useEffect(() => {
    alive.current = true;
    const controller = new AbortController();
    void Promise.resolve().then(() => check(controller.signal));
    return () => {
      alive.current = false;
      controller.abort();
      form.reset();
    };
  }, [form, check]);
  useEffect(() => {
    const clear = () => {
      if (document.visibilityState === 'hidden') {
        form.reset({
          ...form.getValues(),
          setup_code: '',
          password: '',
          confirmation: '',
        });
      }
    };
    document.addEventListener('visibilitychange', clear);
    return () => document.removeEventListener('visibilitychange', clear);
  }, [form]);
  if (state === 'complete' || state === 'legacy') return children;
  async function submit(values: z.infer<typeof fields>) {
    if (lock.current || unknown || state !== 'pending') return;
    lock.current = true;
    setBusy(true);
    setMessage(undefined);
    form.reset({ ...values, setup_code: '', password: '', confirmation: '' });
    try {
      await client.request({
        method: 'POST',
        path: '/setup/administrator',
        schema: stateSchema,
        body: {
          setup_code: values.setup_code,
          username: values.username,
          display_name: values.display_name,
          password: values.password,
        },
      });
      if (alive.current) window.location.assign('/login');
    } catch (error) {
      if (!alive.current) return;
      const known =
        error instanceof ApiError &&
        [403, 409, 422, 429].includes(error.status);
      setUnknown(
        !known ||
          (error instanceof ApiError &&
            ['SETUP_IN_PROGRESS', 'SETUP_COMPLETE'].includes(error.code)),
      );
      setMessage(
        error instanceof ApiError && error.status === 403
          ? '设置码不正确或已失效。'
          : error instanceof ApiError && error.status === 422
            ? '请检查账号格式、显示名称与密码策略（至少15位且不能包含账号）。'
            : error instanceof ApiError && error.status === 429
              ? '设置尝试过于频繁，请稍后重试。'
              : '初始化结果尚未确认，请先核对状态，不要重复提交。',
      );
    } finally {
      lock.current = false;
      if (alive.current) setBusy(false);
    }
  }
  return (
    <main className="flex min-h-screen items-center justify-center p-6">
      <section className="w-full max-w-md space-y-5" aria-label="首次设置">
        <h1 className="text-2xl font-semibold">初始化 API 工作空间</h1>
        <p className="text-sm text-muted-foreground">
          数据库、目录权限与密钥由程序自动准备。首次使用请设置超级管理员；没有默认账号密码。
        </p>
        {globalThis.location?.protocol === 'http:' && (
          <p role="note" className="notice">
            当前使用 HTTP 明文连接，密码和数据可能被截获；建议通过 HTTPS 访问。
          </p>
        )}
        {state === 'loading' && <p role="status">正在核对初始化状态…</p>}
        {state === 'unavailable' && (
          <p role="alert">
            初始化服务尚未就绪，请检查 Dockge 中的初始化任务结果后重试。
          </p>
        )}
        {state === 'initializing' && (
          <p role="status">已有初始化正在处理，请核对状态。</p>
        )}
        {state === 'pending' && (
          <form
            className="space-y-4"
            onSubmit={(event) => void form.handleSubmit(submit)(event)}
          >
            <fieldset className="space-y-4" disabled={busy || unknown}>
              <Field
                id="setup-code"
                label="一次性设置码"
                type="password"
                autoComplete="off"
                {...form.register('setup_code')}
                error={form.formState.errors.setup_code?.message}
              />
              <Field
                id="setup-username"
                label="管理员账号"
                autoComplete="off"
                {...form.register('username')}
                error={form.formState.errors.username?.message}
              />
              <Field
                id="setup-display"
                label="显示名称"
                {...form.register('display_name')}
                error={form.formState.errors.display_name?.message}
              />
              <Field
                id="setup-password"
                label="管理员密码"
                type="password"
                autoComplete="new-password"
                {...form.register('password')}
                error={form.formState.errors.password?.message}
              />
              <Field
                id="setup-confirm"
                label="确认密码"
                type="password"
                autoComplete="new-password"
                {...form.register('confirmation')}
                error={form.formState.errors.confirmation?.message}
              />
              <Button type="submit">
                {busy ? '正在设置…' : '创建超级管理员'}
              </Button>
            </fieldset>
          </form>
        )}
        {message && <p role="alert">{message}</p>}
        {state !== 'loading' && (
          <Button
            variant="outline"
            disabled={busy}
            onClick={() => {
              void check();
            }}
          >
            核对初始化状态
          </Button>
        )}
      </section>
    </main>
  );
}
