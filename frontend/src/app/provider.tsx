import { useEffect, useRef, useState, type ReactNode } from 'react';
import { ApiError } from '@/lib/http';
import { applicationContext } from './context';
import type { ApplicationSession } from './session';

export function ApplicationProvider({
  application,
  children,
}: {
  application: ApplicationSession;
  children: ReactNode;
}) {
  const [ready, setReady] = useState(false);
  const [ending, setEnding] = useState(false);
  const [busy, setBusy] = useState(false);
  const locked = useRef(false);
  const [notice, setNotice] = useState<string>();
  useEffect(() => {
    let active = true;
    void application.session
      .initialize()
      .catch(() => undefined)
      .finally(() => {
        if (active) setReady(true);
      });
    return () => {
      active = false;
    };
  }, [application]);

  async function logout() {
    setEnding(true);
    setNotice(undefined);
    try {
      await application.session.logout();
      setNotice('已退出登录。');
    } catch {
      setNotice('本机登录信息已清除，但服务端退出尚未确认。请重新登录核对。');
    } finally {
      setEnding(false);
    }
  }

  async function runSecret(operation: () => Promise<void>) {
    if (locked.current) throw new ApiError(0, 'AUTH_OPERATION_PENDING');
    locked.current = true;
    setBusy(true);
    try {
      await operation();
    } finally {
      locked.current = false;
      setBusy(false);
    }
  }

  return (
    <applicationContext.Provider
      value={{
        ...application,
        ready,
        ending,
        busy,
        notice,
        setNotice,
        logout,
        runSecret,
      }}
    >
      {children}
    </applicationContext.Provider>
  );
}
