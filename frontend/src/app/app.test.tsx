// @vitest-environment jsdom
import { StrictMode } from 'react';
import { MemoryRouter } from 'react-router';
import {
  AxiosHeaders,
  type AxiosAdapter,
  type InternalAxiosRequestConfig,
} from 'axios';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { ApiError, createApiClient } from '@/lib/http';
import type { Profile } from '@/features/auth/profile';
import { App } from './app';
import { createApplicationSession, type ApplicationSession } from './session';

const id = '00000000-0000-4000-8000-000000000001';
const baseProfile: Profile = {
  id,
  principal_type: 'human',
  role: 'user',
  actions: ['profile.read', 'profile.password.change', 'session.revoke'],
  ranges: {
    'profile.read': ['self'],
    'profile.password.change': ['self'],
    'session.revoke': ['self'],
  },
  must_change_password: false,
};
const tokens = {
  access_token: 'jwt-test-fixture',
  token_type: 'Bearer',
  expires_in: 600,
  must_change_password: false,
};
type Reply = { status: number; data: unknown };
const ok = (data: unknown): Reply => ({ status: 200, data });
const denied = (status: number, error_code: string): Reply => ({
  status,
  data: { error_code },
});
const applications: ApplicationSession[] = [];

function fixture({
  restored = false,
  temporary = false,
  path = '/login',
  profile = baseProfile,
} = {}) {
  const calls: InternalAxiosRequestConfig[] = [];
  const handlers = new Map<string, () => Reply | Promise<Reply>>();
  const adapter: AxiosAdapter = async (config) => {
    calls.push(config);
    const custom = handlers.get(`${config.method} ${config.url}`);
    let reply: Reply;
    if (custom) reply = await custom();
    else if (config.url === '/auth/context')
      reply = ok({ csrf_token: 'csrf-test', expires_in: 300 });
    else if (config.url === '/auth/refresh')
      reply = restored
        ? ok({ ...tokens, must_change_password: temporary })
        : denied(401, 'AUTH_INVALID');
    else if (config.url === '/auth/login')
      reply = ok({
        ...tokens,
        csrf_token: 'csrf-test',
        must_change_password: temporary,
      });
    else if (config.url === '/me')
      reply = ok({ ...profile, must_change_password: temporary });
    else reply = ok({});
    return {
      status: reply.status,
      statusText: '',
      data: { code: reply.status, message: 'fixture', data: reply.data },
      headers: new AxiosHeaders(),
      config,
    };
  };
  const application = createApplicationSession(createApiClient(adapter));
  applications.push(application);
  const user = userEvent.setup();
  render(
    <StrictMode>
      <MemoryRouter initialEntries={[path]}>
        <App application={application} />
      </MemoryRouter>
    </StrictMode>,
  );
  return { application, calls, handlers, user };
}

afterEach(() => {
  cleanup();
  for (const app of applications.splice(0)) {
    app.session.clear();
    app.queries.clear();
  }
});

async function fillLogin(user: ReturnType<typeof userEvent.setup>) {
  await user.type(await screen.findByLabelText('账号'), 'Fixture');
  await user.type(screen.getByLabelText('密码'), 'login-password-fixture');
}
async function fillPassword(
  user: ReturnType<typeof userEvent.setup>,
  temporary = false,
) {
  await user.type(
    await screen.findByLabelText(temporary ? '临时密码' : '当前密码'),
    'old-password-fixture',
  );
  await user.type(screen.getByLabelText('新密码'), 'Long-New-Password-Fixture');
  await user.type(
    screen.getByLabelText('确认新密码'),
    'Long-New-Password-Fixture',
  );
}

