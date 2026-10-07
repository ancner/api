import { useEffect, useRef, useState } from 'react';
import { publicError } from './feedback';
import { useApplication } from '@/app/context';

// Secrets belong to a form/request, never a Query mutation cache.
export function useSecretOperation() {
  const { runSecret } = useApplication();
  const busy = useRef(false);
  const alive = useRef(true);
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  useEffect(() => {
    alive.current = true;
    return () => {
      alive.current = false;
    };
  }, []);
  async function run(operation: () => Promise<void>) {
    if (busy.current) return;
    busy.current = true;
    setPending(true);
    setMessage(undefined);
    try {
      await runSecret(operation);
    } catch (error: unknown) {
      if (alive.current) setMessage(publicError(error));
    } finally {
      busy.current = false;
      if (alive.current) setPending(false);
    }
  }
  return { pending, message, run };
}
