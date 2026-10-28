function display(value: unknown): string {
  if (value === null || value === undefined) return '—';
  if (typeof value === 'object') return JSON.stringify(value, null, 2);
  if (typeof value === 'boolean') return value ? '是' : '否';
  return String(value);
}

/** Key/value table for a decrypted payload (JSON values are pretty-printed). */
export function PayloadView({
  value,
  label = '数据原文',
}: {
  value: Record<string, unknown>;
  label?: string;
}) {
  return (
    <dl
      aria-label={label}
      className="grid grid-cols-[8rem_1fr] gap-x-4 gap-y-2 rounded-lg border border-border p-4 text-sm"
    >
      {Object.entries(value).map(([k, v]) => (
        <div key={k} className="contents">
          <dt className="font-mono text-xs text-muted-foreground">{k}</dt>
          <dd
            className={`break-all ${typeof v === 'object' && v !== null ? 'whitespace-pre-wrap font-mono text-xs' : 'whitespace-pre-wrap'}`}
          >
            {display(v)}
          </dd>
        </div>
      ))}
    </dl>
  );
}
