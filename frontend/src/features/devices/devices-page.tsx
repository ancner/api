import { useState } from 'react';
import { useQuery } from '@tanstack/react-query';
import { Link, useOutletContext } from 'react-router';
import { useApplication } from '@/app/context';
import type { Profile } from '@/features/auth/profile';
import { useDataBoundary } from '@/features/data/use-data-boundary';
import { MetadataPagination } from '@/features/identity/metadata-pagination';
import { Button } from '@/components/ui/button';
import { Field } from '@/components/field';
import {
  deviceCode,
  devicePageSchema,
  deviceError,
  permitsDevice,
} from './contracts';
import { CreateDevice } from './create-device';
import { PresencePanel } from './presence-panel';

export function DevicesPage() {
  const profile = useOutletContext<Profile>();
  const authority = useDataBoundary(profile);
  const { session, busy } = useApplication();
  const [creating, setCreating] = useState(false);
  const [page, setPage] = useState(1);
  const [filters, setFilters] = useState<{ code?: string; status?: string }>(
    {},
  );
  const [message, setMessage] = useState<string>();
  const allowed = permitsDevice(profile);
  const rows = useQuery({
    queryKey: ['data', authority, 'devices', filters, page],
    enabled: allowed,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/devices',
        signal,
        params: { ...filters, page, page_size: 20 },
        schema: devicePageSchema.refine(
          (v) =>
            v.page === page &&
            v.page_size === 20 &&
            v.items.every(
              (d) =>
                (!filters.code || d.code === filters.code) &&
                (!filters.status || d.status === filters.status),
            ),
        ),
      }),
  });
  if (!allowed) return <p role="alert">当前账号没有设备查看权限。</p>;
  return (
    <main className="mt-8 space-y-5">
      <h1 className="text-3xl font-semibold">设备管理</h1>
      <p>
        每台设备使用独立主体；启用表示允许有效凭据调用，不代表物理设备在线。
      </p>
      <Link className="nav-item" to="/account">
        前往验证当前密码
      </Link>
      {creating && permitsDevice(profile, 'device.manage') ? (
        <CreateDevice
          profile={profile}
          onClose={() => {
            setCreating(false);
            void rows.refetch();
          }}
        />
      ) : (
        <>
          {permitsDevice(profile, 'device.manage') && (
            <Button disabled={busy} onClick={() => setCreating(true)}>
              创建设备
            </Button>
          )}
          <section className="panel space-y-4">
            <h2 className="text-xl font-semibold">设备目录</h2>
            <form
              className="space-y-3"
              onReset={() => {
                setFilters({});
                setPage(1);
                setMessage(undefined);
              }}
              onSubmit={(e) => {
                e.preventDefault();
                const values = new FormData(e.currentTarget);
                const code = String(values.get('code') ?? '');
                const status = String(values.get('status') ?? '');
                if (
                  (code && !deviceCode.safeParse(code).success) ||
                  !['', 'active', 'disabled'].includes(status)
                ) {
                  setMessage('请检查完整设备代码和状态。');
                  return;
                }
                setFilters({
                  ...(code ? { code } : {}),
                  ...(status ? { status } : {}),
                });
                setPage(1);
                setMessage(undefined);
              }}
            >
              <Field
                id="device-filter-code"
                name="code"
                label="精确设备代码"
                disabled={busy}
              />
              <label className="block space-y-2">
                <span>设备状态</span>
                <select
                  name="status"
                  className="h-10 rounded-md border px-3"
                  disabled={busy}
                >
                  <option value="">全部</option>
                  <option value="active">已启用</option>
                  <option value="disabled">已停用</option>
                </select>
              </label>
              <Button type="submit" disabled={busy}>
                查询设备
              </Button>
              <Button type="reset" variant="outline" disabled={busy}>
                重置设备筛选
              </Button>
            </form>
            <aside aria-label="当前设备查询条件" className="space-y-2 text-sm">
              <p>
                输入条件后点击“查询设备”才会应用；刷新和翻页沿用已应用条件，重置清空条件并回到第一页。
              </p>
              <p>已应用设备代码：{filters.code ?? '不限'}</p>
              <p>
                已应用设备状态：
                {filters.status === 'active'
                  ? '已启用'
                  : filters.status === 'disabled'
                    ? '已停用'
                    : '全部'}
              </p>
              {!rows.isFetching && rows.isSuccess && (
                <p role="status">
                  本次查询匹配{rows.data.total}
                  台设备；这是目录查询快照，启停与心跳需分别核对。
                </p>
              )}
            </aside>
            {message && <p role="alert">{message}</p>}
            <Button
              variant="outline"
              disabled={busy || rows.isFetching}
              onClick={() => void rows.refetch()}
            >
              刷新设备目录
            </Button>
            {rows.isPending || rows.isFetching ? (
              <p role="status">正在读取设备…</p>
            ) : rows.isError ? (
              <p role="alert">{deviceError(rows.error)}</p>
            ) : (
              <>
                {!rows.data.items.length && (
                  <p>
                    {rows.data.total === 0
                      ? '当前条件下没有设备。'
                      : '当前页没有设备，请翻页或刷新目录核对。'}
                  </p>
                )}
                <ul className="space-y-3">
                  {rows.data.items.map((d) => (
                    <li className="rounded-md border p-3" key={d.id}>
                      <Link className="underline" to={`/devices/${d.id}`}>
                        {d.name} · {d.code}
                      </Link>
                      <p>
                        {d.status === 'active' ? '已启用' : '已停用'} · 版本{' '}
                        {d.revision}
                      </p>
                    </li>
                  ))}
                </ul>
                <PresencePanel
                  key={rows.dataUpdatedAt}
                  profile={profile}
                  devices={rows.data.items}
                />
                <MetadataPagination
                  label="设备分页"
                  page={page}
                  pageSize={20}
                  total={rows.data.total}
                  disabled={busy || rows.isFetching}
                  onPage={setPage}
                />
              </>
            )}
          </section>
        </>
      )}
    </main>
  );
}
