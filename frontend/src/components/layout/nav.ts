import type { Profile } from '@/features/auth/profile';
import { hasScope, permits } from '@/features/auth/profile';
import { allows } from '@/features/data/permissions';
import { permitsClaim } from '@/features/claims/permissions';
import { permitsDevice } from '@/features/devices/contracts';
import type { IconName } from './icons';

export type NavEntry = { to: string; label: string; icon: IconName };
export type NavGroup = { title: string; items: NavEntry[] };

/** Sidebar structure. Visibility mirrors the existing per-page permission checks. */
export function buildNavigation(
  authority: Profile | undefined,
  passwordRequired: boolean,
): NavGroup[] {
  const groups: NavGroup[] = [];
  const personal: NavEntry[] = [
    { to: '/account', label: '个人资料', icon: 'profile' },
  ];
  if (
    authority?.principal_type === 'human' &&
    permits(authority, 'profile.password.change')
  )
    personal.push({ to: '/password', label: '修改密码', icon: 'password' });

  if (passwordRequired || !authority) {
    groups.push({ title: '账号', items: personal });
    return groups;
  }

  groups.push({
    title: '工作台',
    items: [{ to: '/dashboard', label: '概览', icon: 'dashboard' }],
  });

  const data: NavEntry[] = [];
  if (allows(authority, 'data.type.read'))
    data.push({ to: '/data-types', label: '数据模型', icon: 'model' });
  if (allows(authority, 'data.read') || allows(authority, 'data.submit'))
    data.push({ to: '/data', label: '数据列表', icon: 'data' });
  if (permitsClaim(authority, 'data.publish.manage'))
    data.push({ to: '/publications', label: '发布管理', icon: 'publish' });
  if (
    permitsClaim(authority, 'data.claim') ||
    permitsClaim(authority, 'data.claim.read') ||
    permitsClaim(authority, 'data.claim.payload.read')
  )
    data.push({ to: '/claims', label: '领取中心', icon: 'claim' });
  if (data.length) groups.push({ title: '数据中心', items: data });

  if (permitsDevice(authority))
    groups.push({
      title: '设备',
      items: [{ to: '/devices', label: '设备管理', icon: 'device' }],
    });

  const system: NavEntry[] = [];
  if (authority.principal_type === 'human' && hasScope(authority, 'user.read'))
    system.push({ to: '/users', label: '用户管理', icon: 'users' });
  if (authority.principal_type === 'human' && permits(authority, 'token.read'))
    system.push({ to: '/tokens', label: 'API Token', icon: 'token' });
  if (
    authority.principal_type === 'human' &&
    hasScope(authority, 'session.read') &&
    authority.ranges['session.read']?.some((scope) =>
      ['self', 'all'].includes(scope),
    )
  )
    system.push({ to: '/sessions', label: '登录会话', icon: 'session' });
  if (
    authority.role === 'super_admin' &&
    hasScope(authority, 'audit.read') &&
    authority.ranges['audit.read']?.includes('all')
  )
    system.push({ to: '/audit', label: '安全审计', icon: 'audit' });
  if (system.length) groups.push({ title: '系统管理', items: system });

  groups.push({ title: '个人', items: personal });
  return groups;
}
