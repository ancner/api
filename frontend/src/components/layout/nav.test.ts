import { describe, expect, it } from 'vitest';
import type { Profile } from '@/features/auth/profile';
import { buildNavigation } from './nav';

const base: Profile = {
  id: '3f2b8c1e-5d44-4b6a-9d0e-1a2b3c4d5e6f',
  principal_type: 'human',
  role: 'user',
  must_change_password: false,
  actions: ['profile.read', 'profile.password.change'],
  ranges: { 'profile.read': ['self'], 'profile.password.change': ['self'] },
};
const links = (profile: Profile | undefined, required = false) =>
  buildNavigation(profile, required).flatMap((g) => g.items.map((i) => i.to));

describe('sidebar navigation', () => {
  it('shows only account pages while a password change is required', () => {
    expect(links(base, true)).toEqual(['/account', '/password']);
    expect(links(undefined)).toEqual(['/account']);
  });

  it('adds data pages by permission, not by role name', () => {
    const user: Profile = {
      ...base,
      actions: [...base.actions, 'data.submit', 'data.read'],
      ranges: {
        ...base.ranges,
        'data.submit': ['self'],
        'data.read': ['self'],
      },
    };
    expect(links(user)).toContain('/data');
    expect(links(user)).not.toContain('/data-types');
    expect(links(user)).not.toContain('/users');
  });

  it('gives a super admin the management pages', () => {
    const admin: Profile = {
      ...base,
      role: 'super_admin',
      actions: [
        ...base.actions,
        'data.type.read',
        'data.type.manage',
        'data.read',
        'data.publish.manage',
        'user.read',
        'audit.read',
      ],
      ranges: {
        ...base.ranges,
        'data.type.read': ['all'],
        'data.type.manage': ['all'],
        'data.read': ['all'],
        'data.publish.manage': ['all'],
        'user.read': ['all'],
        'audit.read': ['all'],
      },
    };
    expect(links(admin)).toEqual(
      expect.arrayContaining([
        '/dashboard',
        '/data-types',
        '/data',
        '/publications',
        '/users',
        '/audit',
        '/account',
      ]),
    );
  });
});
