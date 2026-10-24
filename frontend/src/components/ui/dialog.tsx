import { useEffect, useRef, type ReactNode } from 'react';
import { Icon } from '@/components/layout/icons';

// Escape closes only the top-most modal (e.g. the password prompt above a form).
const openModals: symbol[] = [];

type Props = {
  title: string;
  description?: string;
  onClose: () => void;
  children: ReactNode;
  /** `drawer` slides in from the right (details); `dialog` is a centred modal (forms). */
  variant?: 'dialog' | 'drawer';
  wide?: boolean;
};

export function Modal({
  title,
  description,
  onClose,
  children,
  variant = 'dialog',
  wide,
}: Props) {
  const panel = useRef<HTMLDivElement>(null);
  useEffect(() => {
    const previous = document.activeElement as HTMLElement | null;
    const self = Symbol('modal');
    openModals.push(self);
    panel.current?.focus();
    const onKey = (event: KeyboardEvent) => {
      if (event.key === 'Escape' && openModals[openModals.length - 1] === self)
        onClose();
    };
    document.addEventListener('keydown', onKey);
    return () => {
      document.removeEventListener('keydown', onKey);
      openModals.splice(openModals.indexOf(self), 1);
      previous?.focus?.();
    };
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, []);
  const drawer = variant === 'drawer';
  return (
    <div
      className={drawer ? 'drawer-scrim' : 'dialog-scrim'}
      onMouseDown={(event) => {
        if (event.target === event.currentTarget) onClose();
      }}
    >
      <div
        ref={panel}
        role="dialog"
        aria-modal="true"
        aria-label={title}
        tabIndex={-1}
        className={`${drawer ? 'drawer' : 'dialog'} outline-none ${wide ? 'sm:max-w-4xl' : ''}`}
      >
        <div className="mb-4 flex items-start justify-between gap-4">
          <div>
            <h2 className="text-lg font-semibold">{title}</h2>
            {description && (
              <p className="mt-1 text-sm text-muted-foreground">
                {description}
              </p>
            )}
          </div>
          <button
            type="button"
            aria-label="关闭"
            className="rounded-md p-1.5 hover:bg-muted"
            onClick={onClose}
          >
            <Icon name="close" className="size-5" />
          </button>
        </div>
        {children}
      </div>
    </div>
  );
}
