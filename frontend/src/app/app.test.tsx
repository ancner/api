// @vitest-environment jsdom
import { StrictMode } from 'react';
import { MemoryRouter } from 'react-router';
import {
  AxiosHeaders,
  CanceledError,
  type AxiosAdapter,
  type InternalAxiosRequestConfig,
} from 'axios';
import {
  act,
  cleanup,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, describe, expect, it } from 'vitest';
import { ApiError, createApiClient } from '@/lib/http';
import type { Profile } from '@/features/auth/profile';
import { App } from './app';
import { userSchema, visibleTarget } from '@/features/identity/contracts';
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

const tokenId = '00000000-0000-4000-8000-000000000004';
const apiToken = `apt1.${tokenId}.${'A'.repeat(43)}`;
const tokenMetadata = {
  id: tokenId,
  user_id: id,
  name: 'client.fixture',
  created_at: '2026-10-08T00:00:00+00:00',
  expires_at: '2026-11-07T00:00:00+00:00',
  created_by: id,
  revoked_at: null,
  scopes: ['profile.read'],
};
const tokenProfile: Profile = {
  ...baseProfile,
  actions: [
    ...baseProfile.actions,
    'token.read',
    'token.issue',
    'token.revoke',
  ],
  ranges: {
    ...baseProfile.ranges,
    'token.read': ['self'],
    'token.issue': ['self'],
    'token.revoke': ['self'],
  },
};
const tokenBase = `/users/${id}/tokens`;
function tokenFixture(profile = tokenProfile, path = '/tokens', owner = id) {
  const result = fixture({ restored: true, path, profile });
  const base = `/users/${owner}/tokens`;
  result.handlers.set(`get ${base}`, () =>
    ok({
      items: [{ ...tokenMetadata, user_id: owner }],
      total: 1,
      page: 1,
      page_size: 20,
    }),
  );
  result.handlers.set(`post ${base}`, () => ({
    status: 201,
    data: { ...tokenMetadata, user_id: owner, token: apiToken },
  }));
  return { ...result, base };
}
async function fillToken(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '签发 Token' }));
  await user.type(screen.getByLabelText('Token 名称'), 'client.fixture');
  await user.click(screen.getByLabelText('读取自身资料'));
}
const auditProfile: Profile = {
  ...baseProfile,
  role: 'super_admin',
  actions: [...baseProfile.actions, 'audit.read'],
  ranges: { ...baseProfile.ranges, 'audit.read': ['all'] },
};
const auditEvent = {
  id: tokenId,
  actor_id: id,
  actor_type: 'human',
  action: 'token.issue',
  target_id: tokenId,
  outcome: 'success',
  occurred_at: '2026-10-08T00:00:00+00:00',
  request_id: null,
};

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
  const application = createApplicationSession(createApiClient(adapter), {
    run: (_signal, operation) => operation(),
  });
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

