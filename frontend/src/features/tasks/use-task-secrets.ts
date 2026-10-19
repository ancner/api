import { useEffect, useRef } from 'react';

// Each view owns its plaintext and cancellation. A hidden view cannot accept late secrets.
export function useTaskSecrets(clear: () => void) {
  const generation = useRef(0);
  const alive = useRef(false);
  const controller = useRef<AbortController | undefined>(undefined);
  const clearCurrent = useRef(clear);
  useEffect(() => {
    clearCurrent.current = clear;
  });
  useEffect(() => {
    alive.current = true;
    const epoch = generation;
    const hide = () => {
      if (document.visibilityState === 'hidden') {
        generation.current++;
        controller.current?.abort();
        clearCurrent.current();
      }
    };
    document.addEventListener('visibilitychange', hide);
    return () => {
      alive.current = false;
      epoch.current++;
      controller.current?.abort();
      document.removeEventListener('visibilitychange', hide);
    };
  }, []);
  return {
    begin() {
      controller.current?.abort();
      const next = new AbortController();
      controller.current = next;
      const version = ++generation.current;
      return {
        signal: next.signal,
        current: () =>
          alive.current &&
          generation.current === version &&
          document.visibilityState !== 'hidden',
      };
    },
    mounted: () => alive.current,
    clear() {
      generation.current++;
      controller.current?.abort();
      clearCurrent.current();
    },
  };
}
