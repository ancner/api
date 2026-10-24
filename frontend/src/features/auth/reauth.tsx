import { useRef, useState, type ReactNode } from 'react';
import { z } from 'zod';
import { useApplication } from '@/app/context';
import { ApiError } from '@/lib/http';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import { Modal } from '@/components/ui/dialog';
import { publicError } from './feedback';

type Pending = {
  resolve: (ok: boolean) => void;
};

/**
 * Sensitive actions need a password check made within the last few minutes. Instead of
 * sending people to the profile page, `withReauth` runs the action, and on
 * AUTH_REAUTH_REQUIRED asks for the password in a dialog and then retries once.
 * The password lives only in this dialog's state and is cleared immediately after use.
 */
export function useReauth(): {
  withReauth: <T>(action: () => Promise<T>) => Promise<T>;
  dialog: ReactNode;
} {
  const { session, runSecret } = useApplication();
  const [pending, setPending] = useState<Pending>();
  const [password, setPassword] = useState('');
  const [message, setMessage] = useState<string>();
  const [working, setWorking] = useState(false);
  const wait = useRef<Pending | undefined>(undefined);

  function ask(): Promise<boolean> {
    return new Promise((resolve) => {
      const next = { resolve };
      wait.current = next;
      setMessage(undefined);
      setPassword('');
      setPending(next);
    });
  }
  function finish(ok: boolean) {
    const current = wait.current;
    wait.current = undefined;
    setPending(undefined);
    setPassword('');
    current?.resolve(ok);
  }
  async function verify() {
    const secret = password;
    setPassword('');
    setWorking(true);
    setMessage(undefined);
    try {
      await runSecret(async () => {
        await session.request({
          method: 'POST',
          path: '/auth/reauthenticate',
          cookie: true,
          body: { password: secret },
          schema: z.object({}),
        });
      });
      finish(true);
    } catch (error) {
      setMessage(publicError(error));
    } finally {
      setWorking(false);
    }
  }
  async function withReauth<T>(action: () => Promise<T>): Promise<T> {
    try {
      return await action();
    } catch (error) {
      if (!(error instanceof ApiError) || error.code !== 'AUTH_REAUTH_REQUIRED')
        throw error;
    }
    if (!(await ask())) throw new ApiError(0, 'REAUTH_CANCELLED');
    return action();
  }
  const dialog = pending ? (
    <Modal
      title="请验证当前密码"
      description="这是敏感操作，需要近期密码验证。验证通过后会自动继续刚才的操作。"
      onClose={() => finish(false)}
    >
      <form
        className="space-y-4"
        noValidate
        onSubmit={(event) => {
          event.preventDefault();
          if (password && !working) void verify();
        }}
      >
        {message && (
          <p role="alert" className="notice">
            {message}
          </p>
        )}
        <Field
          id="reauth-password"
          label="当前密码"
          type="password"
          autoComplete="current-password"
          autoFocus
          value={password}
          disabled={working}
          onChange={(event) => setPassword(event.target.value)}
        />
        <div className="flex justify-end gap-2">
          <Button
            type="button"
            variant="outline"
            disabled={working}
            onClick={() => finish(false)}
          >
            取消
          </Button>
          <Button type="submit" disabled={working || !password}>
            {working ? '正在验证…' : '验证并继续'}
          </Button>
        </div>
      </form>
    </Modal>
  ) : null;
  return { withReauth, dialog };
}
