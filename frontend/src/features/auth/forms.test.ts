import { describe, expect, it } from 'vitest';
import { loginForm, passwordForm } from './forms';
import { permits, profileSchema } from './profile';

describe('identity input and permission boundary', () => {
  it('counts password Unicode code points, without trimming or normalizing it', () => {
    const password = '😀'.repeat(128);
    expect(
      loginForm.parse({ username: ' TEAM.User ', password }).password,
    ).toBe(password);
    expect(
      passwordForm.safeParse({
        current_password: ' old password ',
        new_password: password,
        confirm_password: password,
      }).success,
    ).toBe(true);
    expect(
      passwordForm.safeParse({
        current_password: 'old',
        new_password: '😀'.repeat(129),
        confirm_password: '😀'.repeat(129),
      }).success,
    ).toBe(false);
  });
  it('requires both an action and its self range', () => {
    const profile = profileSchema.parse({
      id: '00000000-0000-4000-8000-000000000001',
      principal_type: 'human',
      role: 'super_admin',
      actions: ['profile.read'],
      ranges: { 'profile.read': ['all'], 'profile.password.change': ['self'] },
      must_change_password: false,
    });
    expect(permits(profile, 'profile.read')).toBe(false);
    expect(permits(profile, 'profile.password.change')).toBe(false);
  });
});
