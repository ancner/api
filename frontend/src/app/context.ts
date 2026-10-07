import { createContext, useContext } from 'react';
import type { ApplicationSession } from './session';

export interface ApplicationContext extends ApplicationSession {
  ready: boolean;
  ending: boolean;
  busy: boolean;
  notice: string | undefined;
  setNotice: (notice: string | undefined) => void;
  logout: () => Promise<void>;
  runSecret: (operation: () => Promise<void>) => Promise<void>;
}
export const applicationContext = createContext<ApplicationContext | null>(
  null,
);
export function useApplication() {
  const value = useContext(applicationContext);
  if (!value) throw new Error('Application provider is required');
  return value;
}
