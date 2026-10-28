import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { publicError } from '@/features/auth/feedback';
import { useReauth } from '@/features/auth/reauth';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { formatTime, typeIndex, useAllTypes } from '@/features/data/hooks';
import { PayloadView } from '@/features/data/payload-view';
import { payloadSchema } from '@/features/data/contracts';
import { csvEscape } from '@/features/data/model';
import { Button } from '@/components/ui/button';
import { Icon } from '@/components/layout/icons';
import { Modal } from '@/components/ui/dialog';
import { ApiError } from '@/lib/http';
import { claimOnce } from './api';
import { ResultButtons } from './result-buttons';
import {
  claimError,
  claimPageSchema,
  permitsClaim,
  type Claim,
} from './contracts';

const PAGE_SIZE = 20;
type Taken = { claim: Claim; payload?: Record<string, unknown>; note?: string };

export function ClaimsPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { session, queries } = useApplication();
  const { withReauth, dialog } = useReauth();
  const types = useAllTypes(profile);
  const typeMap = typeIndex(types.data);
  const [typeId, setTypeId] = useState('');
  const [quantity, setQuantity] = useState(1);
  const [order, setOrder] = useState<'' | 'fifo' | 'lifo' | 'random'>('');
  const [working, setWorking] = useState(false);
  const [taken, setTaken] = useState<Taken[]>([]);
  const [summary, setSummary] = useState<string>();
  const [page, setPage] = useState(1);
  const [filterType, setFilterType] = useState('');
  const [opened, setOpened] = useState<Claim>();

  const canClaim = permitsClaim(profile, 'data.claim');
  const canList = permitsClaim(profile, 'data.claim.read');
  const canPayload = permitsClaim(profile, 'data.claim.payload.read');
  const claimable = (types.data ?? []).filter((t) => t.status === 'active');
  const selected = typeId || claimable[0]?.id || '';

  const rows = useQuery({
    queryKey: ['data', authority, 'claims', filterType, page],
    enabled: canList,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-claims',
        params: {
          ...(filterType ? { type_id: filterType } : {}),
          page,
          page_size: PAGE_SIZE,
        },
        signal,
        schema: claimPageSchema.refine(
          (v) => v.page === page && v.page_size === PAGE_SIZE,
        ),
      }),
  });
  const refresh = () =>
    queries.invalidateQueries({ queryKey: ['data', authority, 'claims'] });

  async function loadPayload(claimId: string) {
    return withReauth(() =>
      session.request({
        method: 'GET',
        path: `/data-claims/${claimId}/payload`,
        schema: payloadSchema,
      }),
    ) as Promise<Record<string, unknown>>;
  }

  async function claim() {
    if (!selected) return;
    setWorking(true);
    setSummary(undefined);
    setTaken([]);
    let got = 0;
    let note: string | undefined;
    const results: Taken[] = [];
    for (let i = 0; i < quantity; i++) {
      const result = await claimOnce(
        session,
        selected,
        canList,
        order || undefined,
      );
      if (result.status === 'error') {
        note = result.message;
        break;
      }
      if (result.status === 'empty') {
        note = '当前没有更多可领取的数据（可能尚未发布，或已被领完）。';
        break;
      }
      got += 1;
      results.push({ claim: result.claim });
      setTaken([...results]);
    }
    if (canPayload) {
      for (const item of results) {
        try {
          item.payload = await loadPayload(item.claim.id);
        } catch (error) {
          item.note =
            error instanceof ApiError && error.code === 'REAUTH_CANCELLED'
              ? '未验证密码，内容未显示，可在下方“领取记录”中查看。'
              : claimError(error);
          if (error instanceof ApiError && error.code === 'REAUTH_CANCELLED')
            break;
        }
        setTaken([...results]);
      }
    }
    setWorking(false);
    setSummary(
      got > 0
        ? `已领取 ${got} 条${note ? `；${note}` : '。'}用完请标记“已成功”，或放回“未使用”。`
        : (note ?? '没有领取到数据。'),
    );
    void refresh();
  }

  function exportTaken() {
    const keys = [
      ...new Set(taken.flatMap((t) => Object.keys(t.payload ?? {}))),
    ];
    const lines = [
      keys.map(csvEscape).join(','),
      ...taken.map((t) => keys.map((k) => csvEscape(t.payload?.[k])).join(',')),
    ];
    const url = URL.createObjectURL(
      new Blob(['﻿' + lines.join('\n')], { type: 'text/csv;charset=utf-8' }),
    );
    const link = document.createElement('a');
    link.href = url;
    link.download = '领取的数据.csv';
    link.click();
    URL.revokeObjectURL(url);
  }

  if (!canClaim && !canList && !canPayload)
    return <p role="alert">当前账号没有领取相关权限。</p>;
  const total = rows.data?.total ?? 0;
  const pages = Math.max(1, Math.ceil(total / PAGE_SIZE));
  return (
    <main className="space-y-5">
      <div>
        <h1 className="page-title">领取中心</h1>
        <p className="page-desc">
          只会从“未使用”的数据里领取。领到后可以标记“已成功”，或放回“未使用”重新分配；若该模型开启了重复领取，数据会轮流发放。
        </p>
      </div>

      {canClaim && (
        <section className="panel space-y-4">
          <h2 className="text-base font-semibold">领取数据</h2>
          {claimable.length === 0 ? (
            <p className="text-sm text-muted-foreground">
              暂时没有启用中的数据模型可领取。
            </p>
          ) : (
            <div className="flex flex-wrap items-end gap-3">
              <label className="space-y-1.5 text-sm font-medium">
                数据模型
                <select
                  className="select mt-1.5 block min-w-56"
                  value={selected}
                  disabled={working}
                  onChange={(e) => setTypeId(e.target.value)}
                >
                  {claimable.map((t) => (
                    <option key={t.id} value={t.id}>
                      {t.name}（{t.code}）
                    </option>
                  ))}
                </select>
              </label>
              <label className="space-y-1.5 text-sm font-medium">
                领取数量
                <input
                  type="number"
                  min={1}
                  max={50}
                  className="select mt-1.5 block w-28"
                  value={quantity}
                  disabled={working}
                  onChange={(e) =>
                    setQuantity(
                      Math.min(50, Math.max(1, Number(e.target.value) || 1)),
                    )
                  }
                />
              </label>
              <label className="space-y-1.5 text-sm font-medium">
                领取顺序
                <select
                  className="select mt-1.5 block min-w-48"
                  aria-label="领取顺序"
                  value={order}
                  disabled={working}
                  onChange={(e) => setOrder(e.target.value as typeof order)}
                >
                  <option value="">使用模型默认顺序</option>
                  <option value="fifo">先进先出</option>
                  <option value="lifo">后进先出</option>
                  <option value="random">随机</option>
                </select>
              </label>
              <Button disabled={working} onClick={() => void claim()}>
                <Icon name="claim" />
                {working ? '正在领取…' : `领取 ${quantity} 条`}
              </Button>
            </div>
          )}
          {summary && (
            <p role="status" className="notice">
              {summary}
            </p>
          )}
          {taken.length > 0 && (
            <div className="space-y-3">
              {taken.some((t) => t.payload) && (
                <Button variant="outline" size="sm" onClick={exportTaken}>
                  <Icon name="download" />
                  导出为 CSV
                </Button>
              )}
              {taken.map((t, i) => (
                <div key={t.claim.id} className="space-y-1">
                  <p className="text-xs text-muted-foreground">第 {i + 1} 条</p>
                  <ResultButtons claimId={t.claim.id} />
                  {t.payload ? (
                    <PayloadView value={t.payload} label={`领取数据${i + 1}`} />
                  ) : (
                    <p className="text-sm text-muted-foreground">
                      {t.note ??
                        (canPayload
                          ? '正在读取内容…'
                          : '已领取（当前账号无权查看原文）。')}
                    </p>
                  )}
                </div>
              ))}
            </div>
          )}
        </section>
      )}

      {canList && (
        <section className="panel !p-0 overflow-hidden">
          <div className="flex flex-wrap items-center justify-between gap-3 border-b border-border p-4">
            <h2 className="text-base font-semibold">我的领取记录</h2>
            <select
              aria-label="按数据模型筛选"
              className="select"
              value={filterType}
              onChange={(e) => {
                setFilterType(e.target.value);
                setPage(1);
              }}
            >
              <option value="">全部模型</option>
              {(types.data ?? []).map((t) => (
                <option key={t.id} value={t.id}>
                  {t.name}
                </option>
              ))}
            </select>
          </div>
          {rows.isPending ? (
            <p role="status" className="p-6 text-sm text-muted-foreground">
              正在读取…
            </p>
          ) : rows.isError ? (
            <p role="alert" className="p-6">
              {claimError(rows.error) || publicError(rows.error)}
            </p>
          ) : rows.data.items.length === 0 ? (
            <p className="p-10 text-center text-sm text-muted-foreground">
              还没有领取记录。
            </p>
          ) : (
            <div className="table-wrap !rounded-none !border-0">
              <table className="data-table">
                <thead>
                  <tr>
                    <th>数据模型</th>
                    <th>结果</th>
                    <th>领取时间</th>
                  </tr>
                </thead>
                <tbody>
                  {rows.data.items.map((row) => (
                    <tr
                      key={row.id}
                      data-clickable={row.outcome === 'allocated'}
                      onClick={() =>
                        row.outcome === 'allocated' && setOpened(row)
                      }
                    >
                      <td>
                        <span className="badge badge-primary">
                          {typeMap.get(row.type_id)?.name ??
                            row.type_id.slice(0, 8)}
                        </span>
                      </td>
                      <td>
                        {row.outcome === 'allocated' ? (
                          <span className="badge badge-success">已领取</span>
                        ) : (
                          <span className="badge">当时无可领取</span>
                        )}
                      </td>
                      <td className="text-muted-foreground">
                        {formatTime(row.created_at)}
                      </td>
                    </tr>
                  ))}
                </tbody>
              </table>
            </div>
          )}
          {total > 0 && (
            <nav
              aria-label="领取分页"
              className="flex items-center justify-between gap-3 border-t border-border p-4"
            >
              <p className="text-xs text-muted-foreground">
                第 {page} / {pages} 页 · 共 {total} 条
              </p>
              <div className="flex gap-2">
                <Button
                  variant="outline"
                  size="sm"
                  disabled={page <= 1}
                  onClick={() => setPage(page - 1)}
                >
                  上一页
                </Button>
                <Button
                  variant="outline"
                  size="sm"
                  disabled={page >= pages}
                  onClick={() => setPage(page + 1)}
                >
                  下一页
                </Button>
              </div>
            </nav>
          )}
        </section>
      )}
      {opened && (
        <ClaimDrawer
          claim={opened}
          typeName={typeMap.get(opened.type_id)?.name}
          canPayload={canPayload}
          load={loadPayload}
          onClose={() => setOpened(undefined)}
        />
      )}
      {dialog}
    </main>
  );
}

