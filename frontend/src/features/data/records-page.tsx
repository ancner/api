import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useOutletContext, useSearchParams } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import {
  allows,
  dataError,
  recordPageSchema,
  type DataRecord,
} from './contracts';
import { formatTime, typeIndex, useAllTypes, useUserNames } from './hooks';
import { ImportDialog } from './import-dialog';
import { csvEscape } from './model';
import { PublishDialog } from './publish-dialog';
import { RecordDrawer } from './record-drawer';
import { permitsClaim } from '@/features/claims/permissions';
import { RecordFormDialog } from './record-form';
import { StatisticsPanel } from './statistics-panel';
import { useDataBoundary } from './use-data-boundary';

const PAGE_SIZE = 20;
type Range = 'all' | 'today' | '7d' | '30d';
const rangeLabels: Record<Range, string> = {
  all: '全部时间',
  today: '今天',
  '7d': '近7天',
  '30d': '近30天',
};

function rangeFilter(range: Range): Record<string, string> {
  if (range === 'all') return {};
  const now = new Date();
  const from =
    range === 'today'
      ? new Date(now.getFullYear(), now.getMonth(), now.getDate())
      : new Date(now.getTime() - (range === '7d' ? 7 : 30) * 86400000);
  return { created_from: from.toISOString() };
}

function cell(value: unknown) {
  if (value === undefined || value === null || value === '')
    return <span className="text-muted-foreground">—</span>;
  if (typeof value === 'boolean') return value ? '是' : '否';
  return String(value);
}

