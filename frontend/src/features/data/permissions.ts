import type { Profile } from '@/features/auth/profile';

export type DataAction =
  | 'data.type.read'
  | 'data.type.manage'
  | 'data.submit'
  | 'data.read'
  | 'data.payload.read';
export function allows(
  profile: Profile,
  action: DataAction,
  owner = profile.id,
) {
  if (
    profile.principal_type !== 'human' ||
    profile.must_change_password ||
    !profile.actions.includes(action)
  )
    return false;
  const ranges = profile.ranges[action] ?? [];
  if (action === 'data.type.manage')
    return profile.role === 'super_admin' && ranges.includes('all');
  if (action === 'data.type.read') return ranges.includes('all');
  if (action === 'data.submit')
    return owner === profile.id && ranges.includes('self');
  const all =
    action === 'data.read'
      ? ['super_admin', 'admin'].includes(profile.role)
      : profile.role === 'super_admin';
  return (
    (all && ranges.includes('all')) ||
    (owner === profile.id && ranges.includes('self'))
  );
}
