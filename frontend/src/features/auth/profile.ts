import { z } from 'zod';

export const profileSchema = z.object({
  id: z.string().uuid(),
  principal_type: z.enum(['human', 'machine']),
  role: z.enum(['super_admin', 'admin', 'user', 'api_user']),
  actions: z.array(z.string().min(1).max(100)).max(100),
  ranges: z.record(
    z.string(),
    z.array(z.enum(['self', 'all', 'machine', 'non_privileged'])).max(4),
  ),
  must_change_password: z.boolean(),
});
export type Profile = z.infer<typeof profileSchema>;
// A changed authority discards local confirmations and one-time delivery views.
// Canonical ordering keeps a read of unchanged permissions from discarding them.
export function profileBoundary(profile: Profile) {
  return JSON.stringify([
    profile.id,
    profile.principal_type,
    profile.role,
    profile.must_change_password,
    [...profile.actions].sort(),
    Object.entries(profile.ranges)
      .sort(([left], [right]) => left.localeCompare(right))
      .map(([action, ranges]) => [action, [...ranges].sort()]),
  ]);
}
export function hasScope(profile: Profile, action: string) {
  return (
    profile.actions.includes(action) && Boolean(profile.ranges[action]?.length)
  );
}
export function permits(profile: Profile, action: string) {
  return (
    profile.actions.includes(action) &&
    profile.ranges[action]?.includes('self') === true
  );
}
export const roleLabels: Record<Profile['role'], string> = {
  super_admin: '超级管理员',
  admin: '管理员',
  user: '普通用户',
  api_user: 'API用户',
};