function ClaimDrawer({
  claim,
  typeName,
  canPayload,
  load,
  onClose,
}: {
  claim: Claim;
  typeName: string | undefined;
  canPayload: boolean;
  load: (id: string) => Promise<Record<string, unknown>>;
  onClose: () => void;
}) {
  const [payload, setPayload] = useState<Record<string, unknown>>();
  const [pending, setPending] = useState(false);
  const [message, setMessage] = useState<string>();
  async function reveal() {
    setPending(true);
    setMessage(undefined);
    try {
      setPayload(await load(claim.id));
    } catch (error) {
      setMessage(
        error instanceof ApiError && error.code === 'REAUTH_CANCELLED'
          ? '已取消验证，未读取内容。'
          : claimError(error),
      );
    } finally {
      setPending(false);
    }
  }
  return (
    <Modal
      variant="drawer"
      title="领取详情"
      description={typeName}
      onClose={onClose}
    >
      <div className="space-y-5">
        <dl className="grid grid-cols-[6rem_1fr] gap-x-4 gap-y-3 text-sm">
          <dt className="text-muted-foreground">领取时间</dt>
          <dd>{formatTime(claim.created_at)}</dd>
          <dt className="text-muted-foreground">领取编号</dt>
          <dd className="break-all font-mono text-xs">{claim.request_id}</dd>
        </dl>
        {claim.outcome === 'allocated' && <ResultButtons claimId={claim.id} />}
        {canPayload && claim.outcome === 'allocated' && (
          <section>
            <h3 className="mb-2 text-sm font-semibold">数据内容</h3>
            {message && (
              <p role="alert" className="notice mb-3 text-destructive">
                {message}
              </p>
            )}
            {payload ? (
              <>
                <PayloadView value={payload} label="领取原文" />
                <Button
                  className="mt-3"
                  variant="outline"
                  size="sm"
                  onClick={() => setPayload(undefined)}
                >
                  隐藏内容
                </Button>
              </>
            ) : (
              <Button
                variant="outline"
                disabled={pending}
                onClick={() => void reveal()}
              >
                <Icon name="eye" />
                {pending ? '正在读取…' : '查看内容'}
              </Button>
            )}
          </section>
        )}
      </div>
    </Modal>
  );
}
