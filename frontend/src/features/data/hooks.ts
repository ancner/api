import { useQuery } from '@tanstack/react-query';
import { useApplication } from '@/app/context';
import { hasScope, type Profile } from '@/features/auth/profile';
import { userPageSchema } from '@/features/identity/contracts';
import { allows, typePageSchema, type DataType } from './contracts';
import { useDataBoundary } from './use-data-boundary';

/** The whole type catalogue (first 100) so pages can show names instead of UUIDs. */
export function useAllTypes(profile: Profile) {
  const { session } = useApplication();
  const authority = useDataBoundary(profile);
  return useQuery({
    queryKey: ['data', authority, 'types', 'all'],
    enabled: allows(profile, 'data.type.read'),
    staleTime: 10_000,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/data-types',
        params: { page: 1, page_size: 100 },
        signal,
        schema: typePageSchema,
      }),
    select: (page) => page.items,
  });
}

export function typeIndex(types: DataType[] | undefined) {
  return new Map((types ?? []).map((type) => [type.id, type]));
}

/** id -> display name for submitters, when the viewer may list users. */
export function useUserNames(profile: Profile) {
  const { session } = useApplication();
  const authority = useDataBoundary(profile);
  const query = useQuery({
    queryKey: ['data', authority, 'user-names'],
    enabled: hasScope(profile, 'user.read'),
    staleTime: 60_000,
    queryFn: ({ signal }) =>
      session.request({
        method: 'GET',
        path: '/users',
        params: { page: 1, page_size: 100 },
        signal,
        schema: userPageSchema,
      }),
  });
  const names = new Map<string, string>();
  for (const user of query.data?.items ?? [])
    names.set(user.id, `${user.display_name}（${user.username}）`);
  return (id: string) =>
    names.get(id) ?? (id === profile.id ? '我' : `${id.slice(0, 8)}…`);
}

export const statusLabels = {
  draft: '草稿',
  active: '已启用',
  paused: '已暂停',
} as const;
export const statusClass = {
  draft: 'badge',
  active: 'badge badge-success',
  paused: 'badge badge-warning',
} as const;

export function formatTime(iso: string) {
  const date = new Date(iso);
  const pad = (n: number) => String(n).padStart(2, '0');
  return `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())} ${pad(date.getHours())}:${pad(date.getMinutes())}:${pad(date.getSeconds())}`;
}

export const recordStatusLabels = {
  unused: '未使用',
  used: '已使用',
  disabled: '已禁用',
  succeeded: '已成功',
} as const;
export const recordStatusClass = {
  unused: 'badge badge-primary',
  used: 'badge badge-warning',
  disabled: 'badge',
  succeeded: 'badge badge-success',
} as const;
export const orderLabels = {
  fifo: '先进先出（最早提交的先取）',
  lifo: '后进先出（最新提交的先取）',
  random: '随机',
} as const;
export const accessLabels = {
  members: '仅成员',
  key: '访问密钥',
  public: '公开',
  closed: '关闭',
} as const;