describe('API Token and read-only audit workspace', () => {
  it('denies the direct token route without action/range and does not query', async () => {
    const { calls } = tokenFixture(baseProfile);
    await screen.findByText('当前账号没有 Token 查看权限。');
    expect(calls.some((call) => call.url === tokenBase)).toBe(false);
    expect(screen.queryByRole('link', { name: 'API Token' })).toBeNull();
  });
  it('strips secret extras from list data and refuses read-only writes', async () => {
    const profile = {
      ...tokenProfile,
      actions: [...baseProfile.actions, 'token.read'],
    };
    const { handlers, application } = tokenFixture(profile);
    handlers.set(`get ${tokenBase}`, () =>
      ok({
        items: [{ ...tokenMetadata, token: 'list-secret-fixture' }],
        total: 1,
        page: 1,
        page_size: 20,
      }),
    );
    await screen.findByText('client.fixture · 未撤销');
    expect(screen.queryByRole('button', { name: '签发 Token' })).toBeNull();
    expect(screen.queryByRole('button', { name: '撤销此 Token' })).toBeNull();
    expect(
      JSON.stringify(
        application.queries.getQueryData(['identity', 'tokens', id, 1]),
      ),
    ).not.toContain('list-secret-fixture');
  });
  it('requires explicit minimal scope and bounded expiry before issuing', async () => {
    const { user, calls } = tokenFixture();
    await user.click(await screen.findByRole('button', { name: '签发 Token' }));
    await user.type(screen.getByLabelText('Token 名称'), 'client.fixture');
    await user.click(screen.getByRole('button', { name: '确认签发' }));
    await screen.findByText('请明确选择最小访问权限');
    await user.click(screen.getByLabelText('读取自身资料'));
    await user.clear(screen.getByLabelText('有效期（天）'));
    await user.type(screen.getByLabelText('有效期（天）'), '91');
    await user.click(screen.getByRole('button', { name: '确认签发' }));
    await screen.findByText('有效期最多90天');
    expect(
      calls.filter((call) => call.method === 'post' && call.url === tokenBase),
    ).toHaveLength(0);
  });
  it('delivers a masked token once without query/mutation or browser storage', async () => {
    const { user, calls, application } = tokenFixture();
    await fillToken(user);
    await user.click(screen.getByRole('button', { name: '确认签发' }));
    const input = (await screen.findByLabelText(
      'API Token 原文',
    )) as HTMLInputElement;
    expect(input.type).toBe('password');
    expect(input.value).toBe(apiToken);
    const request = calls.find(
      (call) => call.method === 'post' && call.url === tokenBase,
    );
    expect(JSON.parse(request?.data as string)).toEqual({
      name: 'client.fixture',
      expires_in_days: 30,
      scopes: ['profile.read'],
    });
    expect(request?.headers.get('Authorization')).toBe(
      'Bearer jwt-test-fixture',
    );
    expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
    expect(
      JSON.stringify(
        application.queries
          .getQueryCache()
          .getAll()
          .map((q) => q.state.data),
      ),
    ).not.toContain(apiToken);
    expect(JSON.stringify(localStorage)).not.toContain(apiToken);
    expect(JSON.stringify(sessionStorage)).not.toContain(apiToken);
    await user.click(screen.getByRole('button', { name: '显示 Token' }));
    expect(input.type).toBe('text');
    await user.click(
      screen.getByRole('button', { name: '完成并清除 Token 原文' }),
    );
    await screen.findByRole('heading', { name: 'Token 列表' });
    expect(screen.queryByLabelText('API Token 原文')).toBeNull();
  });
  it('clears one-time delivery when navigating away and does not recover it', async () => {
    const { user } = tokenFixture();
    await fillToken(user);
    await user.click(screen.getByRole('button', { name: '确认签发' }));
    await screen.findByLabelText('API Token 原文');
    await user.click(screen.getByRole('link', { name: '个人资料' }));
    await screen.findByRole('heading', { name: '个人资料' });
    await user.click(screen.getByRole('link', { name: 'API Token' }));
    await screen.findByRole('heading', { name: 'Token 列表' });
    expect(screen.queryByLabelText('API Token 原文')).toBeNull();
  });
  it.each(['missing', 'foreign', 'extra-scope', 'network'])(
    'stops unknown %s issuance without automatic resend',
    async (kind) => {
      const { user, handlers, calls } = tokenFixture();
      handlers.set(`post ${tokenBase}`, () => {
        if (kind === 'network') throw new ApiError(0, 'NETWORK_UNAVAILABLE');
        return {
          status: 201,
          data: {
            ...tokenMetadata,
            token: kind === 'missing' ? undefined : apiToken,
            user_id: kind === 'foreign' ? memberId : id,
            scopes:
              kind === 'extra-scope'
                ? ['profile.read', 'user.create']
                : ['profile.read'],
          },
        };
      });
      await fillToken(user);
      await user.click(screen.getByRole('button', { name: '确认签发' }));
      await screen.findByRole('heading', { name: '签发结果尚未确认' });
      expect(screen.queryByLabelText('API Token 原文')).toBeNull();
      expect(screen.queryByRole('button', { name: '确认签发' })).toBeNull();
      expect(
        calls.filter(
          (call) => call.method === 'post' && call.url === tokenBase,
        ),
      ).toHaveLength(1);
      await user.click(screen.getByRole('button', { name: '核对 Token 列表' }));
      await screen.findByRole('heading', { name: 'Token 列表' });
    },
  );
  it('allows only one pending issuance and ignores its response after local logout', async () => {
    const { handlers, user, calls, application } = tokenFixture();
    let resolve!: (reply: Reply) => void;
    handlers.set(
      `post ${tokenBase}`,
      () =>
        new Promise<Reply>((done) => {
          resolve = done;
        }),
    );
    await fillToken(user);
    await user.dblClick(screen.getByRole('button', { name: '确认签发' }));
    await waitFor(() =>
      expect(
        calls.filter(
          (call) => call.method === 'post' && call.url === tokenBase,
        ),
      ).toHaveLength(1),
    );
    act(() => {
      application.session.clear();
    });
    await screen.findByRole('heading', { name: '登录工作空间' });
    await act(async () => {
      resolve({ status: 201, data: { ...tokenMetadata, token: apiToken } });
    });
    expect(screen.queryByLabelText('API Token 原文')).toBeNull();
    expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
  });
  it('requires confirmation and revokes the exact owner token without ending the JWT session', async () => {
    const { user, handlers, calls, application } = tokenFixture();
    await user.click(
      await screen.findByRole('button', { name: '撤销此 Token' }),
    );
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: '取消撤销 Token' }));
    await user.click(screen.getByRole('button', { name: '撤销此 Token' }));
    handlers.set(`delete ${tokenBase}/${tokenId}`, () => {
      handlers.set(`get ${tokenBase}`, () =>
        ok({
          items: [{ ...tokenMetadata, revoked_at: tokenMetadata.created_at }],
          total: 1,
          page: 1,
          page_size: 20,
        }),
      );
      return ok({});
    });
    await user.click(screen.getByRole('button', { name: '确认撤销 Token' }));
    await screen.findByText('client.fixture · 已撤销');
    expect(calls.filter((call) => call.method === 'delete')[0]?.url).toBe(
      `${tokenBase}/${tokenId}`,
    );
    expect(application.session.store.getState().status).toBe('authenticated');
    expect(screen.queryByRole('button', { name: '撤销此 Token' })).toBeNull();
  });
  it('stops uncertain revocation until explicitly checking metadata', async () => {
    const { user, handlers, calls } = tokenFixture();
    handlers.set(`delete ${tokenBase}/${tokenId}`, () =>
      denied(503, 'AUTH_UNAVAILABLE'),
    );
    await user.click(
      await screen.findByRole('button', { name: '撤销此 Token' }),
    );
    await user.click(screen.getByRole('button', { name: '确认撤销 Token' }));
    await screen.findByText(
      '撤销结果尚未确认，请先刷新 Token 核对，不要重复提交。',
    );
    expect(screen.queryByRole('button', { name: '确认撤销 Token' })).toBeNull();
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(1);
    await user.click(screen.getByRole('button', { name: '刷新 Token 核对' }));
    await screen.findByRole('button', { name: '撤销此 Token' });
  });
  it('rejects a list containing another owner rather than offering their token', async () => {
    const { handlers } = tokenFixture();
    handlers.set(`get ${tokenBase}`, () =>
      ok({
        items: [{ ...tokenMetadata, user_id: memberId }],
        total: 1,
        page: 1,
        page_size: 20,
      }),
    );
    await screen.findByText('未能确认服务返回的结果，请重新登录核对。');
    expect(screen.queryByRole('button', { name: '撤销此 Token' })).toBeNull();
  });
  it.each(['failure', 'page', 'size', 'owner'])(
    'keeps token reconciliation locked after an invalid %s read',
    async (kind) => {
      const { user, handlers, calls } = tokenFixture();
      await user.click(
        await screen.findByRole('button', { name: '撤销此 Token' }),
      );
      handlers.set(`delete ${tokenBase}/${tokenId}`, () =>
        denied(503, 'AUTH_UNAVAILABLE'),
      );
      await user.click(screen.getByRole('button', { name: '确认撤销 Token' }));
      await screen.findByText(
        '撤销结果尚未确认，请先刷新 Token 核对，不要重复提交。',
      );
      handlers.set(`get ${tokenBase}`, () =>
        kind === 'failure'
          ? denied(503, 'AUTH_UNAVAILABLE')
          : ok({
              items: [
                { ...tokenMetadata, user_id: kind === 'owner' ? memberId : id },
              ],
              total: 1,
              page: kind === 'page' ? 2 : 1,
              page_size: kind === 'size' ? 10 : 20,
            }),
      );
      await user.click(screen.getByRole('button', { name: '刷新 Token 核对' }));
      const list = screen
        .getByRole('heading', { name: 'Token 列表' })
        .closest('section')!;
      await within(list).findByRole('alert');
      expect(
        screen.getByText(
          '撤销结果尚未确认，请先刷新 Token 核对，不要重复提交。',
        ),
      ).not.toBeNull();
      expect(
        (
          screen.getByRole('button', {
            name: '签发 Token',
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(true);
      expect(
        screen.queryByRole('button', { name: '确认撤销 Token' }),
      ).toBeNull();
      handlers.set(`get ${tokenBase}`, () =>
        ok({ items: [tokenMetadata], total: 1, page: 1, page_size: 20 }),
      );
      await user.click(screen.getByRole('button', { name: '刷新 Token 核对' }));
      await waitFor(() =>
        expect(
          (
            screen.getByRole('button', {
              name: '撤销此 Token',
            }) as HTMLButtonElement
          ).disabled,
        ).toBe(false),
      );
      expect(calls.filter((call) => call.method === 'delete')).toHaveLength(1);
    },
  );
  it('keeps token revocation unknown during a slow metadata reconciliation', async () => {
    const { user, handlers, calls } = tokenFixture();
    await user.click(
      await screen.findByRole('button', { name: '撤销此 Token' }),
    );
    handlers.set(`delete ${tokenBase}/${tokenId}`, () =>
      denied(503, 'AUTH_UNAVAILABLE'),
    );
    await user.click(screen.getByRole('button', { name: '确认撤销 Token' }));
    await screen.findByRole('button', { name: '刷新 Token 核对' });
    let release!: (reply: Reply) => void;
    handlers.set(
      `get ${tokenBase}`,
      () =>
        new Promise<Reply>((done) => {
          release = done;
        }),
    );
    await user.click(screen.getByRole('button', { name: '刷新 Token 核对' }));
    await waitFor(() => expect(release).toBeTypeOf('function'));
    expect(
      screen.getByText('撤销结果尚未确认，请先刷新 Token 核对，不要重复提交。'),
    ).not.toBeNull();
    expect(
      (
        screen.getByRole('button', {
          name: '刷新 Token 核对',
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    expect(
      (screen.getByRole('button', { name: '签发 Token' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    expect(screen.queryByRole('button', { name: '撤销此 Token' })).toBeNull();
    await act(async () =>
      release(ok({ items: [tokenMetadata], total: 1, page: 1, page_size: 20 })),
    );
    await waitFor(() =>
      expect(
        (
          screen.getByRole('button', {
            name: '撤销此 Token',
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(false),
    );
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(1);
  });
  it('hides old token controls during a regular metadata refresh', async () => {
    const { user, handlers } = tokenFixture();
    await screen.findByRole('button', { name: '撤销此 Token' });
    let release!: (reply: Reply) => void;
    handlers.set(
      `get ${tokenBase}`,
      () =>
        new Promise<Reply>((done) => {
          release = done;
        }),
    );
    await user.click(screen.getByRole('button', { name: '刷新 Token' }));
    await waitFor(() => expect(release).toBeTypeOf('function'));
    expect(screen.queryByRole('button', { name: '撤销此 Token' })).toBeNull();
    expect(
      (screen.getByRole('button', { name: '签发 Token' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    await act(async () =>
      release(ok({ items: [tokenMetadata], total: 1, page: 1, page_size: 20 })),
    );
    await screen.findByRole('button', { name: '撤销此 Token' });
  });
  it('requires a fresh token selection after an external metadata refresh', async () => {
    const { user, handlers, application, calls } = tokenFixture();
    await user.click(
      await screen.findByRole('button', { name: '撤销此 Token' }),
    );
    let release!: (reply: Reply) => void;
    handlers.set(
      `get ${tokenBase}`,
      () =>
        new Promise<Reply>((done) => {
          release = done;
        }),
    );
    let refresh!: Promise<void>;
    act(() => {
      refresh = application.queries.invalidateQueries({
        queryKey: ['identity', 'tokens', id],
      });
    });
    await waitFor(() => expect(release).toBeTypeOf('function'));
    expect(screen.queryByRole('button', { name: '确认撤销 Token' })).toBeNull();
    await act(async () => {
      release(ok({ items: [tokenMetadata], total: 1, page: 1, page_size: 20 }));
      await refresh;
    });
    await screen.findByRole('button', { name: '撤销此 Token' });
    expect(screen.queryByRole('button', { name: '确认撤销 Token' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '撤销此 Token' }));
    expect(
      (
        screen.getByRole('button', {
          name: '确认撤销 Token',
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(false);
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(0);
  });
  it.each(['delivered', 'unknown'])(
    'clears %s issuance before reading metadata and blocks new issuance after read failure',
    async (kind) => {
      const { user, handlers, calls, application } = tokenFixture();
      if (kind === 'unknown')
        handlers.set(`post ${tokenBase}`, () =>
          denied(503, 'AUTH_UNAVAILABLE'),
        );
      await fillToken(user);
      await user.click(screen.getByRole('button', { name: '确认签发' }));
      if (kind === 'delivered') await screen.findByLabelText('API Token 原文');
      else await screen.findByRole('heading', { name: '签发结果尚未确认' });
      let release!: (reply: Reply) => void;
      handlers.set(
        `get ${tokenBase}`,
        () =>
          new Promise<Reply>((done) => {
            release = done;
          }),
      );
      await user.click(
        screen.getByRole('button', {
          name:
            kind === 'delivered' ? '完成并清除 Token 原文' : '核对 Token 列表',
        }),
      );
      await waitFor(() => expect(release).toBeTypeOf('function'));
      expect(screen.queryByLabelText('API Token 原文')).toBeNull();
      expect(
        (
          screen.getByRole('button', {
            name: '签发 Token',
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(true);
      await act(async () => release(denied(503, 'AUTH_UNAVAILABLE')));
      await within(
        screen.getByRole('heading', { name: 'Token 列表' }).closest('section')!,
      ).findByRole('alert');
      expect(
        (
          screen.getByRole('button', {
            name: '签发 Token',
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(true);
      handlers.set(`get ${tokenBase}`, () =>
        ok({ items: [tokenMetadata], total: 1, page: 1, page_size: 20 }),
      );
      await user.click(screen.getByRole('button', { name: '刷新 Token' }));
      await waitFor(() =>
        expect(
          (
            screen.getByRole('button', {
              name: '签发 Token',
            }) as HTMLButtonElement
          ).disabled,
        ).toBe(false),
      );
      expect(screen.queryByLabelText('API Token 原文')).toBeNull();
      expect(
        calls.filter(
          (call) => call.method === 'post' && call.url === tokenBase,
        ),
      ).toHaveLength(1);
      expect(
        JSON.stringify(
          application.queries
            .getQueryCache()
            .getAll()
            .map((q) => q.state.data),
        ),
      ).not.toContain(apiToken);
      expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
    },
  );
  it('preserves initial issuance alongside a pending read but requires a valid read after delivery closes', async () => {
    const { user, handlers, calls } = tokenFixture();
    let release!: (reply: Reply) => void;
    handlers.set(
      `get ${tokenBase}`,
      () =>
        new Promise<Reply>((done) => {
          release = done;
        }),
    );
    await waitFor(() => expect(release).toBeTypeOf('function'));
    expect(
      (screen.getByRole('button', { name: '签发 Token' }) as HTMLButtonElement)
        .disabled,
    ).toBe(false);
    expect(screen.queryByRole('button', { name: '撤销此 Token' })).toBeNull();
    await fillToken(user);
    await user.click(screen.getByRole('button', { name: '确认签发' }));
    await screen.findByLabelText('API Token 原文');
    await user.click(
      screen.getByRole('button', { name: '完成并清除 Token 原文' }),
    );
    expect(screen.queryByLabelText('API Token 原文')).toBeNull();
    expect(
      (screen.getByRole('button', { name: '签发 Token' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    await act(async () =>
      release(ok({ items: [tokenMetadata], total: 1, page: 1, page_size: 20 })),
    );
    await waitFor(() =>
      expect(
        (
          screen.getByRole('button', {
            name: '签发 Token',
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(false),
    );
    expect(
      calls.filter((call) => call.method === 'post' && call.url === tokenBase),
    ).toHaveLength(1);
  });
  it('blocks other human tokens despite user visibility', async () => {
    const profile: Profile = {
      ...adminProfile,
      actions: [...adminProfile.actions, 'token.read'],
      ranges: { ...adminProfile.ranges, 'token.read': ['self', 'machine'] },
    };
    const { handlers, calls } = tokenFixture(
      profile,
      `/users/${memberId}/tokens`,
      memberId,
    );
    handlers.set(`get /users/${memberId}`, () => ok(member));
    await screen.findByText('该用户不在 Token 可见范围内。');
    expect(calls.some((call) => call.url === `/users/${memberId}/tokens`)).toBe(
      false,
    );
  });
  it('delegates only to a machine and surfaces required server reauthentication', async () => {
    const profile: Profile = {
      ...adminProfile,
      actions: [
        ...adminProfile.actions,
        'token.read',
        'token.issue',
        'token.revoke',
      ],
      ranges: {
        ...adminProfile.ranges,
        'token.read': ['self', 'machine'],
        'token.issue': ['self', 'machine'],
        'token.revoke': ['self', 'non_privileged'],
      },
    };
    const { handlers, user, base, calls } = tokenFixture(
      profile,
      `/users/${memberId}/tokens`,
      memberId,
    );
    handlers.set(`get /users/${memberId}`, () =>
      ok({
        ...member,
        principal_type: 'machine',
        role_code: 'api_user',
        must_change_password: false,
      }),
    );
    handlers.set(`post ${base}`, () => denied(403, 'AUTH_REAUTH_REQUIRED'));
    await fillToken(user);
    await user.click(screen.getByRole('button', { name: '确认签发' }));
    await screen.findByText('请先验证当前密码，再继续操作。');
    expect(
      screen
        .getAllByRole('link', { name: '个人资料' })
        .every((link) => link.getAttribute('href') === '/account'),
    ).toBe(true);
    expect(
      calls.filter((call) => call.method === 'post' && call.url === base),
    ).toHaveLength(1);
    expect(screen.queryByLabelText('API Token 原文')).toBeNull();
  });
  it('does not issue for a disabled machine', async () => {
    const profile: Profile = {
      ...adminProfile,
      actions: [...adminProfile.actions, 'token.read', 'token.issue'],
      ranges: {
        ...adminProfile.ranges,
        'token.read': ['self', 'machine'],
        'token.issue': ['self', 'machine'],
      },
    };
    const { handlers } = tokenFixture(
      profile,
      `/users/${memberId}/tokens`,
      memberId,
    );
    handlers.set(`get /users/${memberId}`, () =>
      ok({
        ...member,
        principal_type: 'machine',
        role_code: 'api_user',
        status: 'disabled',
      }),
    );
    await screen.findByRole('heading', { name: 'Token 列表' });
    expect(screen.queryByRole('button', { name: '签发 Token' })).toBeNull();
  });
  it('paginates token metadata with explicit bounded reads', async () => {
    const { handlers, calls, user } = tokenFixture();
    let page = 1;
    handlers.set(`get ${tokenBase}`, () =>
      ok({ items: [], total: 21, page, page_size: 20 }),
    );
    await screen.findByText('第1页 · 共21项');
    page = 2;
    await user.click(screen.getByRole('button', { name: '下一页' }));
    await screen.findByText('第2页 · 共21项');
    expect(
      calls.filter((call) => call.url === tokenBase).at(-1)?.params,
    ).toEqual({ page: 2, page_size: 20 });
    expect(
      (screen.getByRole('button', { name: '下一页' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
  });
  it.each([
    { ...auditProfile, role: 'admin' as const },
    { ...auditProfile, actions: baseProfile.actions },
    {
      ...auditProfile,
      ranges: { ...auditProfile.ranges, 'audit.read': ['self' as const] },
    },
  ])(
    'denies audit without the complete privileged action/range contract',
    async (profile) => {
      // Isolate authorization assertions from the first lazy module transformation.
      // Real browser route tests continue to exercise loading the actual chunk.
      await import('@/features/identity/audit-page');
      const { calls } = fixture({ restored: true, path: '/audit', profile });
      await screen.findByText(
        '仅有全局审计查看权限的超级管理员可查看安全审计。',
      );
      expect(calls.some((call) => call.url === '/security/audit-events')).toBe(
        false,
      );
      expect(screen.queryByRole('link', { name: '安全审计' })).toBeNull();
    },
  );
  it('renders only audit metadata, strips details and performs no audit writes', async () => {
    const { handlers, application, calls } = fixture({
      restored: true,
      path: '/audit',
      profile: auditProfile,
    });
    handlers.set('get /security/audit-events', () =>
      ok({
        items: [{ ...auditEvent, details: { token: 'audit-secret-fixture' } }],
        total: 1,
        page: 1,
        page_size: 20,
      }),
    );
    await screen.findByText('token.issue · success');
    expect(
      JSON.stringify(
        application.queries.getQueryData(['identity', 'audit', 1]),
      ),
    ).not.toContain('audit-secret-fixture');
    expect(
      calls
        .filter((call) => call.url === '/security/audit-events')
        .every((call) => call.method === 'get'),
    ).toBe(true);
    expect(screen.queryByRole('button', { name: /删除|修改|导出/ })).toBeNull();
  });
  it('hides stale audit records on a failed refresh and recovers only explicitly', async () => {
    const { handlers, user, calls } = fixture({
      restored: true,
      path: '/audit',
      profile: auditProfile,
    });
    handlers.set('get /security/audit-events', () =>
      ok({ items: [auditEvent], total: 1, page: 1, page_size: 20 }),
    );
    await screen.findByText('token.issue · success');
    handlers.set('get /security/audit-events', () =>
      denied(403, 'AUTH_FORBIDDEN'),
    );
    await user.click(screen.getByRole('button', { name: '刷新审计' }));
    await screen.findByText('当前账号没有执行此操作的权限。');
    expect(screen.queryByText('token.issue · success')).toBeNull();
    const attempts = calls.filter(
      (call) => call.url === '/security/audit-events',
    ).length;
    handlers.set('get /security/audit-events', () =>
      ok({ items: [], total: 0, page: 1, page_size: 20 }),
    );
    await user.click(screen.getByRole('button', { name: '刷新审计' }));
    await screen.findByText('当前页没有审计记录。');
    expect(
      calls.filter((call) => call.url === '/security/audit-events'),
    ).toHaveLength(attempts + 1);
  });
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
  device_managed: false,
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

const lifecycleProfile: Profile = {
  ...adminProfile,
  actions: [
    ...adminProfile.actions,
    'user.status.update',
    'user.role.update',
    'user.password.reset',
    'session.read',
  ],
  ranges: {
    ...adminProfile.ranges,
    'user.status.update': ['non_privileged'],
    'user.role.update': ['non_privileged'],
    'user.password.reset': ['non_privileged'],
    'session.read': ['self', 'non_privileged'],
    'session.revoke': ['self', 'non_privileged'],
  },
};
function lifecycleFixture(profile = lifecycleProfile, initial = member) {
  const value = usersFixture(profile, `/users/${initial.id}`);
  let metadata = initial;
  value.handlers.set(`get /users/${initial.id}`, () => ok(metadata));
  return {
    ...value,
    update: (next: typeof member) => {
      metadata = next;
    },
  };
}
const sid = '00000000-0000-4000-8000-000000000003';
const sessionItem = {
  id: sid,
  created_at: '2026-10-08T00:00:00+00:00',
  last_refreshed_at: '2026-10-08T00:00:00+00:00',
  idle_expires_at: '2026-10-09T00:00:00+00:00',
  absolute_expires_at: '2026-10-15T00:00:00+00:00',
  revoked_at: null,
  is_current: false,
};
const ownSessionsProfile: Profile = {
  ...baseProfile,
  actions: [...baseProfile.actions, 'session.read'],
  ranges: { ...baseProfile.ranges, 'session.read': ['self'] },
};
function sessionsFixture(current = false, managed = false) {
  const value = managed
    ? usersFixture(lifecycleProfile, `/users/${memberId}/sessions`)
    : fixture({
        restored: true,
        path: '/sessions',
        profile: ownSessionsProfile,
      });
  const base = managed ? `/users/${memberId}/sessions` : '/me/sessions';
  value.handlers.set(`get ${base}`, () =>
    ok({
      items: [{ ...sessionItem, is_current: current }],
      total: 1,
      page: 1,
      page_size: 20,
    }),
  );
  return { ...value, base };
}

async function rereadProfile(
  value: ReturnType<typeof fixture>,
  profile: Profile,
) {
  value.handlers.set('get /me', () => ok(profile));
  await value.user.click(screen.getByRole('button', { name: '更新权限' }));
  await waitFor(() =>
    expect(value.application.queries.getQueryData(['identity', 'me'])).toEqual(
      profile,
    ),
  );
}
describe('identity workspace cross-page regression', () => {
  it('clears a created password when creation permission is reduced but reads remain', async () => {
    const value = usersFixture();
    value.handlers.set('post /users', () => ({
      status: 201,
      data: {
        ...member,
        temporary_password: 'created-password-fixture',
        password_expires_at: member.created_at,
      },
    }));
    await fillCreate(value.user);
    await value.user.click(screen.getByRole('button', { name: '确认创建' }));
    await screen.findByLabelText('临时密码');
    await rereadProfile(value, {
      ...adminProfile,
      actions: adminProfile.actions.filter(
        (action) => action !== 'user.create',
      ),
    });
    await screen.findByRole('heading', { name: '用户列表' });
    expect(screen.queryByLabelText('临时密码')).toBeNull();
    expect(screen.queryByRole('button', { name: '创建用户' })).toBeNull();
    expect(
      JSON.stringify(
        value.application.queries
          .getQueryCache()
          .getAll()
          .map((q) => q.state.data),
      ),
    ).not.toContain('created-password-fixture');
  });
  it('discards a status confirmation after only that action is removed', async () => {
    const value = lifecycleFixture();
    await value.user.click(
      await screen.findByRole('button', { name: '禁用用户' }),
    );
    await screen.findByRole('button', { name: '确认执行' });
    await rereadProfile(value, {
      ...lifecycleProfile,
      actions: lifecycleProfile.actions.filter(
        (action) => action !== 'user.status.update',
      ),
    });
    await screen.findByRole('button', { name: '调整角色' });
    expect(screen.queryByRole('button', { name: '确认执行' })).toBeNull();
    expect(screen.queryByRole('button', { name: '禁用用户' })).toBeNull();
    expect(value.calls.filter((call) => call.method === 'put')).toHaveLength(0);
  });
  it('clears token delivery when issue permission changes while read remains', async () => {
    const value = tokenFixture();
    await fillToken(value.user);
    await value.user.click(screen.getByRole('button', { name: '确认签发' }));
    await screen.findByLabelText('API Token 原文');
    await rereadProfile(value, {
      ...tokenProfile,
      actions: tokenProfile.actions.filter(
        (action) => action !== 'token.issue',
      ),
    });
    await screen.findByRole('heading', { name: 'Token 列表' });
    expect(screen.queryByLabelText('API Token 原文')).toBeNull();
    expect(screen.queryByRole('button', { name: '签发 Token' })).toBeNull();
  });
  it('does not lose delivery when a reread only changes permission ordering', async () => {
    const value = tokenFixture();
    await fillToken(value.user);
    await value.user.click(screen.getByRole('button', { name: '确认签发' }));
    await screen.findByLabelText('API Token 原文');
    await rereadProfile(value, {
      ...tokenProfile,
      actions: [...tokenProfile.actions].reverse(),
      ranges: Object.fromEntries(Object.entries(tokenProfile.ranges).reverse()),
    });
    expect(
      (screen.getByLabelText('API Token 原文') as HTMLInputElement).value,
    ).toBe(apiToken);
    expect(
      value.calls.filter(
        (call) => call.method === 'post' && call.url === tokenBase,
      ),
    ).toHaveLength(1);
  });
  it('hides cached audit data and menu after global scope is removed', async () => {
    const value = fixture({
      restored: true,
      path: '/audit',
      profile: auditProfile,
    });
    value.handlers.set('get /security/audit-events', () =>
      ok({ items: [auditEvent], total: 1, page: 1, page_size: 20 }),
    );
    await screen.findByText('token.issue · success');
    const attempts = value.calls.filter(
      (call) => call.url === '/security/audit-events',
    ).length;
    await rereadProfile(value, {
      ...auditProfile,
      ranges: { ...auditProfile.ranges, 'audit.read': ['self'] },
    });
    await screen.findByText('仅有全局审计查看权限的超级管理员可查看安全审计。');
    expect(screen.queryByText('token.issue · success')).toBeNull();
    expect(screen.queryByRole('link', { name: '安全审计' })).toBeNull();
    expect(
      value.calls.filter((call) => call.url === '/security/audit-events'),
    ).toHaveLength(attempts);
  });
  it('does not use stale profile permissions for navigation after a failed reread', async () => {
    const value = tokenFixture();
    await screen.findByRole('heading', { name: 'Token 列表' });
    value.handlers.set('get /me', () => denied(503, 'AUTH_UNAVAILABLE'));
    await value.user.click(screen.getByRole('button', { name: '更新权限' }));
    await screen.findByRole('heading', { name: '暂时无法读取资料' });
    expect(screen.queryByRole('link', { name: 'API Token' })).toBeNull();
    expect(screen.queryByRole('link', { name: '修改密码' })).toBeNull();
    expect(screen.queryByRole('button', { name: '签发 Token' })).toBeNull();
  });
  it.each([
    '/users',
    `/users/${memberId}`,
    '/sessions',
    `/users/${memberId}/sessions`,
    '/tokens',
    '/audit',
  ])(
    'redirects a temporary session before querying protected page %s',
    async (path) => {
      const value = fixture({
        restored: true,
        temporary: true,
        path,
        profile: lifecycleProfile,
      });
      await screen.findByLabelText('临时密码');
      expect(
        value.calls.some(
          (call) =>
            call.url === '/users' ||
            call.url?.startsWith('/users/') ||
            call.url === '/me/sessions' ||
            call.url === '/security/audit-events',
        ),
      ).toBe(false);
      expect(screen.queryByRole('link', { name: '用户管理' })).toBeNull();
    },
  );
  it.each([
    '/users',
    '/sessions',
    '/tokens',
    '/audit',
    `/users/${memberId}/tokens`,
  ])('rejects a machine at the workspace boundary for %s', async (path) => {
    const value = fixture({
      restored: true,
      path,
      profile: { ...auditProfile, principal_type: 'machine', role: 'api_user' },
    });
    await screen.findByRole('heading', { name: '此账号不能使用团队后台' });
    expect(
      value.calls.some(
        (call) =>
          call.url === '/users' ||
          call.url?.startsWith('/users/') ||
          call.url === '/me/sessions' ||
          call.url === '/security/audit-events',
      ),
    ).toBe(false);
  });
  it('clears metadata and delivery on API 401 without refreshing or replaying writes', async () => {
    const value = tokenFixture();
    await screen.findByText('client.fixture · 未撤销');
    const refreshes = value.calls.filter(
      (call) => call.url === '/auth/refresh',
    ).length;
    value.handlers.set(`post ${tokenBase}`, () => denied(401, 'AUTH_INVALID'));
    await fillToken(value.user);
    await value.user.click(screen.getByRole('button', { name: '确认签发' }));
    await screen.findByRole('heading', { name: '登录工作空间' });
    expect(value.application.session.store.getState().status).toBe('anonymous');
    expect(
      value.application.queries.getQueryData(['identity', 'tokens', id, 1]),
    ).toBeUndefined();
    expect(screen.queryByLabelText('API Token 原文')).toBeNull();
    expect(
      value.calls.filter((call) => call.url === '/auth/refresh'),
    ).toHaveLength(refreshes);
    expect(
      value.calls.filter(
        (call) => call.method === 'post' && call.url === tokenBase,
      ),
    ).toHaveLength(1);
  });
});

describe('user lifecycle and login sessions', () => {
  async function unknownUserChange(
    kind: 'status' | 'enable' | 'role' | 'reset' = 'reset',
  ) {
    const value = lifecycleFixture(
      lifecycleProfile,
      kind === 'enable' ? { ...member, status: 'disabled' } : member,
    );
    const path = `/users/${memberId}/${kind === 'reset' ? 'password-reset' : kind === 'enable' ? 'status' : kind}`;
    value.handlers.set(`${kind === 'reset' ? 'post' : 'put'} ${path}`, () =>
      denied(503, 'AUTH_UNAVAILABLE'),
    );
    await value.user.click(
      await screen.findByRole('button', {
        name:
          kind === 'reset'
            ? '重置密码'
            : kind === 'role'
              ? '调整角色'
              : kind === 'enable'
                ? '启用用户'
                : '禁用用户',
      }),
    );
    await value.user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByRole('heading', { name: '修改结果尚未确认' });
    return { ...value, path };
  }
  it('rejects user metadata belonging to a different route target', async () => {
    const { handlers, calls } = lifecycleFixture();
    handlers.set(`get /users/${memberId}`, () =>
      ok({ ...member, id: tokenId }),
    );
    await screen.findByText('未能确认服务返回的结果，请重新登录核对。');
    expect(screen.queryByRole('button', { name: '禁用用户' })).toBeNull();
    expect(screen.queryByRole('link', { name: '查看用户会话' })).toBeNull();
    expect(calls.some((call) => call.method === 'put')).toBe(false);
  });
  it.each(['status', 'enable', 'role', 'reset'] as const)(
    'keeps unknown user %s changes locked throughout slow reconciliation',
    async (kind) => {
      const { user, handlers, calls, path } = await unknownUserChange(kind);
      let release!: (reply: Reply) => void;
      handlers.set(
        `get /users/${memberId}`,
        () =>
          new Promise<Reply>((done) => {
            release = done;
          }),
      );
      await user.click(screen.getByRole('button', { name: '刷新资料核对' }));
      await waitFor(() => expect(release).toBeTypeOf('function'));
      expect(
        screen.getByRole('heading', { name: '修改结果尚未确认' }),
      ).not.toBeNull();
      expect(
        (
          screen.getByRole('button', {
            name: '刷新资料核对',
          }) as HTMLButtonElement
        ).disabled,
      ).toBe(true);
      expect(screen.queryByRole('button', { name: '重置密码' })).toBeNull();
      expect(screen.queryByRole('button', { name: '确认执行' })).toBeNull();
      await act(async () =>
        release(
          ok(kind === 'enable' ? { ...member, status: 'disabled' } : member),
        ),
      );
      await screen.findByRole('button', { name: '重置密码' });
      expect(
        calls.filter((call) => call.url === path && call.method !== 'get'),
      ).toHaveLength(1);
    },
  );
  it.each(['failure', 'foreign'])(
    'retains unknown user changes after a %s metadata reread',
    async (kind) => {
      const { user, handlers, calls, path } = await unknownUserChange();
      handlers.set(`get /users/${memberId}`, () =>
        kind === 'failure'
          ? denied(503, 'AUTH_UNAVAILABLE')
          : ok({ ...member, id: tokenId }),
      );
      await user.click(screen.getByRole('button', { name: '刷新资料核对' }));
      await screen.findByRole('button', { name: '重新读取用户' });
      expect(
        screen.getByRole('heading', { name: '修改结果尚未确认' }),
      ).not.toBeNull();
      expect(screen.queryByRole('button', { name: '重置密码' })).toBeNull();
      handlers.set(`get /users/${memberId}`, () => ok(member));
      await user.click(screen.getByRole('button', { name: '刷新资料核对' }));
      await screen.findByRole('button', { name: '重置密码' });
      expect(
        calls.filter((call) => call.url === path && call.method === 'post'),
      ).toHaveLength(1);
    },
  );
  it('discards old user confirmations after metadata refresh without issuing a write', async () => {
    const { user, handlers, calls, application } = lifecycleFixture();
    await user.click(await screen.findByRole('button', { name: '禁用用户' }));
    let release!: (reply: Reply) => void;
    handlers.set(
      `get /users/${memberId}`,
      () =>
        new Promise<Reply>((done) => {
          release = done;
        }),
    );
    let refresh!: Promise<void>;
    act(() => {
      refresh = application.queries.invalidateQueries({
        queryKey: ['identity', 'user', memberId],
      });
    });
    await waitFor(() => expect(release).toBeTypeOf('function'));
    expect(screen.queryByRole('button', { name: '确认执行' })).toBeNull();
    expect(screen.queryByRole('button', { name: '禁用用户' })).toBeNull();
    await act(async () => {
      release(ok(member));
      await refresh;
    });
    await screen.findByRole('button', { name: '禁用用户' });
    expect(screen.queryByRole('button', { name: '确认执行' })).toBeNull();
    expect(calls.filter((call) => call.method === 'put')).toHaveLength(0);
  });
  it('preserves an in-flight user mutation when an unrelated metadata refresh finishes first', async () => {
    const { user, handlers, calls, application } = lifecycleFixture();
    let finishWrite!: (reply: Reply) => void;
    handlers.set(
      `put /users/${memberId}/status`,
      () =>
        new Promise<Reply>((done) => {
          finishWrite = done;
        }),
    );
    await user.click(await screen.findByRole('button', { name: '禁用用户' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await waitFor(() => expect(finishWrite).toBeTypeOf('function'));
    await act(async () => {
      await application.queries.invalidateQueries({
        queryKey: ['identity', 'user', memberId],
      });
    });
    await act(async () => finishWrite(denied(503, 'AUTH_UNAVAILABLE')));
    await screen.findByRole('heading', { name: '修改结果尚未确认' });
    expect(screen.queryByRole('button', { name: '禁用用户' })).toBeNull();
    expect(calls.filter((call) => call.method === 'put')).toHaveLength(1);
  });
  it('clears delivered passwords immediately and requires successful metadata recovery before new user changes', async () => {
    const { user, handlers, calls, application } = lifecycleFixture();
    handlers.set(`post /users/${memberId}/password-reset`, () =>
      ok({
        ...member,
        temporary_password: 'recovery-password-fixture',
        password_expires_at: member.created_at,
      }),
    );
    await user.click(await screen.findByRole('button', { name: '重置密码' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByLabelText('新临时密码');
    let release!: (reply: Reply) => void;
    handlers.set(
      `get /users/${memberId}`,
      () =>
        new Promise<Reply>((done) => {
          release = done;
        }),
    );
    await user.click(screen.getByRole('button', { name: '完成并清除新密码' }));
    await waitFor(() => expect(release).toBeTypeOf('function'));
    expect(screen.queryByLabelText('新临时密码')).toBeNull();
    expect(screen.queryByRole('button', { name: '重置密码' })).toBeNull();
    await act(async () => release(denied(503, 'AUTH_UNAVAILABLE')));
    await screen.findByRole('button', { name: '重新读取用户' });
    expect(screen.queryByRole('button', { name: '重置密码' })).toBeNull();
    handlers.set(`get /users/${memberId}`, () => ok(member));
    await user.click(screen.getByRole('button', { name: '刷新资料核对' }));
    await screen.findByRole('button', { name: '重置密码' });
    expect(screen.queryByLabelText('新临时密码')).toBeNull();
    expect(
      JSON.stringify(
        application.queries
          .getQueryCache()
          .getAll()
          .map((q) => q.state.data),
      ),
    ).not.toContain('recovery-password-fixture');
    expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
    expect(
      calls.filter((call) => call.url?.endsWith('/password-reset')),
    ).toHaveLength(1);
  });
  it('keeps unknown user changes locked when the roles reread fails despite valid user metadata', async () => {
    const { user, handlers, calls, path } = await unknownUserChange();
    handlers.set('get /roles', () => denied(503, 'AUTH_UNAVAILABLE'));
    await user.click(screen.getByRole('button', { name: '刷新资料核对' }));
    await screen.findByText('服务暂时不可用，请稍后再试。');
    await screen.findByRole('heading', { name: '修改结果尚未确认' });
    expect(screen.queryByRole('button', { name: '重置密码' })).toBeNull();
    handlers.set('get /roles', () => ok({ items: roleSummaries }));
    await user.click(screen.getByRole('button', { name: '刷新资料核对' }));
    await screen.findByRole('button', { name: '重置密码' });
    expect(
      calls.filter((call) => call.url === path && call.method === 'post'),
    ).toHaveLength(1);
  });
  it('clears the original login after a canceled self role mutation without replaying it', async () => {
    const profile: Profile = {
      ...lifecycleProfile,
      role: 'super_admin',
      ranges: {
        ...lifecycleProfile.ranges,
        'user.read': ['all'],
        'user.role.update': ['all'],
      },
    };
    const { user, handlers, calls, application } = lifecycleFixture(profile, {
      ...member,
      id,
      role_code: 'super_admin',
    });
    handlers.set(`put /users/${id}/role`, () => {
      throw new CanceledError();
    });
    await user.click(await screen.findByRole('button', { name: '调整角色' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByRole('heading', { name: '登录工作空间' });
    expect(application.session.store.getState().status).toBe('anonymous');
    expect(calls.filter((call) => call.method === 'put')).toHaveLength(1);
  });
  it('does not let a late self-write service failure log out a new identity', async () => {
    const profile: Profile = {
      ...lifecycleProfile,
      role: 'super_admin',
      ranges: {
        ...lifecycleProfile.ranges,
        'user.read': ['all'],
        'user.role.update': ['all'],
      },
    };
    const { handlers, user, application } = lifecycleFixture(profile, {
      ...member,
      id,
      role_code: 'super_admin',
    });
    let resolve!: (reply: Reply) => void;
    handlers.set(
      `put /users/${id}/role`,
      () =>
        new Promise<Reply>((done) => {
          resolve = done;
        }),
    );
    await user.click(await screen.findByRole('button', { name: '调整角色' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await act(async () => {
      application.session.clear();
      const login = application.session.login(
        'fresh.fixture',
        'fresh-password-fixture',
      );
      // A Cookie-affecting self mutation must settle before the next login.
      resolve(denied(503, 'AUTH_UNAVAILABLE'));
      await login;
    });
    await waitFor(() =>
      expect(application.session.store.getState().status).toBe('authenticated'),
    );
    expect(
      screen.queryByText(
        '账号修改结果尚未确认，请重新登录核对，不要重复提交。',
      ),
    ).toBeNull();
  });
  it('does not let a canceled self mutation clear a newly established login', async () => {
    const profile: Profile = {
      ...lifecycleProfile,
      role: 'super_admin',
      ranges: {
        ...lifecycleProfile.ranges,
        'user.read': ['all'],
        'user.role.update': ['all'],
      },
    };
    const { handlers, user, application } = lifecycleFixture(profile, {
      ...member,
      id,
      role_code: 'super_admin',
    });
    let resolve!: (reply: Reply) => void;
    handlers.set(
      `put /users/${id}/role`,
      () =>
        new Promise<Reply>((done) => {
          resolve = done;
        }),
    );
    await user.click(await screen.findByRole('button', { name: '调整角色' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await act(async () => {
      application.session.clear();
      const login = application.session.login(
        'fresh.fixture',
        'fresh-password-fixture',
      );
      // A Cookie-affecting self mutation must settle before the next login.
      resolve(ok({ ...member, id, role_code: 'user' }));
      await login;
    });
    await waitFor(() =>
      expect(application.session.store.getState().status).toBe('authenticated'),
    );
    expect(
      screen.queryByText(
        '账号修改结果尚未确认，请重新登录核对，不要重复提交。',
      ),
    ).toBeNull();
  });
  it('keeps session pagination explicit and uses bounded page parameters', async () => {
    const { handlers, user, calls, base, application } = sessionsFixture();
    handlers.set(`get ${base}`, () => {
      const page = Number(calls.at(-1)?.params?.page ?? 1);
      return ok({
        items: page === 1 ? [sessionItem] : [],
        total: 21,
        page,
        page_size: 20,
      });
    });
    await screen.findByText('第1页 · 共21项', undefined, {
      onTimeout: () => {
        // Fixed labels/counts only: never dump the DOM, request headers or bodies.
        const profile = application.queries.getQueryState(['identity', 'me']);
        const entries = application.queries.getQueryState([
          'identity',
          'sessions',
          id,
          base,
          1,
        ]);
        const count = (path: string) =>
          calls.filter((call) => call.url === path).length;
        return new Error(
          `Session pagination not ready: auth=${application.session.store.getState().status}; ` +
            `context=${count('/auth/context')}; refresh=${count('/auth/refresh')}; ` +
            `profile=${count('/me')}/${profile?.status ?? 'absent'}/${profile?.fetchStatus ?? 'absent'}; ` +
            `sessions=${count(base)}/${entries?.status ?? 'absent'}/${entries?.fetchStatus ?? 'absent'}`,
        );
      },
    });
    await user.click(screen.getByRole('button', { name: '下一页' }));
    await screen.findByText('第2页 · 共21项');
    expect(
      screen.getByRole('button', { name: '下一页' }).hasAttribute('disabled'),
    ).toBe(true);
    expect(calls.filter((call) => call.url === base).at(-1)?.params).toEqual({
      page: 2,
      page_size: 20,
    });
  });
  it('enables a disabled account without claiming old credentials are restored', async () => {
    const { handlers, user, calls, update } = lifecycleFixture(
      lifecycleProfile,
      { ...member, status: 'disabled' },
    );
    handlers.set(`put /users/${memberId}/status`, () => {
      update(member);
      return ok(member);
    });
    await user.click(await screen.findByRole('button', { name: '启用用户' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByRole('button', { name: '禁用用户' });
    expect(
      JSON.parse(calls.find((call) => call.method === 'put')?.data as string),
    ).toEqual({ status: 'active' });
  });
  it('treats a reset response missing its secret as uncertain without resubmitting', async () => {
    const { handlers, user, calls } = lifecycleFixture();
    handlers.set(`post /users/${memberId}/password-reset`, () => ok(member));
    await user.click(await screen.findByRole('button', { name: '重置密码' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByRole('heading', { name: '修改结果尚未确认' });
    expect(
      calls.filter((call) => call.url?.endsWith('/password-reset')),
    ).toHaveLength(1);
    expect(screen.queryByLabelText('新临时密码')).toBeNull();
  });
  it('discards a pending reset response after local identity has ended', async () => {
    const { handlers, user, calls, application } = lifecycleFixture();
    let resolve!: (reply: Reply) => void;
    handlers.set(
      `post /users/${memberId}/password-reset`,
      () =>
        new Promise<Reply>((done) => {
          resolve = done;
        }),
    );
    await user.click(await screen.findByRole('button', { name: '重置密码' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await user.click(screen.getByRole('button', { name: '正在处理…' }));
    await act(async () => {
      application.session.clear();
      resolve(
        ok({
          ...member,
          temporary_password: 'late-reset-fixture',
          password_expires_at: '2026-10-09T00:00:00+00:00',
        }),
      );
    });
    await screen.findByRole('heading', { name: '登录工作空间' });
    expect(screen.queryByLabelText('新临时密码')).toBeNull();
    expect(
      calls.filter((call) => call.url?.endsWith('/password-reset')),
    ).toHaveLength(1);
  });
  it('uses the managed current-session path with CSRF and clears local identity', async () => {
    const profile: Profile = {
      ...ownSessionsProfile,
      actions: [...ownSessionsProfile.actions, 'user.read'],
      ranges: { ...ownSessionsProfile.ranges, 'user.read': ['self'] },
    };
    const { handlers, user, calls, application } = usersFixture(
      profile,
      `/users/${id}/sessions`,
    );
    handlers.set(`get /users/${id}`, () => ok({ ...member, id }));
    handlers.set(`get /users/${id}/sessions`, () =>
      ok({
        items: [{ ...sessionItem, is_current: true }],
        total: 1,
        page: 1,
        page_size: 20,
      }),
    );
    await user.click(
      await screen.findByRole('button', { name: '撤销当前登录' }),
    );
    await user.click(screen.getByRole('button', { name: '确认撤销' }));
    await screen.findByRole('heading', { name: '登录工作空间' });
    const write = calls.find((call) => call.method === 'delete');
    expect(write?.url).toBe(`/users/${id}/sessions/${sid}`);
    expect(write?.headers.get('X-CSRF-Token')).toBe('csrf-test');
    expect(application.session.store.getState().status).toBe('anonymous');
  });
  it('requires explicit confirmation and sends only the status field', async () => {
    const value = lifecycleFixture();
    const { user, calls, handlers, update } = value;
    handlers.set(`put /users/${memberId}/status`, () => {
      const next = { ...member, status: 'disabled' };
      update(next);
      return ok(next);
    });
    await user.click(await screen.findByRole('button', { name: '禁用用户' }));
    expect(calls.some((call) => call.method === 'put')).toBe(false);
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByRole('button', { name: '启用用户' });
    const write = calls.find((call) => call.method === 'put');
    expect(JSON.parse(write?.data as string)).toEqual({ status: 'disabled' });
  });
  it('lets users cancel a dangerous operation without writing', async () => {
    const { user, calls } = lifecycleFixture();
    await user.click(await screen.findByRole('button', { name: '禁用用户' }));
    await user.click(screen.getByRole('button', { name: '取消操作' }));
    expect(calls.some((call) => call.method === 'put')).toBe(false);
  });
  it('does not expose administrator self mutation outside nonprivileged scope', async () => {
    const { calls } = lifecycleFixture(lifecycleProfile, {
      ...member,
      id,
      role_code: 'admin',
    });
    await screen.findByRole('heading', { name: '测试成员' });
    expect(screen.queryByRole('button', { name: '禁用用户' })).toBeNull();
    expect(screen.queryByRole('button', { name: '调整角色' })).toBeNull();
    expect(screen.queryByRole('button', { name: '重置密码' })).toBeNull();
    expect(calls.some((call) => call.method === 'put')).toBe(false);
  });
  it('handles last administrator conflicts without changing metadata or retrying', async () => {
    const profile: Profile = {
      ...lifecycleProfile,
      role: 'super_admin',
      ranges: Object.fromEntries(
        lifecycleProfile.actions.map((action) => [
          action,
          action.startsWith('user.') || action.startsWith('session.')
            ? ['all']
            : (lifecycleProfile.ranges[action] ?? []),
        ]),
      ),
    };
    const { handlers, user, calls } = lifecycleFixture(profile, {
      ...member,
      role_code: 'super_admin',
      must_change_password: false,
    });
    handlers.set(`put /users/${memberId}/status`, () =>
      denied(409, 'LAST_ADMIN_REQUIRED'),
    );
    await user.click(await screen.findByRole('button', { name: '禁用用户' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByText('必须保留至少一位可用超级管理员。');
    expect(calls.filter((call) => call.method === 'put')).toHaveLength(1);
  });
  it('shows recent password verification rejection for reset and does not cache a password', async () => {
    const { handlers, user, calls, application } = lifecycleFixture();
    handlers.set(`post /users/${memberId}/password-reset`, () =>
      denied(403, 'AUTH_REAUTH_REQUIRED'),
    );
    await user.click(await screen.findByRole('button', { name: '重置密码' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByText('请先验证当前密码，再继续操作。');
    expect(
      calls.filter((call) => call.url?.endsWith('/password-reset')),
    ).toHaveLength(1);
    expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
  });
  it('delivers a reset password only locally and clears it before metadata reload', async () => {
    const { handlers, user, calls, application } = lifecycleFixture();
    handlers.set(`post /users/${memberId}/password-reset`, () =>
      ok({
        ...member,
        temporary_password: 'reset-secret-fixture',
        password_expires_at: '2026-10-09T00:00:00+00:00',
      }),
    );
    await user.click(await screen.findByRole('button', { name: '重置密码' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByRole('heading', { name: '临时密码已生成' });
    expect((screen.getByLabelText('新临时密码') as HTMLInputElement).type).toBe(
      'password',
    );
    expect(
      JSON.stringify(
        application.queries
          .getQueryCache()
          .getAll()
          .map((item) => item.state.data),
      ),
    ).not.toContain('reset-secret-fixture');
    expect(
      JSON.parse(
        calls.find((call) => call.url?.endsWith('/password-reset'))
          ?.data as string,
      ),
    ).toEqual({});
    await user.click(screen.getByRole('button', { name: '完成并清除新密码' }));
    await waitFor(() =>
      expect(screen.queryByLabelText('新临时密码')).toBeNull(),
    );
  });
  it('converts a human to a machine with a controlled role and no password', async () => {
    const { handlers, user, calls, update } = lifecycleFixture();
    handlers.set(`put /users/${memberId}/role`, () => {
      const next = {
        ...member,
        role_code: 'api_user',
        principal_type: 'machine',
        must_change_password: false,
      };
      update(next);
      return ok(next);
    });
    await user.click(await screen.findByRole('button', { name: '调整角色' }));
    expect(
      screen.getAllByRole('option').map((option) => option.textContent),
    ).toEqual(['API用户']);
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByText('不使用登录密码');
    expect(
      JSON.parse(calls.find((call) => call.method === 'put')?.data as string),
    ).toEqual({ role_code: 'api_user' });
    expect(screen.queryByRole('button', { name: '重置密码' })).toBeNull();
  });
  it('requires a one-time password when converting a machine to a human', async () => {
    const { handlers, user } = lifecycleFixture(lifecycleProfile, {
      ...member,
      role_code: 'api_user',
      principal_type: 'machine',
      must_change_password: false,
    });
    handlers.set(`put /users/${memberId}/role`, () =>
      ok({
        ...member,
        temporary_password: 'converted-secret-fixture',
        password_expires_at: '2026-10-09T00:00:00+00:00',
      }),
    );
    await user.click(await screen.findByRole('button', { name: '调整角色' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByRole('heading', { name: '临时密码已生成' });
  });
  it('stops an unknown reset and verifies only metadata without resending', async () => {
    const { handlers, user, calls } = lifecycleFixture();
    handlers.set(`post /users/${memberId}/password-reset`, () =>
      denied(503, 'AUTH_UNAVAILABLE'),
    );
    await user.click(await screen.findByRole('button', { name: '重置密码' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByRole('heading', { name: '修改结果尚未确认' });
    expect(screen.queryByRole('button', { name: '确认执行' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '刷新资料核对' }));
    await screen.findByRole('button', { name: '重置密码' });
    expect(
      calls.filter((call) => call.url?.endsWith('/password-reset')),
    ).toHaveLength(1);
  });
  it('clears local identity after a successful self role change', async () => {
    const profile: Profile = {
      ...lifecycleProfile,
      role: 'super_admin',
      ranges: Object.fromEntries(
        lifecycleProfile.actions.map((action) => [
          action,
          action.startsWith('user.') || action.startsWith('session.')
            ? ['all']
            : (lifecycleProfile.ranges[action] ?? []),
        ]),
      ),
    };
    const { handlers, user, application } = lifecycleFixture(profile, {
      ...member,
      id,
      role_code: 'super_admin',
    });
    handlers.set(`put /users/${id}/role`, () =>
      ok({ ...member, id, role_code: 'user' }),
    );
    await user.click(await screen.findByRole('button', { name: '调整角色' }));
    await user.click(screen.getByRole('button', { name: '确认执行' }));
    await screen.findByRole('heading', { name: '登录工作空间' });
    expect(application.session.store.getState().status).toBe('anonymous');
    await screen.findByText('当前账号资料已变更，请重新登录核对权限。');
  });
  it('rejects session reading before a request when scope is absent', async () => {
    const { calls } = fixture({
      restored: true,
      path: '/sessions',
      profile: baseProfile,
    });
    await screen.findByText('当前账号没有会话查看权限。');
    expect(calls.some((call) => call.url === '/me/sessions')).toBe(false);
  });
  it('revokes current login with CSRF and clears all local identity', async () => {
    const { user, calls, application } = sessionsFixture(true);
    await user.click(
      await screen.findByRole('button', { name: '撤销当前登录' }),
    );
    await user.click(screen.getByRole('button', { name: '确认撤销' }));
    await screen.findByRole('heading', { name: '登录工作空间' });
    const write = calls.find((call) => call.method === 'delete');
    expect(write?.url).toBe(`/me/sessions/${sid}`);
    expect(write?.headers.get('X-CSRF-Token')).toBe('csrf-test');
    expect(application.session.store.getState().status).toBe('anonymous');
    expect(
      application.queries.getQueryData(['identity', 'me']),
    ).toBeUndefined();
  });
  it('clears current login on an unknown revocation result without automatic retry', async () => {
    const { user, handlers, calls, application } = sessionsFixture(true);
    handlers.set(`delete /me/sessions/${sid}`, () =>
      denied(503, 'AUTH_UNAVAILABLE'),
    );
    await user.click(
      await screen.findByRole('button', { name: '撤销当前登录' }),
    );
    await user.click(screen.getByRole('button', { name: '确认撤销' }));
    await screen.findByRole('heading', { name: '登录工作空间' });
    await screen.findByText(
      '当前会话撤销结果尚未确认，本机登录已清除，请重新登录核对。',
    );
    expect(application.session.store.getState().status).toBe('anonymous');
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(1);
  });
  it('revokes another login without CSRF or logging out the actor', async () => {
    const { user, calls, handlers, application, base } = sessionsFixture(
      false,
      true,
    );
    handlers.set(`delete ${base}/${sid}`, () => {
      handlers.set(`get ${base}`, () =>
        ok({
          items: [{ ...sessionItem, revoked_at: '2026-10-08T01:00:00+00:00' }],
          total: 1,
          page: 1,
          page_size: 20,
        }),
      );
      return ok({});
    });
    await user.click(await screen.findByRole('button', { name: '撤销此登录' }));
    await user.click(screen.getByRole('button', { name: '确认撤销' }));
    await screen.findByText('其他登录 · 已撤销');
    const write = calls.find((call) => call.method === 'delete');
    expect(write?.url).toBe(`${base}/${sid}`);
    expect(write?.headers.get('X-CSRF-Token')).toBeUndefined();
    expect(application.session.store.getState().status).toBe('authenticated');
  });
  it('stops uncertain other-session revocation until explicit read verification', async () => {
    const { user, handlers, calls, base } = sessionsFixture();
    handlers.set(`delete ${base}/${sid}`, () =>
      denied(503, 'AUTH_UNAVAILABLE'),
    );
    await user.click(await screen.findByRole('button', { name: '撤销此登录' }));
    await user.click(screen.getByRole('button', { name: '确认撤销' }));
    await screen.findByText(
      '撤销结果尚未确认，请先刷新会话核对，不要重复提交。',
    );
    expect(screen.queryByRole('button', { name: '确认撤销' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '刷新会话核对' }));
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(1);
  });
  it.each([
    [false, false],
    [false, true],
    [true, false],
  ])(
    'keeps cancelled session revocation unknown (current=%s managed=%s)',
    async (current, managed) => {
      const { user, handlers, calls, base, application } = sessionsFixture(
        current,
        managed,
      );
      handlers.set(`delete ${base}/${sid}`, () => {
        throw new CanceledError('synthetic cancellation');
      });
      await user.click(
        await screen.findByRole('button', {
          name: current ? '撤销当前登录' : '撤销此登录',
        }),
      );
      await user.click(screen.getByRole('button', { name: '确认撤销' }));
      if (current) {
        await screen.findByRole('heading', { name: '登录工作空间' });
        expect(application.session.store.getState().status).toBe('anonymous');
      } else {
        await screen.findByText(
          '撤销结果尚未确认，请先刷新会话核对，不要重复提交。',
        );
        expect(screen.queryByRole('button', { name: '确认撤销' })).toBeNull();
        expect(application.session.store.getState().status).toBe(
          'authenticated',
        );
      }
      expect(calls.filter((call) => call.method === 'delete')).toHaveLength(1);
    },
  );

  it('keeps unknown session revocation locked during slow verification', async () => {
    const { user, handlers, calls, base } = sessionsFixture();
    handlers.set(`delete ${base}/${sid}`, () =>
      denied(503, 'AUTH_UNAVAILABLE'),
    );
    await user.click(await screen.findByRole('button', { name: '撤销此登录' }));
    await user.click(screen.getByRole('button', { name: '确认撤销' }));
    await screen.findByText(
      '撤销结果尚未确认，请先刷新会话核对，不要重复提交。',
    );
    let release!: (reply: Reply) => void;
    handlers.set(
      `get ${base}`,
      () =>
        new Promise<Reply>((resolve) => {
          release = resolve;
        }),
    );
    await user.click(screen.getByRole('button', { name: '刷新会话核对' }));
    await waitFor(() => expect(release).toBeTypeOf('function'));
    expect(screen.queryByRole('button', { name: '撤销此登录' })).toBeNull();
    expect(
      screen.getByText('撤销结果尚未确认，请先刷新会话核对，不要重复提交。'),
    ).toBeTruthy();
    await act(async () =>
      release(
        ok({
          items: [{ ...sessionItem, revoked_at: '2026-10-08T01:00:00+00:00' }],
          total: 1,
          page: 1,
          page_size: 20,
        }),
      ),
    );
    await screen.findByText('其他登录 · 已撤销');
    expect(screen.queryByRole('button', { name: '刷新会话核对' })).toBeNull();
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(1);
  });

  it.each([
    ['failed read', denied(503, 'AUTH_UNAVAILABLE')],
    [
      'wrong page',
      ok({ items: [sessionItem], total: 1, page: 2, page_size: 20 }),
    ],
    [
      'wrong page size',
      ok({ items: [sessionItem], total: 1, page: 1, page_size: 10 }),
    ],
  ])(
    'does not unlock unknown session revocation after %s',
    async (_label, response) => {
      const { user, handlers, calls, base } = sessionsFixture();
      handlers.set(`delete ${base}/${sid}`, () =>
        denied(503, 'AUTH_UNAVAILABLE'),
      );
      await user.click(
        await screen.findByRole('button', { name: '撤销此登录' }),
      );
      await user.click(screen.getByRole('button', { name: '确认撤销' }));
      await screen.findByText(
        '撤销结果尚未确认，请先刷新会话核对，不要重复提交。',
      );
      handlers.set(`get ${base}`, () => response);
      await user.click(screen.getByRole('button', { name: '刷新会话核对' }));
      await within(
        screen.getByRole('heading', { name: '会话列表' }).closest('section')!,
      ).findByText(
        _label === 'failed read'
          ? '服务暂时不可用，请稍后再试。'
          : '未能确认服务返回的结果，请重新登录核对。',
      );
      expect(
        screen.getByText('撤销结果尚未确认，请先刷新会话核对，不要重复提交。'),
      ).toBeTruthy();
      expect(screen.queryByRole('button', { name: '撤销此登录' })).toBeNull();
      handlers.set(`get ${base}`, () =>
        ok({
          items: [{ ...sessionItem, revoked_at: '2026-10-08T01:00:00+00:00' }],
          total: 1,
          page: 1,
          page_size: 20,
        }),
      );
      await user.click(screen.getByRole('button', { name: '刷新会话核对' }));
      await screen.findByText('其他登录 · 已撤销');
      expect(calls.filter((call) => call.method === 'delete')).toHaveLength(1);
    },
  );

  it('hides old session controls during an ordinary refresh', async () => {
    const { user, handlers, calls, base } = sessionsFixture();
    await screen.findByRole('button', { name: '撤销此登录' });
    let release!: (reply: Reply) => void;
    handlers.set(
      `get ${base}`,
      () =>
        new Promise<Reply>((resolve) => {
          release = resolve;
        }),
    );
    await user.click(screen.getByRole('button', { name: '刷新会话' }));
    await waitFor(() => expect(release).toBeTypeOf('function'));
    expect(screen.queryByRole('button', { name: '撤销此登录' })).toBeNull();
    await act(async () =>
      release(ok({ items: [sessionItem], total: 1, page: 1, page_size: 20 })),
    );
    await user.click(await screen.findByRole('button', { name: '撤销此登录' }));
    await screen.findByRole('button', { name: '确认撤销' });
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(0);
  });

  it('requires a new selection after a session snapshot refreshes', async () => {
    const { user, handlers, calls, base, application } = sessionsFixture();
    await user.click(await screen.findByRole('button', { name: '撤销此登录' }));
    await screen.findByRole('button', { name: '确认撤销' });
    let release!: (reply: Reply) => void;
    handlers.set(
      `get ${base}`,
      () =>
        new Promise<Reply>((resolve) => {
          release = resolve;
        }),
    );
    let refreshing!: Promise<void>;
    await act(async () => {
      refreshing = application.queries.invalidateQueries({
        queryKey: ['identity', 'sessions', id],
      });
    });
    await waitFor(() => expect(release).toBeTypeOf('function'));
    expect(screen.queryByRole('button', { name: '确认撤销' })).toBeNull();
    await act(async () => {
      release(
        ok({
          items: [
            { ...sessionItem, last_refreshed_at: '2026-10-08T01:00:00+00:00' },
          ],
          total: 1,
          page: 1,
          page_size: 20,
        }),
      );
      await refreshing;
    });
    await screen.findByRole('button', { name: '撤销此登录' });
    expect(screen.queryByRole('button', { name: '确认撤销' })).toBeNull();
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(0);
    await user.click(screen.getByRole('button', { name: '撤销此登录' }));
    await screen.findByRole('button', { name: '确认撤销' });
  });

  it('does not let a late current-session revocation cancel a replacement login', async () => {
    const { user, handlers, application, base, calls } = sessionsFixture(true);
    let release!: (reply: Reply) => void;
    handlers.set(
      `delete ${base}/${sid}`,
      () =>
        new Promise<Reply>((resolve) => {
          release = resolve;
        }),
    );
    await user.click(
      await screen.findByRole('button', { name: '撤销当前登录' }),
    );
    await user.click(screen.getByRole('button', { name: '确认撤销' }));
    await waitFor(() => expect(release).toBeTypeOf('function'));
    await act(async () => application.session.clear());
    await screen.findByRole('heading', { name: '登录工作空间' });
    await act(async () => {
      const login = application.session.login(
        'fresh.fixture',
        'fresh-password-fixture',
      );
      release(denied(503, 'AUTH_UNAVAILABLE'));
      await login;
    });
    await waitFor(() =>
      expect(application.session.store.getState().status).toBe('authenticated'),
    );
    expect(calls.filter((call) => call.method === 'delete')).toHaveLength(1);
  });

  it('never offers revoke for already-revoked entries', async () => {
    const { handlers, base } = sessionsFixture();
    handlers.set(`get ${base}`, () =>
      ok({
        items: [{ ...sessionItem, revoked_at: '2026-10-08T01:00:00+00:00' }],
        total: 1,
        page: 1,
        page_size: 20,
      }),
    );
    await screen.findByText('其他登录 · 已撤销');
    expect(screen.queryByRole('button', { name: '撤销此登录' })).toBeNull();
  });
  it('denies metadata outside managed session range without fetching sessions', async () => {
    const { handlers, calls } = sessionsFixture(false, true);
    handlers.set(`get /users/${memberId}`, () =>
      ok({ ...member, role_code: 'super_admin' }),
    );
    await screen.findByText('该用户不在会话可见范围内。');
    expect(
      calls.some((call) => call.url === `/users/${memberId}/sessions`),
    ).toBe(false);
  });
  it('rejects a foreign current-session marker rather than clearing actor credentials', async () => {
    const { application } = sessionsFixture(true, true);
    await screen.findByText('未能确认服务返回的结果，请重新登录核对。');
    expect(application.session.store.getState().status).toBe('authenticated');
    expect(screen.queryByRole('button', { name: '撤销当前登录' })).toBeNull();
  });
});

describe('user management interactions', () => {
  it.each([
    { page: 2, page_size: 20 },
    { page: 1, page_size: 10 },
  ])(
    'rejects user directory pagination outside the requested contract: %j',
    async (pagination) => {
      const { handlers, calls } = usersFixture();
      handlers.set('get /users', () =>
        ok({ items: [member], total: 21, ...pagination }),
      );
      await screen.findByText('未能确认服务返回的结果，请重新登录核对。');
      expect(screen.queryByRole('navigation', { name: '用户分页' })).toBeNull();
      expect(
        screen.queryByRole('link', { name: member.display_name }),
      ).toBeNull();
      expect(
        calls
          .filter((call) => call.url === '/users')
          .every((call) => call.method === 'get'),
      ).toBe(true);
    },
  );

  it.each(['users', 'audit'] as const)(
    'isolates %s page-two refresh and explicitly recovers after failure',
    async (kind) => {
      const value =
        kind === 'users'
          ? usersFixture()
          : fixture({ restored: true, path: '/audit', profile: auditProfile });
      const { handlers, calls, user } = value;
      const path = kind === 'users' ? '/users' : '/security/audit-events';
      const refresh = kind === 'users' ? '刷新列表' : '刷新审计';
      const pagination = kind === 'users' ? '用户分页' : '审计分页';
      const row =
        kind === 'users' ? member.display_name : 'token.issue · success';
      const reply = () =>
        ok({
          items: [kind === 'users' ? member : auditEvent],
          total: 21,
          page: Number(calls.at(-1)?.params?.page ?? 1),
          page_size: 20,
        });
      handlers.set(`get ${path}`, reply);
      await screen.findByText(row);
      await user.click(
        within(screen.getByRole('navigation', { name: pagination })).getByRole(
          'button',
          { name: '下一页' },
        ),
      );
      await screen.findByText(
        kind === 'users' ? '第2页 · 共21位用户' : '第2页 · 共21项',
      );
      let release!: (value: Reply) => void;
      handlers.set(
        `get ${path}`,
        () =>
          new Promise<Reply>((done) => {
            release = done;
          }),
      );
      await user.click(screen.getByRole('button', { name: refresh }));
      await waitFor(() => expect(release).toBeTypeOf('function'));
      expect(screen.queryByText(row)).toBeNull();
      expect(screen.queryByRole('navigation', { name: pagination })).toBeNull();
      expect(screen.getByRole('main').getAttribute('aria-busy')).toBe('true');
      expect(
        (screen.getByRole('button', { name: refresh }) as HTMLButtonElement)
          .disabled,
      ).toBe(true);
      await act(async () => release(denied(503, 'SERVICE_UNAVAILABLE')));
      await screen.findByRole('alert');
      expect(screen.queryByText(row)).toBeNull();
      handlers.set(`get ${path}`, reply);
      const attempts = calls.filter((call) => call.url === path).length;
      await user.click(screen.getByRole('button', { name: refresh }));
      await screen.findByText(row);
      expect(calls.filter((call) => call.url === path)).toHaveLength(
        attempts + 1,
      );
      expect(calls.at(-1)?.params).toEqual({ page: 2, page_size: 20 });
      expect(
        calls
          .filter((call) => call.url === path)
          .every((call) => call.method === 'get'),
      ).toBe(true);
    },
  );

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
    await waitFor(() => {
      expect(document.activeElement).toBe(screen.getByLabelText('账号'));
    });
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

describe('device identity boundaries', () => {
  const device = {
    ...member,
    principal_type: 'machine' as const,
    role_code: 'api_user' as const,
    must_change_password: false,
    device_managed: true,
  };
  it('requires explicit server binding metadata, rejects omission and non-booleans', () => {
    expect(userSchema.safeParse(member).success).toBe(true);
    const { device_managed: managed, ...missing } = member;
    expect(managed).toBe(false);
    expect(userSchema.safeParse(missing).success).toBe(false);
    expect(
      userSchema.safeParse({ ...member, device_managed: 'false' }).success,
    ).toBe(false);
  });
  it('hides generic lifecycle actions for a device without querying assignable roles', async () => {
    const { calls } = lifecycleFixture(lifecycleProfile, device);
    await screen.findByText(/设备专属主体；名称与启停/);
    expect(screen.queryByRole('button', { name: '调整角色' })).toBeNull();
    expect(screen.queryByRole('button', { name: '禁用用户' })).toBeNull();
    expect(screen.queryByRole('button', { name: '重置密码' })).toBeNull();
    expect(calls.some((call) => call.url === '/roles')).toBe(false);
  });
  it('preserves device token metadata reads but hides admin credential writes', async () => {
    const profile: Profile = {
      ...lifecycleProfile,
      actions: [
        ...lifecycleProfile.actions,
        'token.read',
        'token.issue',
        'token.revoke',
      ],
      ranges: {
        ...lifecycleProfile.ranges,
        'token.read': ['all'],
        'token.issue': ['all'],
        'token.revoke': ['all'],
      },
    };
    const { handlers, calls, base } = tokenFixture(
      profile,
      `/users/${memberId}/tokens`,
      memberId,
    );
    handlers.set(`get /users/${memberId}`, () => ok(device));
    await screen.findByText(/设备专属主体；凭据/);
    await screen.findByText(tokenMetadata.name + ' · 未撤销');
    expect(screen.queryByRole('button', { name: '签发 Token' })).toBeNull();
    expect(screen.queryByRole('button', { name: '撤销此 Token' })).toBeNull();
    expect(
      calls.some(
        (call) =>
          call.url?.startsWith(base) &&
          ['post', 'delete'].includes(call.method ?? ''),
      ),
    ).toBe(false);
    const root = { ...profile, role: 'super_admin' as const };
    expect(visibleTarget(root, device, 'token.issue')).toBe(false);
    const granted = {
      ...root,
      actions: [...root.actions, 'device.manage'],
      ranges: { ...root.ranges, 'device.manage': ['all' as const] },
    };
    expect(visibleTarget(granted, device, 'token.issue')).toBe(true);
    expect(visibleTarget(granted, device, 'user.role.update')).toBe(false);
    expect(
      visibleTarget(
        {
          ...granted,
          ranges: { ...granted.ranges, 'device.manage': ['self'] },
        },
        device,
        'token.revoke',
      ),
    ).toBe(false);
    expect(
      visibleTarget({ ...granted, role: 'admin' }, device, 'token.revoke'),
    ).toBe(false);
  });
});

it.each([
  { bound: false, declared: true, range: 'machine', visible: false },
  { bound: true, declared: false, range: 'machine', visible: false },
  { bound: true, declared: true, range: 'self', visible: false },
  { bound: true, declared: true, range: 'machine', visible: true },
])(
  'offers an unchecked heartbeat scope only for a bound target and exact delegation $bound/$declared/$range',
  async ({ bound, declared, range, visible }) => {
    const profile: Profile = {
      ...adminProfile,
      role: 'super_admin',
      actions: [
        ...adminProfile.actions,
        'token.read',
        'token.issue',
        'device.read',
        'device.manage',
        'data.submit',
        ...(declared ? ['device.heartbeat'] : []),
      ],
      ranges: {
        ...adminProfile.ranges,
        'user.read': ['all'],
        'token.read': ['all'],
        'token.issue': ['machine'],
        'device.read': ['all'],
        'device.manage': ['all'],
        'data.submit': ['self'],
        'device.heartbeat': [range as 'machine' | 'self'],
      },
    };
    const { handlers, user, calls } = tokenFixture(
      profile,
      `/users/${memberId}/tokens`,
      memberId,
    );
    handlers.set(`get /users/${memberId}`, () =>
      ok({
        ...member,
        principal_type: 'machine',
        role_code: 'api_user',
        must_change_password: false,
        device_managed: bound,
      }),
    );
    await user.click(await screen.findByRole('button', { name: '签发 Token' }));
    const choice = screen.queryByLabelText('上报此设备心跳（仅观测）');
    expect(Boolean(choice)).toBe(visible);
    if (choice) {
      expect((choice as HTMLInputElement).checked).toBe(false);
      await user.click(choice);
      expect(
        (screen.getByLabelText('提交自身数据') as HTMLInputElement).checked,
      ).toBe(false);
    }
    expect(
      calls.some(
        (c) => c.method === 'post' && c.url === `/users/${memberId}/tokens`,
      ),
    ).toBe(false);
  },
);

it.each([
  { bound: false, declared: true, correct: true, visible: false },
  { bound: true, declared: false, correct: true, visible: false },
  { bound: true, declared: true, correct: false, visible: false },
  { bound: true, declared: true, correct: true, visible: true },
])(
  'keeps task grants bound, explicit, scoped and unchecked $bound/$declared/$correct',
  async ({ bound, declared, correct, visible }) => {
    const grants = [
      'task.read',
      'task.payload.read',
      'task.pull',
      'task.execute',
    ];
    const p: Profile = {
      ...adminProfile,
      role: 'super_admin',
      actions: [
        ...adminProfile.actions,
        'token.read',
        'token.issue',
        'device.read',
        'device.manage',
        ...(declared ? grants : []),
      ],
      ranges: {
        ...adminProfile.ranges,
        'user.read': ['all'],
        'token.read': ['all'],
        'token.issue': ['machine'],
        'device.read': ['all'],
        'device.manage': ['all'],
        'task.read': [correct ? 'all' : 'self'],
        'task.payload.read': [correct ? 'all' : 'self'],
        'task.pull': [correct ? 'machine' : 'self'],
        'task.execute': [correct ? 'machine' : 'self'],
      },
    };
    const { handlers, user, calls } = tokenFixture(
      p,
      `/users/${memberId}/tokens`,
      memberId,
    );
    handlers.set(`get /users/${memberId}`, () =>
      ok({
        ...member,
        principal_type: 'machine',
        role_code: 'api_user',
        must_change_password: false,
        device_managed: bound,
      }),
    );
    await user.click(await screen.findByRole('button', { name: '签发 Token' }));
    for (const label of [
      '核对此设备的任务',
      '读取此设备任务原文（敏感内容）',
      '拉取指定给此设备的任务',
      '确认任务开始与回报结果',
    ]) {
      const choice = screen.queryByLabelText(label);
      expect(Boolean(choice)).toBe(visible);
      if (choice) expect((choice as HTMLInputElement).checked).toBe(false);
    }
    if (visible) {
      await user.click(screen.getByLabelText('拉取指定给此设备的任务'));
      expect(
        (
          screen.getByLabelText(
            '读取此设备任务原文（敏感内容）',
          ) as HTMLInputElement
        ).checked,
      ).toBe(false);
    }
    expect(
      calls.some(
        (c) => c.method === 'post' && c.url === `/users/${memberId}/tokens`,
      ),
    ).toBe(false);
  },
);