export function RecordsPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { session, queries } = useApplication();
  const [params, setParams] = useSearchParams();
  const [page, setPage] = useState(1);
  const [range, setRange] = useState<Range>('all');
  const [owner, setOwner] = useState('');
  const [quick, setQuick] = useState('');
  const [adding, setAdding] = useState(false);
  const [importing, setImporting] = useState(false);
  const [opened, setOpened] = useState<DataRecord>();
  const [checked, setChecked] = useState<Set<string>>(new Set());
  const [publishing, setPublishing] = useState(false);
  const types = useAllTypes(profile);
  const ownerName = useUserNames(profile);
  const typeMap = typeIndex(types.data);
  const typeId = params.get('type') ?? '';
  const selected = typeMap.get(typeId);
  const canRead = allows(profile, 'data.read');
  const canSubmit = allows(profile, 'data.submit');
  const canPublish = permitsClaim(profile, 'data.publish.manage');
  const seeAll =
    ['admin', 'super_admin'].includes(profile.role) &&
    profile.ranges['data.read']?.includes('all');
  const activeTypes = (types.data ?? []).filter((t) => t.status === 'active');
  const records = useQuery({
    queryKey: ['data', authority, 'records', typeId, owner, range, page],
    enabled: canRead,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-records',
        params: {
          ...(typeId ? { type_id: typeId } : {}),
          ...(owner ? { owner_id: owner } : {}),
          ...rangeFilter(range),
          page,
          page_size: PAGE_SIZE,
        },
        signal,
        schema: recordPageSchema.refine(
          (v) => v.page === page && v.page_size === PAGE_SIZE,
        ),
      }),
  });
  const refresh = () =>
    queries.invalidateQueries({ queryKey: ['data', authority, 'records'] });
  if (!canRead && !canSubmit)
    return <p role="alert">当前账号没有数据查看或接收权限。</p>;

  const columns = selected?.definition.projections.map((p) => p.code) ?? [];
  const rows = (records.data?.items ?? []).filter(
    (row) =>
      !quick.trim() ||
      JSON.stringify(Object.values(row.projection))
        .toLowerCase()
        .includes(quick.trim().toLowerCase()),
  );
  const total = records.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));

  function exportPage() {
    const header = [...columns, '提交者', '提交时间'];
    const lines = [
      header.map(csvEscape).join(','),
      ...rows.map((r) =>
        [
          ...columns.map((c) => r.projection[c]),
          ownerName(r.owner_id),
          formatTime(r.created_at),
        ]
          .map(csvEscape)
          .join(','),
      ),
    ];
    const url = URL.createObjectURL(
      new Blob(['﻿' + lines.join('\n')], { type: 'text/csv;charset=utf-8' }),
    );
    const link = document.createElement('a');
    link.href = url;
    link.download = `${selected?.code ?? '数据'}-第${page}页.csv`;
    link.click();
    URL.revokeObjectURL(url);
  }
  const changeType = (id: string) => {
    setParams(id ? { type: id } : {});
    setPage(1);
    setChecked(new Set());
    setQuick('');
  };

  return (
    <main className="space-y-5">
      <div className="page-head">
        <div>
          <h1 className="page-title">数据列表</h1>
          <p className="page-desc">
            {selected
              ? `${selected.name} · 共 ${total} 条`
              : `全部数据模型 · 共 ${total} 条`}
          </p>
        </div>
        {canSubmit && activeTypes.length > 0 && (
          <div className="flex flex-wrap gap-2">
            <Button variant="outline" onClick={() => setImporting(true)}>
              <Icon name="upload" />
              批量导入
            </Button>
            <Button onClick={() => setAdding(true)}>
              <Icon name="plus" />
              新增数据
            </Button>
          </div>
        )}
      </div>

      {types.data && types.data.length > 0 && (
        <div
          className="flex flex-wrap gap-2"
          role="tablist"
          aria-label="数据模型"
        >
          {[{ id: '', name: '全部' }, ...types.data].map((t) => (
            <button
              key={t.id || 'all'}
              role="tab"
              aria-selected={typeId === t.id}
              className={`rounded-full border px-3.5 py-1.5 text-sm transition-colors ${
                typeId === t.id
                  ? 'border-primary bg-primary-soft font-medium text-primary'
                  : 'border-border bg-background hover:bg-muted'
              }`}
              onClick={() => changeType(t.id)}
            >
              {t.name}
            </button>
          ))}
        </div>
      )}

      <section className="panel !p-0 overflow-hidden">
        {canRead && (
          <div className="flex flex-wrap items-center gap-3 border-b border-border p-4">
            <select
              aria-label="时间范围"
              className="select"
              value={range}
              onChange={(e) => {
                setRange(e.target.value as Range);
                setPage(1);
              }}
            >
              {(Object.keys(rangeLabels) as Range[]).map((r) => (
                <option key={r} value={r}>
                  {rangeLabels[r]}
                </option>
              ))}
            </select>
            {seeAll && (
              <input
                aria-label="按提交者编号筛选"
                className="select w-72 font-mono text-xs"
                placeholder="提交者编号（可选）"
                value={owner}
                onChange={(e) => {
                  setOwner(e.target.value.trim());
                  setPage(1);
                }}
              />
            )}
            <div className="relative min-w-48 flex-1">
              <Icon
                name="search"
                className="pointer-events-none absolute left-3 top-3 size-4 text-muted-foreground"
              />
              <input
                aria-label="在当前页中搜索"
                className="select w-full pl-9"
                placeholder="在当前页中搜索"
                value={quick}
                onChange={(e) => setQuick(e.target.value)}
              />
            </div>
            <Button
              variant="outline"
              size="sm"
              disabled={records.isFetching}
              onClick={() => void records.refetch()}
            >
              <Icon name="refresh" />
              刷新
            </Button>
            {canPublish && (
              <Button
                size="sm"
                disabled={checked.size === 0}
                onClick={() => setPublishing(true)}
              >
                <Icon name="publish" />
                发布选中{checked.size ? `（${checked.size}）` : ''}
              </Button>
            )}
            <Button
              variant="outline"
              size="sm"
              disabled={rows.length === 0}
              onClick={exportPage}
            >
              <Icon name="download" />
              导出本页
            </Button>
          </div>
        )}
        {!canRead ? (
          <p className="p-6 text-sm text-muted-foreground">
            当前账号只能提交数据，不能查看数据列表。
          </p>
        ) : records.isPending ? (
          <p role="status" className="p-6 text-sm text-muted-foreground">
            正在读取数据…
          </p>
        ) : records.isError ? (
          <div className="space-y-3 p-6">
            <p role="alert">
              {dataError(records.error) ?? publicError(records.error)}
            </p>
            <Button variant="outline" onClick={() => void records.refetch()}>
              重新读取
            </Button>
          </div>
        ) : rows.length === 0 ? (
          <div className="p-12 text-center">
            <p className="font-medium">
              {total === 0 ? '还没有数据' : '当前页没有匹配的数据'}
            </p>
            <p className="mt-1 text-sm text-muted-foreground">
              {total === 0 && canSubmit
                ? '点击右上角“新增数据”或“批量导入”开始。'
                : '换个时间范围或模型试试。'}
            </p>
          </div>
        ) : (
          <div className="table-wrap !rounded-none !border-0">
            <table className="data-table">
              <thead>
                <tr>
                  {canPublish && (
                    <th className="w-10">
                      <input
                        type="checkbox"
                        aria-label="选择本页全部"
                        checked={
                          rows.length > 0 &&
                          rows.every((r) => checked.has(r.id))
                        }
                        onChange={(e) =>
                          setChecked(
                            e.target.checked
                              ? new Set(rows.map((r) => r.id))
                              : new Set(),
                          )
                        }
                      />
                    </th>
                  )}
                  {selected ? (
                    columns.map((c) => <th key={c}>{c}</th>)
                  ) : (
                    <>
                      <th>数据模型</th>
                      <th>内容</th>
                    </>
                  )}
                  {seeAll && <th>提交者</th>}
                  <th>提交时间</th>
                </tr>
              </thead>
              <tbody>
                {rows.map((row) => (
                  <tr
                    key={row.id}
                    data-clickable="true"
                    onClick={() => setOpened(row)}
                  >
                    {canPublish && (
                      <td onClick={(e) => e.stopPropagation()}>
                        <input
                          type="checkbox"
                          aria-label="选择此行"
                          checked={checked.has(row.id)}
                          onChange={(e) => {
                            const next = new Set(checked);
                            if (e.target.checked) next.add(row.id);
                            else next.delete(row.id);
                            setChecked(next);
                          }}
                        />
                      </td>
                    )}
                    {selected ? (
                      columns.map((c) => (
                        <td key={c}>{cell(row.projection[c])}</td>
                      ))
                    ) : (
                      <>
                        <td className="whitespace-nowrap">
                          <span className="badge badge-primary">
                            {typeMap.get(row.type_id)?.name ??
                              row.type_id.slice(0, 8)}
                          </span>
                        </td>
                        <td className="max-w-md">
                          {Object.keys(row.projection).length === 0 ? (
                            <span className="text-muted-foreground">
                              （无列表显示字段）
                            </span>
                          ) : (
                            Object.entries(row.projection).map(([k, v]) => (
                              <span key={k} className="mr-3 inline-block">
                                <span className="text-muted-foreground">
                                  {k}：
                                </span>
                                {cell(v)}
                              </span>
                            ))
                          )}
                        </td>
                      </>
                    )}
                    {seeAll && (
                      <td className="whitespace-nowrap">
                        {ownerName(row.owner_id)}
                      </td>
                    )}
                    <td className="whitespace-nowrap text-muted-foreground">
                      {formatTime(row.created_at)}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        )}
        {canRead && total > 0 && (
          <nav
            aria-label="数据分页"
            className="flex flex-wrap items-center justify-between gap-3 border-t border-border p-4"
          >
            <p className="text-xs text-muted-foreground">
              第 {page} / {pages} 页 · 共 {total} 条
            </p>
            <div className="flex gap-2">
              <Button
                variant="outline"
                size="sm"
                disabled={page <= 1 || records.isFetching}
                onClick={() => {
                  setPage(page - 1);
                  setChecked(new Set());
                }}
              >
                上一页
              </Button>
              <Button
                variant="outline"
                size="sm"
                disabled={page >= pages || records.isFetching}
                onClick={() => {
                  setPage(page + 1);
                  setChecked(new Set());
                }}
              >
                下一页
              </Button>
            </div>
          </nav>
        )}
      </section>

      {canRead && (
        <details className="panel">
          <summary className="cursor-pointer text-sm font-medium">
            按时间段统计
          </summary>
          <div className="mt-4">
            <StatisticsPanel profile={profile} kind="records" />
          </div>
        </details>
      )}

      {adding && (
        <RecordFormDialog
          profile={profile}
          types={activeTypes}
          initialTypeId={
            selected?.status === 'active' ? selected.id : undefined
          }
          onClose={() => setAdding(false)}
          onSaved={() => void refresh()}
        />
      )}
      {importing && (
        <ImportDialog
          profile={profile}
          types={activeTypes}
          initialTypeId={
            selected?.status === 'active' ? selected.id : undefined
          }
          onClose={() => setImporting(false)}
          onSaved={() => void refresh()}
        />
      )}
      {publishing && (
        <PublishDialog
          records={rows.filter((r) => checked.has(r.id))}
          onClose={() => {
            setPublishing(false);
            setChecked(new Set());
          }}
          onDone={() =>
            void queries.invalidateQueries({
              queryKey: ['data', authority, 'publications'],
            })
          }
        />
      )}
      {opened && (
        <RecordDrawer
          profile={profile}
          record={opened}
          type={typeMap.get(opened.type_id)}
          ownerName={ownerName(opened.owner_id)}
          onClose={() => setOpened(undefined)}
        />
      )}
    </main>
  );
}
