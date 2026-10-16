import type { Profile } from '@/features/auth/profile';

export type ClaimAction =
  | 'data.publish.manage'
  | 'data.claim'
  | 'data.claim.read'
  | 'data.claim.payload.read';

export function permitsClaim(profile: Profile, action: ClaimAction) {
  if (
    profile.principal_type !== 'human' ||
    profile.must_change_password ||
    !profile.actions.includes(action)
  )
    return false;
  const ranges = profile.ranges[action] ?? [];
  return action === 'data.publish.manage'
    ? profile.role === 'super_admin' && ranges.includes('all')
    : ranges.includes('self');
}
