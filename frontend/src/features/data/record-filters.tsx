import { useState } from 'react';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import type { DataType } from './contracts';
import {
  pageSizes,
  timeLabels,
  type RecordQuery,
  type TimeRange,
} from './record-query';
import type { DataRoute } from './routes';

type Chip = { key: string; label: string; clear: Partial<RecordQuery> };

export function RecordFilterBar({
  query,
  set,
  clear,
  types,
  routes,
  selected,
  seeAll,
  stateName,
}: {
  query: RecordQuery;
  set: (patch: Partial<RecordQuery>) => void;
  clear: () => void;
  types: DataType[];
  routes: DataRoute[];
  selected: DataType | undefined;
  seeAll: boolean;
  stateName: (status: never) => string;
}) {
  const [text, setText] = useState(query.q);
  const [field, setField] = useState('');
  const [value, setValue] = useState('');
  const listed = selected?.definition.projections.map((p) => p.code) ?? [];
  const inRoute = types.filter(
    (t) => !query.route || t.route_id === query.route,
  );
  const routeName = routes.find((r) => r.id === query.route)?.name;
  const chips: Chip[] = [];
  if (query.route && routeName)
    chips.push({
      key: 'route',
      label: `路由：${routeName}`,
      clear: { route: '' },
    });
  if (query.type && selected)
    chips.push({
      key: 'type',
      label: `模型：${selected.name}`,
      clear: { type: '' },
    });
  if (query.status)
    chips.push({
      key: 'status',
      label: `状态：${stateName(query.status as never)}`,
      clear: { status: '' },
    });
  if (query.range !== 'all')
    chips.push({
      key: 'range',
      label:
        query.range === 'custom'
          ? `时间：${query.from.replace('T', ' ') || '…'} ~ ${query.to.replace('T', ' ') || '…'}`
          : `时间：${timeLabels[query.range]}`,
      clear: { range: 'all', from: '', to: '' },
    });
  if (query.q)
    chips.push({ key: 'q', label: `关键字：${query.q}`, clear: { q: '' } });
  for (const [code, v] of Object.entries(query.fields))
    chips.push({
      key: `f.${code}`,
      label: `${code} = ${v}`,
      clear: { fields: { ...query.fields, [code]: '' } },
    });
  if (query.owner)
    chips.push({ key: 'owner', label: '指定提交者', clear: { owner: '' } });

  const addField = () => {
    if (!field || value.trim() === '') return;
    set({ fields: { ...query.fields, [field]: value.trim() } });
    setValue('');
  };

  return (
    <section className="panel space-y-3" aria-label="筛选">
      <div className="grid gap-3 sm:grid-cols-2 lg:grid-cols-4">
        <label className="space-y-1 text-xs font-medium text-muted-foreground">
          路由
          <select
            className="select block w-full text-sm text-foreground"
            aria-label="路由"
            value={query.route}
            onChange={(e) => set({ route: e.target.value })}
          >
            <option value="">全部路由</option>
            {routes.map((r) => (
              <option key={r.id} value={r.id}>
                {r.name}
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1 text-xs font-medium text-muted-foreground">
          数据模型
          <select
            className="select block w-full text-sm text-foreground"
            aria-label="数据模型"
            value={query.type}
            onChange={(e) => set({ type: e.target.value })}
          >
            <option value="">全部模型</option>
            {inRoute.map((t) => (
              <option key={t.id} value={t.id}>
                {t.name}（{t.code}）
              </option>
            ))}
          </select>
        </label>
        <label className="space-y-1 text-xs font-medium text-muted-foreground">
          提交时间
          <select
            className="select block w-full text-sm text-foreground"
            aria-label="时间范围"
            value={query.range}
            onChange={(e) =>
              set({
                range: e.target.value as TimeRange,
                ...(e.target.value === 'custom' ? {} : { from: '', to: '' }),
              })
            }
          >
            {(Object.keys(timeLabels) as TimeRange[]).map((r) => (
              <option key={r} value={r}>
                {timeLabels[r]}
              </option>
            ))}
          </select>
        </label>
        <div className="grid grid-cols-2 gap-3">
          <label className="space-y-1 text-xs font-medium text-muted-foreground">
            排序
            <select
              className="select block w-full text-sm text-foreground"
              aria-label="排序"
              value={query.order}
              onChange={(e) =>
                set({ order: e.target.value === 'desc' ? 'desc' : 'asc' })
              }
            >
              <option value="asc">最早在前</option>
              <option value="desc">最新在前</option>
            </select>
          </label>
          <label className="space-y-1 text-xs font-medium text-muted-foreground">
            每页
            <select
              className="select block w-full text-sm text-foreground"
              aria-label="每页条数"
              value={query.size}
              onChange={(e) => set({ size: Number(e.target.value) })}
            >
              {pageSizes.map((n) => (
                <option key={n} value={n}>
                  {n} 条
                </option>
              ))}
            </select>
          </label>
        </div>
      </div>

      {query.range === 'custom' && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <input
            type="datetime-local"
            className="select"
            aria-label="开始时间"
            value={query.from}
            onChange={(e) => set({ from: e.target.value })}
          />
          <span className="text-muted-foreground">至</span>
          <input
            type="datetime-local"
            className="select"
            aria-label="结束时间"
            value={query.to}
            onChange={(e) => set({ to: e.target.value })}
          />
          <span className="text-xs text-muted-foreground">
            按你本地时区，留空表示不限
          </span>
        </div>
      )}

      <div className="flex flex-wrap items-center gap-2">
        <form
          className="relative min-w-56 flex-1"
          onSubmit={(e) => {
            e.preventDefault();
            set({ q: text.trim() });
          }}
        >
          <Icon
            name="search"
            className="pointer-events-none absolute left-3 top-3 size-4 text-muted-foreground"
          />
          <input
            aria-label="关键字搜索"
            className="select w-full pl-9"
            placeholder="搜索列表字段的内容（全部数据，回车搜索）"
            value={text}
            onChange={(e) => setText(e.target.value)}
          />
        </form>
        <Button
          size="sm"
          variant="outline"
          onClick={() => set({ q: text.trim() })}
        >
          搜索
        </Button>
        {seeAll && (
          <input
            aria-label="按提交者编号筛选"
            className="select w-64 font-mono text-xs"
            placeholder="提交者编号（可选）"
            value={query.owner}
            onChange={(e) => set({ owner: e.target.value.trim() })}
          />
        )}
      </div>

      {selected && listed.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 text-sm">
          <span className="text-muted-foreground">字段筛选：</span>
          <select
            className="select"
            aria-label="筛选字段"
            value={field}
            onChange={(e) => setField(e.target.value)}
          >
            <option value="">选择字段</option>
            {listed.map((code) => (
              <option key={code} value={code}>
                {code}
              </option>
            ))}
          </select>
          <span className="text-muted-foreground">等于</span>
          <input
            className="select w-44"
            aria-label="筛选值"
            placeholder="值"
            value={value}
            onChange={(e) => setValue(e.target.value)}
            onKeyDown={(e) => e.key === 'Enter' && addField()}
          />
          <Button
            size="sm"
            variant="outline"
            disabled={!field || value.trim() === ''}
            onClick={addField}
          >
            添加
          </Button>
          <span className="text-xs text-muted-foreground">
            只能筛选“列表显示”的字段，最多 4 个条件
          </span>
        </div>
      )}

      {chips.length > 0 && (
        <div className="flex flex-wrap items-center gap-2 border-t border-border pt-3">
          {chips.map((chip) => (
            <button
              key={chip.key}
              className="inline-flex items-center gap-1 rounded-full border border-border bg-muted px-2.5 py-1 text-xs hover:bg-background"
              aria-label={`移除筛选 ${chip.label}`}
              onClick={() => {
                set(chip.clear);
                if (chip.key === 'q') setText('');
              }}
            >
              {chip.label}
              <Icon name="close" className="size-3" />
            </button>
          ))}
          <Button
            size="sm"
            variant="outline"
            onClick={() => {
              clear();
              setText('');
            }}
          >
            清除全部筛选
          </Button>
        </div>
      )}
    </section>
  );
}
