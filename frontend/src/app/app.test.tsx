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
import { App } from './app';
import { createApplicationSession, type ApplicationSession } from './session';

const id = '00000000-0000-4000-8000-000000000001';
const baseProfile = {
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
