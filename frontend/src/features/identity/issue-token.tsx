import { useEffect, useRef, useState } from 'react';
import { useForm } from 'react-hook-form';
import { zodResolver } from '@hookform/resolvers/zod';
import type { z } from 'zod';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { ApiError } from '@/lib/http';
import { uncertainWrite } from '@/features/auth/feedback';
import { useSecretOperation } from '@/features/auth/use-secret-operation';
import { issuedTokenSchema, tokenForm, tokenScopes } from './token-contracts';

export function IssueToken({
  owner,
  actor,
  actions,
  onClose,
}: {
  owner: string;
  actor: string;
  actions: string[];
  onClose: () => Promise<void>;
}) {
  const { session } = useApplication();
  const operation = useSecretOperation();
  const alive = useRef(true);
  const [result, setResult] = useState<z.infer<typeof issuedTokenSchema>>();
  const [revealed, setRevealed] = useState(false);
  const [uncertain, setUncertain] = useState(false);
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  const form = useForm<z.infer<typeof tokenForm>>({
    resolver: zodResolver(tokenForm),
    defaultValues: { name: '', expires_in_days: 30, scopes: [] },
  });
  async function close() {
    alive.current = false;
    setResult(undefined);
    form.reset();
    await onClose();
  }
  async function submit(values: z.infer<typeof tokenForm>) {
    if (result || uncertain) return;
    await operation.run(async () => {
      try {
        const issued = await session.request({
          method: 'POST',
          path: `/users/${owner}/tokens`,
          body: values,
          schema: issuedTokenSchema.refine(
            (value) =>
              value.user_id === owner &&
              value.created_by === actor &&
              !value.revoked_at &&
              value.name === values.name &&
              value.scopes.length === values.scopes.length &&
              value.scopes.every((scope) =>
                values.scopes.some((chosen) => chosen === scope),
              ),
          ),
        });
        if (alive.current) {
          form.reset();
          setResult(issued);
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
      <section className="panel max-w-xl space-y-5" aria-label="Token交付">
        <h2 className="text-xl font-semibold">Token 已签发</h2>
        <p className="notice">
          原文仅在此处交付一次。请安全保存；关闭或离开后无法再次读取。不要发送到聊天或日志。
        </p>
        <Field
          id="issued-token"
          label="API Token 原文"
          readOnly
          autoComplete="off"
          type={revealed ? 'text' : 'password'}
          value={result.token}
        />
        <Button
          variant="outline"
          aria-pressed={revealed}
          onClick={() => setRevealed(!revealed)}
        >
          {revealed ? '隐藏 Token' : '显示 Token'}
        </Button>
        <p className="break-all text-xs text-muted-foreground">
          有效期（UTC）：{result.expires_at}
        </p>
        <Button
          onClick={() => {
            void close();
          }}
        >
          完成并清除 Token 原文
        </Button>
      </section>
    );
  if (uncertain)
    return (
      <section className="panel max-w-xl space-y-5">
        <h2 className="text-xl font-semibold">签发结果尚未确认</h2>
        <p role="alert" className="notice">
          不要重复签发。先按名称核对 Token
          列表；已签发但未收到原文时，确认并撤销该项，再显式签发新的凭据。列表不能恢复原文。
        </p>
        <Button
          onClick={() => {
            void close();
          }}
        >
          核对 Token 列表
        </Button>
      </section>
    );
  return (
    <section className="panel max-w-xl space-y-5">
      <h2 className="text-xl font-semibold">签发 API Token</h2>
      {operation.message && (
        <p role="alert" className="notice">
          {operation.message}
        </p>
      )}
      <form
        noValidate
        className="space-y-5"
        onSubmit={(event) => {
          void form.handleSubmit(submit)(event);
        }}
      >
        <Field
          id="token-name"
          label="Token 名称"
          autoComplete="off"
          disabled={operation.pending}
          error={form.formState.errors.name?.message}
          {...form.register('name')}
        />
        <Field
          id="token-days"
          label="有效期（天）"
          type="number"
          min={1}
          max={90}
          disabled={operation.pending}
          error={form.formState.errors.expires_in_days?.message}
          {...form.register('expires_in_days', { valueAsNumber: true })}
        />
        <fieldset className="space-y-3" disabled={operation.pending}>
          <legend className="mb-3 text-sm font-medium">最小访问权限</legend>
          {Object.entries(tokenScopes)
            .filter(
              ([scope]) =>
                (!scope.startsWith('data.claim') || actions.includes(scope)) &&
                (scope !== 'device.heartbeat' || actions.includes(scope)) &&
                (!scope.startsWith('task.') || actions.includes(scope)),
            )
            .map(([scope, label]) => (
              <label key={scope} className="flex items-center gap-3 text-sm">
                <input
                  type="checkbox"
                  value={scope}
                  {...form.register('scopes')}
                />
                {label}
              </label>
            ))}
          <p className="text-xs text-muted-foreground">
            提交结果核对需同时选择提交与元信息查询；原文读取独立授权，所有数据范围仅限自身。
          </p>
          <p className="text-xs text-muted-foreground">
            领取、领取记录查询、领取原文是三项独立权限，均不默认勾选；旧Token不会自动增加权限。
          </p>
          {form.formState.errors.scopes && (
            <p role="alert">{form.formState.errors.scopes.message}</p>
          )}
          <p className="text-xs text-muted-foreground">
            仅开放上列机器权限；不能签发用户管理或数据类型管理权限。服务端会核对签发者与目标权限的交集。
          </p>
        </fieldset>
        <div className="flex gap-3">
          <Button type="submit" disabled={operation.pending}>
            {operation.pending ? '正在签发…' : '确认签发'}
          </Button>
          <Button
            type="button"
            variant="outline"
            disabled={operation.pending}
            onClick={() => {
              void close();
            }}
          >
            取消签发
          </Button>
        </div>
      </form>
    </section>
  );
}
