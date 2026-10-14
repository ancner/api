import type { ComponentProps } from 'react';
export function JsonField({
  id,
  label,
  error,
  ...props
}: ComponentProps<'textarea'> & { id: string; label: string; error?: string }) {
  return (
    <div className="space-y-2">
      <label htmlFor={id} className="block text-sm font-medium">
        {label}
      </label>
      <textarea
        id={id}
        className="min-h-40 w-full rounded-md border border-input bg-background p-3 font-mono text-sm"
        spellCheck={false}
        autoComplete="off"
        aria-invalid={Boolean(error)}
        aria-describedby={error ? `${id}-error` : undefined}
        {...props}
      />
      {error && (
        <p id={`${id}-error`} className="text-sm text-destructive">
          {error}
        </p>
      )}
    </div>
  );
}