const memberId = '00000000-0000-4000-8000-000000000002';
const member = {
  id: memberId,
  username: 'member.fixture',
  display_name: '测试成员',
  principal_type: 'human',
  role_code: 'user',
  status: 'active',
  must_change_password: true,
  created_at: '2026-10-08T00:00:00+00:00',
  updated_at: '2026-10-08T00:00:00+00:00',
};
const adminProfile: Profile = {
  ...baseProfile,
  role: 'admin',
  actions: [...baseProfile.actions, 'user.read', 'user.create'],
  ranges: {
    ...baseProfile.ranges,
    'user.read': ['self', 'non_privileged'],
    'user.create': ['non_privileged'],
  },
};
const roleSummaries = [
  {
    code: 'admin',
    principal_type: 'human',
    assignable: false,
    requires_reauthentication: true,
  },
  {
    code: 'user',
    principal_type: 'human',
    assignable: true,
    requires_reauthentication: false,
  },
  {
    code: 'api_user',
    principal_type: 'machine',
    assignable: true,
    requires_reauthentication: false,
  },
];
function usersFixture(profile = adminProfile, path = '/users') {
  const value = fixture({ restored: true, path, profile });
  value.handlers.set('get /roles', () => ok({ items: roleSummaries }));
  value.handlers.set('get /users', () =>
    ok({ items: [member], total: 1, page: 1, page_size: 20 }),
  );
  value.handlers.set(`get /users/${memberId}`, () => ok(member));
  return value;
}
async function fillCreate(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '创建用户' }));
  await user.type(screen.getByLabelText('新账号'), ' New.Member ');
  await user.type(screen.getByLabelText('显示名称'), '新成员');
}

