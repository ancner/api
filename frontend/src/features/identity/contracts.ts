import { z } from 'zod';
import { hasScope, type Profile } from '@/features/auth/profile';
export { hasScope } from '@/features/auth/profile';
import { loginForm } from '@/features/auth/forms';

export const roleCode = z.enum(['super_admin', 'admin', 'user', 'api_user']);
const instant = z.iso.datetime({ offset: true });
export const userSchema = z.object({
  id: z.string().uuid(),
  username: z.string().min(3).max(64),
  display_name: z.string().min(1).max(100),
  principal_type: z.enum(['human', 'machine']),
  role_code: roleCode,
  status: z.enum(['active', 'disabled']),
  must_change_password: z.boolean(),
  device_managed: z.boolean(),
  created_at: instant,
  updated_at: instant,
});
export type UserMetadata = z.infer<typeof userSchema>;
export const userPageSchema = z.object({
  items: z.array(userSchema).max(100),
  total: z.number().int().nonnegative(),
  page: z.number().int().positive(),
  page_size: z.number().int().min(1).max(100),
});
export const rolesSchema = z.object({
  items: z
    .array(
      z.object({
        code: roleCode,
        principal_type: z.enum(['human', 'machine']),
        assignable: z.boolean(),
        requires_reauthentication: z.boolean(),
      }),
    )
    .max(4),
});
export type RoleSummary = z.infer<typeof rolesSchema>['items'][number];
export const createdUserSchema = userSchema
  .extend({
    temporary_password: z.string().min(15).max(128).optional(),
    password_expires_at: instant.optional(),
  })
  .refine((value) =>
    value.principal_type === 'human'
      ? Boolean(value.temporary_password && value.password_expires_at)
      : value.temporary_password === undefined &&
        value.password_expires_at === undefined,
  );
export const createUserForm = z.object({
  username: loginForm.shape.username,
  display_name: z
    .string()
    .refine(
      (value) => value.trim().length > 0 && Array.from(value).length <= 100,
      '请输入显示名称，最多100个字符',
    ),
  role_code: roleCode,
});
export function visibleTarget(
  profile: Profile,
  target: Pick<UserMetadata, 'id' | 'principal_type' | 'role_code'> & {
    device_managed?: boolean;
  },
  action = 'user.read',
) {
  if (!hasScope(profile, action)) return false;
  if (target.device_managed) {
    if (
      [
        'user.status.update',
        'user.role.update',
        'user.password.reset',
      ].includes(action)
    )
      return false;
    if (
      ['token.issue', 'token.revoke'].includes(action) &&
      (profile.role !== 'super_admin' ||
        !hasScope(profile, 'device.manage') ||
        !profile.ranges['device.manage']?.includes('all'))
    )
      return false;
  }
  const scopes = profile.ranges[action] ?? [];
  return (
    scopes.includes('all') ||
    (scopes.includes('self') && profile.id === target.id) ||
    (scopes.includes('non_privileged') &&
      ['user', 'api_user'].includes(target.role_code)) ||
    (scopes.includes('machine') && target.principal_type === 'machine')
  );
}
export function assignableRoles(
  profile: Profile,
  roles: RoleSummary[],
  action = 'user.create',
) {
  if (!hasScope(profile, action)) return [];
  const scopes = profile.ranges[action] ?? [];
  return roles.filter(
    (role) =>
      role.assignable &&
      (profile.role === 'super_admin' ||
        (profile.role === 'admin' &&
          ['user', 'api_user'].includes(role.code))) &&
      (scopes.includes('all') ||
        (scopes.includes('non_privileged') &&
          ['user', 'api_user'].includes(role.code))),
  );
}

export const changedUserSchema = userSchema
  .extend({
    temporary_password: z.string().min(15).max(128).optional(),
    password_expires_at: instant.optional(),
  })
  .refine(
    (value) =>
      Boolean(value.temporary_password) === Boolean(value.password_expires_at),
  );
export const sessionPageSchema = z.object({
  items: z
    .array(
      z.object({
        id: z.string().uuid(),
        created_at: instant,
        last_refreshed_at: instant,
        idle_expires_at: instant,
        absolute_expires_at: instant,
        revoked_at: instant.nullable(),
        is_current: z.boolean(),
      }),
    )
    .max(100),
  total: z.number().int().nonnegative(),
  page: z.number().int().positive(),
  page_size: z.number().int().min(1).max(100),
});
