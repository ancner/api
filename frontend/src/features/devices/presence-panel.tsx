import { useQuery } from '@tanstack/react-query';
import { useApplication } from '@/app/context';
import { profileBoundary, type Profile } from '@/features/auth/profile';
import { Button } from '@/components/ui/button';
import type { Device } from './contracts';
import { permitsPresence, presenceSchemaFor } from './presence-contracts';

const labels = {
  unreported: '本次启用后尚未上报',
  online: '在线（最近收到心跳）',
  offline: '离线（超过上报阈值）',
  unknown: '状态未知',
};
export function PresencePanel({
  profile,
  devices,
}: {
  profile: Profile;
  devices: Device[];
}) {
  const { session, busy } = useApplication();
  const ids = devices.map((device) => device.id);
  const allowed =
    permitsPresence(profile) && ids.length > 0 && ids.length <= 20;
  const observation = useQuery({
    queryKey: ['data', profileBoundary(profile), 'device-presence', ids],
    enabled: allowed,
    gcTime: 0,
    refetchOnMount: 'always',
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/device-presence',
        signal,
        params: { device_id: ids },
        schema: presenceSchemaFor(ids),
      }),
  });
  if (!allowed) return null;
  return (
    <section className="panel space-y-3" aria-label="设备心跳快照">
      <h2 className="text-xl font-semibold">心跳观测</h2>
      <p>
        这是服务器观测快照，手动刷新后更新；不代表物理连接、凭据始终有效或可领取库存。启停状态独立保留。
      </p>
      <Button
        type="button"
        variant="outline"
        disabled={busy || observation.isFetching}
        onClick={() => void observation.refetch()}
      >
        刷新心跳状态
      </Button>
      {observation.isPending || observation.isFetching ? (
        <p role="status">正在读取心跳状态…</p>
      ) : observation.isError ? (
        <p role="alert">心跳状态暂不可用，请显式刷新重试。</p>
      ) : (
        <>
          <p>截至服务器 UTC：{observation.data.checked_at}</p>
          <p>
            建议每 {observation.data.heartbeat_interval_seconds} 秒上报，达到{' '}
            {observation.data.offline_after_seconds} 秒未上报即超时。
          </p>
          <ul className="space-y-2">
            {observation.data.items.map((row, index) => (
              <li
                key={row.device_id}
                aria-label={`心跳观测 ${devices[index]!.code}`}
                className="rounded-md border p-3"
              >
                <p>
                  {devices[index]!.name} · {devices[index]!.code}
                </p>
                <p
                  className={
                    row.state === 'online'
                      ? 'font-medium text-emerald-700'
                      : row.state === 'offline'
                        ? 'font-medium text-amber-800'
                        : 'font-medium'
                  }
                >
                  {labels[row.state]}
                </p>
                {row.reason === 'device_disabled' && (
                  <p>设备已停用，暂不作在线判断。</p>
                )}
                {row.reason === 'clock_anomaly' && (
                  <p>服务器时间异常，暂不作在线判断。</p>
                )}
                <p>
                  最近心跳 UTC：
                  {row.last_heartbeat_at ?? '无当前启用周期的上报'}
                </p>
              </li>
            ))}
          </ul>
        </>
      )}
    </section>
  );
}