describe('user management interactions', () => {
  it('validates creation fields before submitting', async () => {
    const { user, calls } = usersFixture();
    await user.click(await screen.findByRole('button', { name: '创建用户' }));
    await user.click(screen.getByRole('button', { name: '确认创建' }));
    await screen.findByText('请输入有效账号（3–64位字母、数字或_.-）');
    expect(
      calls.some((call) => call.method === 'post' && call.url === '/users'),
    ).toBe(false);
  });
  it('redirects temporary sessions away from direct management routes', async () => {
    const { calls } = fixture({
      restored: true,
      temporary: true,
      path: '/users',
      profile: adminProfile,
    });
    await screen.findByRole('heading', { name: '设置你的新密码' });
    expect(
      calls.some((call) => ['/roles', '/users'].includes(call.url ?? '')),
    ).toBe(false);
  });
  it('treats missing one-time human credentials as an unknown result', async () => {
    const { handlers, user, calls } = usersFixture();
    handlers.set('post /users', () => ({ status: 201, data: member }));
    await fillCreate(user);
    await user.click(screen.getByRole('button', { name: '确认创建' }));
    await screen.findByRole('heading', { name: '开户结果尚未确认' });
    expect(screen.queryByLabelText('临时密码')).toBeNull();
    expect(
      calls.filter((call) => call.method === 'post' && call.url === '/users'),
    ).toHaveLength(1);
  });
  it('hides creation when the role contract cannot be loaded', async () => {
    const { handlers } = usersFixture();
    handlers.set('get /roles', () => denied(403, 'AUTH_FORBIDDEN'));
    await screen.findByText('当前账号没有执行此操作的权限。');
    expect(screen.queryByRole('button', { name: '创建用户' })).toBeNull();
  });
  it('denies missing action or scope before any user/role query', async () => {
    const { calls } = fixture({
      restored: true,
      path: '/users',
      profile: {
        ...baseProfile,
        actions: [...baseProfile.actions, 'user.read'],
        ranges: { ...baseProfile.ranges, 'user.read': [] },
      },
    });
    await screen.findByText('当前账号没有用户查看权限。');
    expect(
      calls.some((call) => ['/roles', '/users'].includes(call.url ?? '')),
    ).toBe(false);
    expect(screen.queryByRole('link', { name: '用户管理' })).toBeNull();
  });
  it('shows only own data and no creation control for a regular user', async () => {
    const profile: Profile = {
      ...adminProfile,
      role: 'user',
      actions: [...baseProfile.actions, 'user.read'],
      ranges: {
        ...baseProfile.ranges,
        'user.read': ['self'],
        'user.create': [],
      },
    };
    const { handlers } = usersFixture(profile);
    handlers.set('get /users', () =>
      ok({
        items: [{ ...member, id }, member],
        total: 1,
        page: 1,
        page_size: 20,
      }),
    );
    await screen.findByRole('link', { name: '测试成员' });
    expect(screen.getAllByRole('link', { name: '测试成员' })).toHaveLength(1);
    expect(screen.queryByRole('button', { name: '创建用户' })).toBeNull();
  });
  it('uses server pagination and exposes scoped metadata/detail without secrets', async () => {
    const { calls, handlers, user, application } = usersFixture();
    handlers.set('get /users', () => {
      const page = Number(calls.at(-1)?.params?.page ?? 1);
      return ok({
        items:
          page === 1
            ? [{ ...member, temporary_password: 'never-cache-this' }]
            : [],
        total: 21,
        page,
        page_size: 20,
      });
    });
    await screen.findByRole('link', { name: '测试成员' });
    expect(
      JSON.stringify(
        application.queries.getQueryData(['identity', 'users', 1]),
      ),
    ).not.toContain('never-cache-this');
    await user.click(screen.getByRole('button', { name: '下一页' }));
    await screen.findByText('第2页 · 共21位用户');
    expect(
      screen.getByRole('button', { name: '下一页' }).hasAttribute('disabled'),
    ).toBe(true);
    await user.click(screen.getByRole('button', { name: '上一页' }));
    await user.click(await screen.findByRole('link', { name: '测试成员' }));
    await screen.findByRole('heading', { name: '测试成员' });
    expect(calls.some((call) => call.url === `/users/${memberId}`)).toBe(true);
  });
  it('rejects invalid UUID locally and hides an out-of-scope detail', async () => {
    const { calls } = usersFixture(adminProfile, '/users/not-a-uuid');
    await screen.findByText('用户编号无效。');
    expect(calls.some((call) => call.url === '/users/not-a-uuid')).toBe(false);
  });
  it('does not render privileged target metadata outside admin scope', async () => {
    const { handlers } = usersFixture(adminProfile, `/users/${memberId}`);
    handlers.set(`get /users/${memberId}`, () =>
      ok({
        ...member,
        role_code: 'super_admin',
        display_name: 'must-not-render',
      }),
    );
    await screen.findByText('该用户不在可见范围内。');
    expect(screen.queryByText('must-not-render')).toBeNull();
  });
  it('limits admin role choices even if a stale response marks admin assignable', async () => {
    const { handlers, user } = usersFixture();
    handlers.set('get /roles', () =>
      ok({
        items: roleSummaries.map((role) => ({ ...role, assignable: true })),
      }),
    );
    await fillCreate(user);
    expect(
      screen.getAllByRole('option').map((option) => option.textContent),
    ).toEqual(['普通用户', 'API用户']);
  });
  it('creates once, normalizes username only, clears one-time delivery and never caches secrets', async () => {
    const { handlers, user, application, calls } = usersFixture();
    handlers.set('post /users', () => ({
      status: 201,
      data: {
        ...member,
        username: 'new.member',
        display_name: '新成员',
        temporary_password: 'temporary-password-fixture',
        password_expires_at: '2026-10-09T00:00:00+00:00',
      },
    }));
    await fillCreate(user);
    await user.click(screen.getByRole('button', { name: '确认创建' }));
    await screen.findByRole('heading', { name: '用户已创建' });
    const password = screen.getByLabelText('临时密码') as HTMLInputElement;
    expect(password.type).toBe('password');
    await user.click(screen.getByRole('button', { name: '显示密码' }));
    expect(password.type).toBe('text');
    expect(password.value).toBe('temporary-password-fixture');
    const post = calls.find(
      (call) => call.method === 'post' && call.url === '/users',
    );
    expect(JSON.parse(post?.data as string)).toEqual({
      username: 'new.member',
      display_name: '新成员',
      role_code: 'user',
    });
    expect(post?.headers.get('Authorization')).toBe('Bearer jwt-test-fixture');
    expect(
      JSON.stringify(
        application.queries
          .getQueryCache()
          .getAll()
          .map((query) => query.state.data),
      ),
    ).not.toContain('temporary-password-fixture');
    expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
    await user.click(
      screen.getByRole('button', { name: '完成并清除交付信息' }),
    );
    await screen.findByRole('heading', { name: '用户列表' });
    expect(screen.queryByLabelText('临时密码')).toBeNull();
    expect(
      calls.filter((call) => call.method === 'post' && call.url === '/users'),
    ).toHaveLength(1);
  });
  it('handles machine creation without a password delivery field', async () => {
    const { handlers, user } = usersFixture();
    handlers.set('post /users', () => ({
      status: 201,
      data: {
        ...member,
        principal_type: 'machine',
        role_code: 'api_user',
        must_change_password: false,
      },
    }));
    await fillCreate(user);
    await user.selectOptions(screen.getByLabelText('角色'), 'api_user');
    await user.click(screen.getByRole('button', { name: '确认创建' }));
    await screen.findByRole('heading', { name: '用户已创建' });
    expect(screen.queryByLabelText('临时密码')).toBeNull();
    await screen.findByText(
      'API用户没有登录密码，后续由受控Token管理流程提供访问凭据。',
    );
  });
  it('stops unknown creation results and only reloads metadata on explicit verification', async () => {
    const { handlers, user, calls } = usersFixture();
    handlers.set('post /users', () => denied(503, 'AUTH_UNAVAILABLE'));
    await fillCreate(user);
    await user.click(screen.getByRole('button', { name: '确认创建' }));
    await screen.findByRole('heading', { name: '开户结果尚未确认' });
    expect(screen.queryByRole('button', { name: '确认创建' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '核对用户列表' }));
    await screen.findByRole('heading', { name: '用户列表' });
    expect(
      calls.filter((call) => call.method === 'post' && call.url === '/users'),
    ).toHaveLength(1);
  });
  it('presents conflicts and password reauthentication without retrying writes', async () => {
    const { handlers, user, calls } = usersFixture();
    handlers.set('post /users', () => denied(409, 'IDENTITY_CONFLICT'));
    await fillCreate(user);
    await user.click(screen.getByRole('button', { name: '确认创建' }));
    await screen.findByText('账号已存在或状态发生冲突，请先刷新资料核对。');
    handlers.set('post /users', () => denied(403, 'AUTH_REAUTH_REQUIRED'));
    await user.click(screen.getByRole('button', { name: '确认创建' }));
    await screen.findByText('请先验证当前密码，再继续操作。');
    expect(
      calls.filter((call) => call.method === 'post' && call.url === '/users'),
    ).toHaveLength(2);
  });
  it('disables duplicate creation and discards a response after session termination', async () => {
    const { handlers, user, calls, application } = usersFixture();
    let resolve!: (reply: Reply) => void;
    handlers.set(
      'post /users',
      () =>
        new Promise<Reply>((done) => {
          resolve = done;
        }),
    );
    await fillCreate(user);
    await user.click(screen.getByRole('button', { name: '确认创建' }));
    await user.click(screen.getByRole('button', { name: '正在创建…' }));
    await act(async () => {
      application.session.clear();
      resolve({
        status: 201,
        data: {
          ...member,
          temporary_password: 'late-secret-fixture',
          password_expires_at: '2026-10-09T00:00:00+00:00',
        },
      });
    });
    await screen.findByRole('heading', { name: '登录工作空间' });
    expect(screen.queryByLabelText('临时密码')).toBeNull();
    expect(
      calls.filter((call) => call.method === 'post' && call.url === '/users'),
    ).toHaveLength(1);
  });
  it('recovers a failed list only through an explicit read', async () => {
    const { handlers, user, calls } = usersFixture();
    handlers.set('get /users', () => denied(503, 'AUTH_UNAVAILABLE'));
    await screen.findByText('服务暂时不可用，请稍后再试。');
    const attempts = calls.filter((call) => call.url === '/users').length;
    handlers.set('get /users', () =>
      ok({ items: [], total: 0, page: 1, page_size: 20 }),
    );
    await user.click(screen.getByRole('button', { name: '刷新列表' }));
    await screen.findByText('当前页没有可见用户。');
    expect(calls.filter((call) => call.url === '/users')).toHaveLength(
      attempts + 1,
    );
  });
});

