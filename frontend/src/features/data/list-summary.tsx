export function ListSummary({
  filters,
  labels,
  scope,
  total,
  unit,
}: {
  filters: Record<string, string>;
  labels: Record<string, string>;
  scope: string;
  total: number | undefined;
  unit: string;
}) {
  return (
    <aside aria-label="当前查询条件" className="space-y-2 text-sm">
      <p>{scope}</p>
      <p>输入条件后点击查询才会应用；重置将清空条件并返回第一页。</p>
      {Object.keys(filters).length ? (
        <ul className="space-y-1 break-all">
          {Object.entries(filters).map(([key, value]) => (
            <li key={key}>
              已应用{labels[key] ?? key}：{value}
            </li>
          ))}
        </ul>
      ) : (
        <p>已应用筛选：无附加条件。</p>
      )}
      {total !== undefined && (
        <p role="status">
          当前筛选匹配{total}项{unit}；数量来自本次查询，不代表实时可领取库存。
        </p>
      )}
    </aside>
  );
}
