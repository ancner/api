import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import { publicError } from '@/features/auth/feedback';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { RevealToken } from '@/features/identity/reveal-token';
import {
  issuedTokenSchema,
  tokenSchema,
} from '@/features/identity/token-contracts';
import type { Profile } from '@/features/auth/profile';
import { dataError, type DataType } from './contracts';
import { formatTime } from './hooks';
import { useDataBoundary } from './use-data-boundary';

// Claiming always returns the content, so there is no separate "read content" switch.
const keyScopes = {
  'data.submit': '提交数据',
  'data.claim': '领取数据',
  'data.claim.read': '查看自己的领取记录',
} as const;
const NEVER_YEAR = 2100;
type Scope = keyof typeof keyScopes;
const listSchema = z.object({
  items: z.array(tokenSchema).max(500),
  total: z.number().int().nonnegative(),
});

/** Guest credentials bound to one model: issue, list, read back, revoke (managers only). */
export function AccessKeys({
  type,
  profile,
}: {
  type: DataType;
  profile: Profile;
}) {
  const authority = useDataBoundary(profile);
  const { session, queries } = useApplication();
  const base = `/data-types/${type.id}/access-keys`;
  const key = ['data', authority, 'access-keys', type.id];
  const keys = useQuery({
    queryKey: key,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: base,
        signal,
        schema: listSchema,
      }),
  });
  const [name, setName] = useState('');
  const [days, setDays] = useState('30');
  const [unlimited, setUnlimited] = useState(false);
  const [scopes, setScopes] = useState<Set<Scope>>(
    new Set(['data.submit', 'data.claim']),
  );
  const [opened] = useState(() => Date.now());
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const [fresh, setFresh] = useState<string>();
  const [copied, setCopied] = useState(false);
  const refresh = () => queries.invalidateQueries({ queryKey: key });
  const daysNumber = Number(days);
  const valid =
    name.trim().length > 0 &&
    scopes.size > 0 &&
    (unlimited ||
      (Number.isInteger(daysNumber) && daysNumber >= 1 && daysNumber <= 3650));

  async function issue() {
    setPending(true);
    setMessage(undefined);
    setFresh(undefined);
    try {
      const issued = await session.request({
        method: 'POST',
        path: base,
        body: {
          name: name.trim(),
          scopes: [...scopes],
          expires_in_days: unlimited ? null : daysNumber,
        },
        schema: issuedTokenSchema,
      });
      setFresh(issued.token);
      setName('');
      void refresh();
    } catch (error) {
      setMessage(dataError(error) ?? publicError(error));
    } finally {
      setPending(false);
    }
  }
  async function revoke(id: string) {
    await act(id, 'POST', `${base}/${id}/revoke`);
  }
  async function remove(id: string) {
    if (!window.confirm('删除后该密钥立即失效，且不再出现在列表里，确定删除？'))
      return;
    await act(id, 'DELETE', `${base}/${id}`);
  }
  async function act(_id: string, method: 'POST' | 'DELETE', path: string) {
    setPending(true);
    setMessage(undefined);
    try {
      await session.request({ method, path, schema: z.object({}) });
      void refresh();
    } catch (error) {
      setMessage(dataError(error) ?? publicError(error));
    } finally {
      setPending(false);
    }
  }

  return (
    <section className="space-y-4" aria-label="访问密钥">
      <div>
        <h3 className="text-sm font-semibold">访问密钥（游客凭据）</h3>
        <p className="mt-1 text-xs leading-5 text-muted-foreground">
          给没有账号的调用方签发，只对本模型有效，可随时撤销。需要先在上方把“提交/领取”的权限设为“成员
          + 访问密钥”或“公开”，密钥才会生效。
        </p>
      </div>
      {message && (
        <p role="alert" className="notice text-destructive">
          {message}
        </p>
      )}
      {fresh && (
        <div className="notice space-y-2">
          <p className="text-sm">
            新密钥已签发。之后也可以在下方列表中“查看原文”。
          </p>
          <code className="block break-all rounded-md bg-muted p-2 text-xs">
            {fresh}
          </code>
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                void navigator.clipboard?.writeText(fresh).then(() => {
                  setCopied(true);
                  setTimeout(() => setCopied(false), 1500);
                });
              }}
            >
              <Icon name="copy" />
              {copied ? '已复制' : '复制'}
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => setFresh(undefined)}
            >
              关闭
            </Button>
          </div>
        </div>
      )}

      {keys.isPending ? (
        <p className="text-sm text-muted-foreground">正在读取…</p>
      ) : keys.isError ? (
        <p role="alert" className="text-sm text-destructive">
          {dataError(keys.error) ?? publicError(keys.error)}
        </p>
      ) : keys.data.items.length === 0 ? (
        <p className="text-sm text-muted-foreground">还没有签发过访问密钥。</p>
      ) : (
        <ul className="divide-y divide-border rounded-lg border border-border">
          {keys.data.items.map((item) => {
            const expired = Date.parse(item.expires_at) <= opened;
            const live = !item.revoked_at && !expired;
            return (
              <li key={item.id} className="space-y-2 p-3 text-sm">
                <div className="flex flex-wrap items-center justify-between gap-2">
                  <span className="font-medium">{item.name}</span>
                  <span
                    className={
                      live ? 'badge badge-success' : 'badge badge-warning'
                    }
                  >
                    {item.revoked_at ? '已撤销' : expired ? '已过期' : '有效'}
                  </span>
                </div>
                <p className="text-xs text-muted-foreground">
                  权限：
                  {item.scopes
                    .filter((s) => s in keyScopes)
                    .map((s) => keyScopes[s as Scope])
                    .join('、')}
                  ·{' '}
                  {new Date(item.expires_at).getFullYear() >= NEVER_YEAR
                    ? '永不过期'
                    : `有效期至 ${formatTime(item.expires_at)}`}
                </p>
                <div className="flex flex-wrap items-start gap-2">
                  {live && (
                    <>
                      {item.revealable && (
                        <RevealToken
                          ownerId={item.user_id}
                          item={item}
                          path={`${base}/${item.id}/secret`}
                        />
                      )}
                      <Button
                        variant="outline"
                        size="sm"
                        disabled={pending}
                        onClick={() => void revoke(item.id)}
                      >
                        撤销
                      </Button>
                    </>
                  )}
                  <Button
                    variant="outline"
                    size="sm"
                    className="text-destructive"
                    disabled={pending}
                    onClick={() => void remove(item.id)}
                  >
                    删除
                  </Button>
                </div>
              </li>
            );
          })}
        </ul>
      )}

      <div className="space-y-3 rounded-lg border border-border p-3">
        <p className="text-sm font-medium">签发新密钥</p>
        <div className="grid gap-3 sm:grid-cols-[1fr_8rem]">
          <input
            className="select"
            aria-label="密钥名称"
            placeholder="名称，如：合作方 A"
            maxLength={100}
            value={name}
            disabled={pending}
            onChange={(e) => setName(e.target.value)}
          />
          <input
            className="select"
            aria-label="有效期（天）"
            inputMode="numeric"
            placeholder={unlimited ? '不限' : '天数 1-3650'}
            value={unlimited ? '' : days}
            disabled={pending || unlimited}
            onChange={(e) => setDays(e.target.value)}
          />
        </div>
        <label className="flex items-center gap-1.5 text-sm">
          <input
            type="checkbox"
            checked={unlimited}
            disabled={pending}
            onChange={(e) => setUnlimited(e.target.checked)}
          />
          永不过期（需要时可随时撤销或删除）
        </label>
        <div className="flex flex-wrap gap-x-5 gap-y-2 text-sm">
          {(Object.keys(keyScopes) as Scope[]).map((scope) => (
            <label key={scope} className="flex items-center gap-1.5">
              <input
                type="checkbox"
                checked={scopes.has(scope)}
                disabled={pending}
                onChange={(e) => {
                  const next = new Set(scopes);
                  if (e.target.checked) next.add(scope);
                  else next.delete(scope);
                  setScopes(next);
                }}
              />
              {keyScopes[scope]}
            </label>
          ))}
        </div>
        <Button disabled={pending || !valid} onClick={() => void issue()}>
          {pending ? '请稍候…' : '签发密钥'}
        </Button>
      </div>
    </section>
  );
}