describe('identity pages with protocol adapter', () => {
  it('initializes once under StrictMode and redirects an anonymous protected URL', async () => {
    const { calls } = fixture({ path: '/account' });
    await screen.findByRole('heading', { name: '登录工作空间' });
    expect(calls.filter((call) => call.url === '/auth/refresh')).toHaveLength(
      1,
    );
    expect(calls.filter((call) => call.url === '/me')).toHaveLength(0);
  });

  it('validates required inputs before sending a login', async () => {
    const { calls, user } = fixture();
    await user.click(await screen.findByRole('button', { name: '登录' }));
    await screen.findByText(/请输入有效账号/);
    expect(screen.getByText('请输入密码，最多128个字符')).toBeTruthy();
    expect(calls.filter((call) => call.url === '/auth/login')).toHaveLength(0);
  });

  it('logs in, normalizes only the username and never caches credentials', async () => {
    const { calls, application, user } = fixture();
    await fillLogin(user);
    await user.click(screen.getByRole('button', { name: '登录' }));
    await screen.findByRole('heading', { name: '个人资料' });
    const login = calls.find((call) => call.url === '/auth/login');
    expect(JSON.parse(login?.data as string)).toEqual({
      username: 'fixture',
      password: 'login-password-fixture',
    });
    expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
    expect(
      JSON.stringify(
        application.queries
          .getQueryCache()
          .getAll()
          .map((query) => query.state.data),
      ),
    ).not.toMatch(/jwt-test|login-password|csrf-test/);
  });

  it('shows login failure, clears the password and permits only a new explicit attempt', async () => {
    const { handlers, calls, user } = fixture();
    handlers.set('post /auth/login', () => denied(401, 'AUTH_INVALID'));
    await fillLogin(user);
    await user.click(screen.getByRole('button', { name: '登录' }));
    await screen.findByText('账号、密码或登录状态无效，请重新登录。');
    expect((screen.getByLabelText('密码') as HTMLInputElement).value).toBe('');
    expect(calls.filter((call) => call.url === '/auth/login')).toHaveLength(1);
    expect(screen.queryByRole('heading', { name: '个人资料' })).toBeNull();
  });

  it('blocks repeat login clicks while one request is pending', async () => {
    const { handlers, calls, user } = fixture();
    let finish!: (reply: Reply) => void;
    handlers.set(
      'post /auth/login',
      () =>
        new Promise<Reply>((resolve) => {
          finish = resolve;
        }),
    );
    await fillLogin(user);
    await user.click(screen.getByRole('button', { name: '登录' }));
    await waitFor(() =>
      expect(calls.filter((call) => call.url === '/auth/login')).toHaveLength(
        1,
      ),
    );
    const pending = screen.getByRole('button', {
      name: '正在登录…',
    }) as HTMLButtonElement;
    expect(pending.disabled).toBe(true);
    await user.click(pending);
    expect(calls.filter((call) => call.url === '/auth/login')).toHaveLength(1);
    await act(async () => finish(ok({ ...tokens, csrf_token: 'csrf-test' })));
    await screen.findByRole('heading', { name: '个人资料' });
  });

  it('routes temporary login to password change and hides reauthentication', async () => {
    const { user } = fixture({ temporary: true });
    await fillLogin(user);
    await user.click(screen.getByRole('button', { name: '登录' }));
    await screen.findByRole('heading', { name: '设置你的新密码' });
    await user.click(screen.getByRole('link', { name: '个人资料' }));
    await screen.findByText('临时密码，待修改');
    expect(screen.queryByRole('button', { name: '验证密码' })).toBeNull();
  });

  it('rejects mismatched confirmation without a password write', async () => {
    const { calls, user } = fixture({ restored: true, path: '/password' });
    await fillPassword(user);
    await user.clear(screen.getByLabelText('确认新密码'));
    await user.type(screen.getByLabelText('确认新密码'), 'different');
    await user.click(screen.getByRole('button', { name: '保存新密码' }));
    await screen.findByText('两次输入的新密码不一致');
    expect(calls.filter((call) => call.method === 'put')).toHaveLength(0);
  });

  it('changes password with JWT/CSRF, discards confirmation and requires new login', async () => {
    const { calls, application, user } = fixture({
      restored: true,
      temporary: true,
      path: '/password',
    });
    await fillPassword(user, true);
    await user.click(screen.getByRole('button', { name: '保存新密码' }));
    await screen.findByRole('heading', { name: '登录工作空间' });
    expect(
      screen.getByText(
        '密码已修改。所有登录会话已退出，请使用新密码重新登录。',
      ),
    ).toBeTruthy();
    const write = calls.find((call) => call.method === 'put');
    expect(write?.headers.get('Authorization')).toBe('Bearer jwt-test-fixture');
    expect(write?.headers.get('X-CSRF-Token')).toBe('csrf-test');
    expect(JSON.parse(write?.data as string)).toEqual({
      current_password: 'old-password-fixture',
      new_password: 'Long-New-Password-Fixture',
    });
    expect(application.session.store.getState().status).toBe('anonymous');
    expect(
      application.queries.getQueryData(['identity', 'me']),
    ).toBeUndefined();
  });

  it('handles uncertain password writes without an automatic repeat', async () => {
    const { handlers, calls, user } = fixture({
      restored: true,
      path: '/password',
    });
    handlers.set('put /me/password', () => {
      throw new ApiError(0, 'NETWORK_UNAVAILABLE');
    });
    await fillPassword(user);
    await user.click(screen.getByRole('button', { name: '保存新密码' }));
    await screen.findByText(
      '密码修改结果尚未确认，请重新登录核对。不要重复提交修改。',
    );
    expect(calls.filter((call) => call.method === 'put')).toHaveLength(1);
    expect(screen.queryByLabelText('新密码')).toBeNull();
  });

  it('uses server permissions for menu and direct password route access', async () => {
    const { calls } = fixture({
      restored: true,
      path: '/password',
      profile: {
        ...baseProfile,
        actions: ['profile.read'],
        ranges: { ...baseProfile.ranges, 'profile.password.change': [] },
      },
    });
    await screen.findByText('当前账号没有修改密码的权限。');
    expect(screen.queryByRole('link', { name: '修改密码' })).toBeNull();
    expect(screen.queryByLabelText('新密码')).toBeNull();
    expect(calls.filter((call) => call.method === 'put')).toHaveLength(0);
  });

  it('reauthenticates with the same session and clears the input immediately', async () => {
    const { calls, application, user } = fixture({
      restored: true,
      path: '/account',
    });
    await user.type(
      await screen.findByLabelText('当前密码'),
      'verification-password-fixture',
    );
    await user.click(screen.getByRole('button', { name: '验证密码' }));
    await screen.findByText('密码验证完成，可以继续操作。');
    const request = calls.find((call) => call.url === '/auth/reauthenticate');
    expect(request?.headers.get('Authorization')).toBe(
      'Bearer jwt-test-fixture',
    );
    expect(request?.headers.get('X-CSRF-Token')).toBe('csrf-test');
    expect((screen.getByLabelText('当前密码') as HTMLInputElement).value).toBe(
      '',
    );
    expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
  });

  it('does not expose machine profile details in the human workspace', async () => {
    fixture({
      restored: true,
      path: '/account',
      profile: { ...baseProfile, principal_type: 'machine', role: 'api_user' },
    });
    await screen.findByRole('heading', { name: '此账号不能使用团队后台' });
    expect(screen.queryByText(id)).toBeNull();
    expect(screen.queryByRole('button', { name: '验证密码' })).toBeNull();
  });

  it('shows failed logout as unconfirmed and keeps local identity cleared', async () => {
    const { handlers, application, user } = fixture({
      restored: true,
      path: '/account',
    });
    await screen.findByRole('heading', { name: '个人资料' });
    handlers.set('post /auth/logout', () => denied(503, 'AUTH_UNAVAILABLE'));
    await user.click(screen.getByRole('button', { name: '退出登录' }));
    await screen.findByText(
      '本机登录信息已清除，但服务端退出尚未确认。请重新登录核对。',
    );
    expect(application.session.store.getState().status).toBe('unavailable');
  });

  it('shows profile service failure and retries only after an explicit read', async () => {
    const { handlers, calls, user } = fixture({
      restored: true,
      path: '/account',
    });
    handlers.set('get /me', () => denied(503, 'AUTH_UNAVAILABLE'));
    await screen.findByRole('heading', { name: '暂时无法读取资料' });
    const attempts = calls.filter((call) => call.url === '/me').length;
    expect(attempts).toBeGreaterThanOrEqual(1);
    handlers.delete('get /me');
    await user.click(screen.getByRole('button', { name: '重新读取' }));
    await screen.findByRole('heading', { name: '个人资料' });
    expect(calls.filter((call) => call.url === '/me')).toHaveLength(
      attempts + 1,
    );
  });
});
