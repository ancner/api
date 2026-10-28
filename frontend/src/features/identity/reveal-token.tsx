import { useEffect, useRef, useState } from 'react';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { publicError } from '@/features/auth/feedback';
import { useReauth } from '@/features/auth/reauth';
import { ApiError } from '@/lib/http';
import type { tokenSchema } from './token-contracts';

const revealed = z.object({
  token: z.string().regex(/^apt1\.[0-9a-f-]{36}\.[A-Za-z0-9_-]{43}$/),
});

type Item = z.infer<typeof tokenSchema>;

/** Super administrators can read back the original text of a still-valid token (audited). */
export function RevealToken({
  ownerId,
  item,
  path,
}: {
  ownerId: string;
  item: Item;
  /** Read back through another resource (model access keys) instead of the user's tokens. */
  path?: string;
}) {
  const { session } = useApplication();
  const { withReauth, dialog } = useReauth();
  const [value, setValue] = useState<string>();
  const [shown, setShown] = useState(false);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  const [copied, setCopied] = useState(false);
  const [opened] = useState(() => Date.now());
  const alive = useRef(true);
  useEffect(() => {
    alive.current = true;
    // Never keep the secret in a hidden tab.
    const hide = () => {
      if (document.visibilityState === 'hidden') setValue(undefined);
    };
    document.addEventListener('visibilitychange', hide);
    return () => {
      alive.current = false;
      document.removeEventListener('visibilitychange', hide);
    };
  }, []);

  async function reveal() {
    setPending(true);
    setMessage(undefined);
    try {
      const result = await withReauth(() =>
        session.request({
          method: 'GET',
          path: path ?? `/users/${ownerId}/tokens/${item.id}/secret`,
          schema: revealed.refine((v) => v.token.split('.')[1] === item.id),
        }),
      );
      if (alive.current) {
        setValue(result.token);
        setShown(false);
      }
    } catch (error) {
      if (!alive.current) return;
      setMessage(
        error instanceof ApiError && error.status === 404
          ? '无法读取：该 Token 签发时未保存原文（旧 Token），或已撤销、已过期。'
          : publicError(error),
      );
    } finally {
      if (alive.current) setPending(false);
    }
  }

  if (Date.parse(item.expires_at) <= opened) return null;
  return (
    <div className="space-y-2">
      {message && (
        <p role="alert" className="text-xs text-destructive">
          {message}
        </p>
      )}
      {value === undefined ? (
        <Button
          variant="outline"
          size="sm"
          disabled={pending}
          onClick={() => void reveal()}
        >
          <Icon name="eye" />
          {pending ? '正在读取…' : '查看原文'}
        </Button>
      ) : (
        <div className="space-y-2">
          <code
            aria-label="Token 原文"
            className="block break-all rounded-md bg-muted p-2 text-xs"
          >
            {shown ? value : `${value.slice(0, 5)}${'•'.repeat(24)}`}
          </code>
          <div className="flex gap-2">
            <Button
              variant="outline"
              size="sm"
              onClick={() => setShown(!shown)}
            >
              {shown ? '隐藏' : '显示'}
            </Button>
            <Button
              variant="outline"
              size="sm"
              onClick={() => {
                void navigator.clipboard?.writeText(value).then(() => {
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
              onClick={() => setValue(undefined)}
            >
              清除
            </Button>
          </div>
        </div>
      )}
      {dialog}
    </div>
  );
}
