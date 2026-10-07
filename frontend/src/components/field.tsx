import type { ComponentProps } from 'react';
import { Input } from './ui/input';

export function Field({
  label,
  error,
  hint,
  id,
  ...props
}: ComponentProps<'input'> & {
  id: string;
  label: string;
  error?: string;
  hint?: string;
}) {
  const description = error ?? hint;
  return (
    <div className="space-y-2">
      <label htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      <Input
        id={id}
        aria-invalid={Boolean(error)}
        aria-describedby={description ? `${id}-description` : undefined}
        {...props}
      />
      {description && (
        <p
          id={`${id}-description`}
          className={
            error ? 'text-sm text-destructive' : 'text-xs text-muted-foreground'
          }
        >
          {description}
        </p>
      )}
    </div>
  );
}
