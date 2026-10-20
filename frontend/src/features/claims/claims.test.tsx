// @vitest-environment jsdom
import { StrictMode } from 'react';
import { MemoryRouter, useNavigate } from 'react-router';
import { act, cleanup, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, describe, expect, it, vi } from 'vitest';
import {
  AxiosHeaders,
  CanceledError,
  type AxiosAdapter,
  type InternalAxiosRequestConfig,
} from 'axios';
import { App } from '@/app/app';
import {
  createApplicationSession,
  type ApplicationSession,
} from '@/app/session';
import { createApiClient } from '@/lib/http';
import type { Profile } from '@/features/auth/profile';

const id = '00000000-0000-4000-8000-000000000001';
const rid = '00000000-0000-4000-8000-000000000002';
const tid = '00000000-0000-4000-8000-000000000003';
const other = '00000000-0000-4000-8000-000000000004';
const created = '2026-10-16T00:00:00Z';
const profile: Profile = {
  id,
  principal_type: 'human',
  role: 'user',
  must_change_password: false,
  actions: [
    'profile.read',
    'data.claim',
    'data.claim.read',
    'data.claim.payload.read',
  ],
  ranges: {
    'profile.read': ['self'],
    'data.claim': ['self'],
    'data.claim.read': ['self'],
    'data.claim.payload.read': ['self'],
  },
};
const admin: Profile = {
  ...profile,
  role: 'super_admin',
  actions: [...profile.actions, 'data.publish.manage', 'data.payload.read'],
  ranges: {
    ...profile.ranges,
    'data.publish.manage': ['all'],
    'data.payload.read': ['all'],
  },
};
const claim = {
  id: rid,
  request_id: rid,
  type_id: tid,
  record_id: other,
  outcome: 'allocated',
  created_at: created,
};
const publication = {
  record_id: rid,
  type_id: tid,
  status: 'published',
  revision: 1,
  created_at: created,
  updated_at: created,
};
type Reply = { status: number; data: unknown };
const ok = (data: unknown): Reply => ({ status: 200, data });
const fail = (status: number, error_code: string): Reply => ({
  status,
  data: { error_code },
});
const page = (items: unknown[]) => ({
  items,
  total: items.length,
  page: 1,
  page_size: 20,
});
const apps: ApplicationSession[] = [];
beforeAll(async () => {
  await Promise.all([
    import('./claims-page'),
    import('./claim-page'),
    import('./publication-page'),
    import('./publications-page'),
    import('@/features/identity/tokens-page'),
  ]);
});
afterEach(() => {
  cleanup();
  vi.restoreAllMocks();
  for (const app of apps.splice(0)) {
    app.session.clear();
    app.queries.clear();
  }
});
function Navigation() {
  const navigate = useNavigate();
  return (
    <button onClick={() => navigate(`/claims/${other}`)}>测试切换领取</button>
  );
}
function fixture(path = '/claims', authority = profile) {
  const calls: InternalAxiosRequestConfig[] = [];
  const handlers = new Map<
    string,
    (config: InternalAxiosRequestConfig) => Reply | Promise<Reply>
  >();
  const adapter: AxiosAdapter = async (config) => {
    calls.push(config);
    const handler = handlers.get(`${config.method} ${config.url}`);
    let result: Reply;
    if (handler) result = await handler(config);
    else if (config.url === '/auth/context')
      result = ok({ csrf_token: 'synthetic-csrf', expires_in: 300 });
    else if (config.url === '/auth/refresh')
      result = ok({
        access_token: 'synthetic-jwt',
        token_type: 'Bearer',
        expires_in: 600,
        must_change_password: false,
      });
    else if (config.url === '/me') result = ok(authority);
    else if (config.url === '/data-claims') result = ok(page([]));
    else if (config.url === `/data-claims/${rid}`) result = ok(claim);
    else if (config.url === `/data-claims/${other}`)
      result = ok({ ...claim, id: other });
    else if (config.url === '/data-publications')
      result = ok(page([publication]));
    else if (config.url === `/data-publications/${rid}`)
      result = ok(publication);
    else result = ok({});
    return {
      status: result.status,
      statusText: '',
      headers: new AxiosHeaders(),
      config,
      data: { code: result.status, message: 'synthetic', data: result.data },
    };
  };
  const application = createApplicationSession(createApiClient(adapter), {
    run: (_signal, operation) => operation(),
  });
  apps.push(application);
  render(
    <StrictMode>
      <MemoryRouter initialEntries={[path]}>
        <App application={application} />
        <Navigation />
      </MemoryRouter>
    </StrictMode>,
  );
  return { calls, handlers, application, user: userEvent.setup() };
}
function noSecrets(application: ApplicationSession) {
  expect(
    JSON.stringify(
      application.queries
        .getQueryCache()
        .getAll()
        .map((v) => v.state.data),
    ),
  ).not.toContain('synthetic-claim-secret');
  expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
  expect(JSON.stringify({ ...localStorage, ...sessionStorage })).not.toContain(
    'synthetic-claim-secret',
  );
}
describe('permanent claim workspace', () => {
  it.each(['page', 'size', 'request', 'type', 'count'] as const)(
    'keeps an unknown claim frozen after recovery %s mismatch, then accepts its original terminal result',
    async (fault) => {
      const { calls, handlers, user } = fixture();
      handlers.set('post /data-claims', () => fail(503, 'DATA_UNAVAILABLE'));
      await user.type(await screen.findByLabelText('领取类型编号'), tid);
      const request = (
        screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement
      ).value;
      await user.click(screen.getByRole('button', { name: '确认领取一条' }));
      await screen.findByRole('button', { name: '核对领取结果' });
      handlers.set('get /data-claims', () =>
        ok({
          items: [
            {
              ...claim,
              request_id: fault === 'request' ? other : request,
              type_id: fault === 'type' ? other : tid,
            },
          ],
          page: fault === 'page' ? 2 : 1,
          page_size: fault === 'size' ? 1 : 20,
          total: fault === 'count' ? 2 : 1,
        }),
      );
      await user.click(screen.getByRole('button', { name: '核对领取结果' }));
      await screen.findByText(
        '未能确认返回结果，请核对操作，不要直接重复写入。',
      );
      expect(screen.queryByText('已永久分配一条数据。')).toBeNull();
      expect(
        screen.queryByRole('button', { name: '开始新的领取请求' }),
      ).toBeNull();
      expect(screen.queryByRole('button', { name: '确认领取一条' })).toBeNull();
      expect(
        (
          screen.getByLabelText(
            '领取编号（请保留用于核对）',
          ) as HTMLInputElement
        ).value,
      ).toBe(request);
      expect(
        calls.filter((c) => c.method === 'get' && c.params?.request_id)[0]
          ?.params,
      ).toEqual({ request_id: request, page: 1, page_size: 20 });
      handlers.set('get /data-claims', () =>
        ok(
          page([
            {
              ...claim,
              request_id: request,
              outcome: 'no_candidate',
              record_id: null,
            },
          ]),
        ),
      );
      await user.click(screen.getByRole('button', { name: '核对领取结果' }));
      await screen.findByText('本次未分配，结果已固定；不代表全局没有数据。');
      expect(
        calls.filter((c) => c.method === 'post' && c.url === '/data-claims'),
      ).toHaveLength(1);
      expect(calls.some((c) => c.url?.endsWith('/payload'))).toBe(false);
    },
  );
  it('keeps a cancelled claim unknown until its original request is read', async () => {
    const { calls, handlers, user } = fixture();
    handlers.set('post /data-claims', () => {
      throw new CanceledError('synthetic interrupted claim');
    });
    await user.type(await screen.findByLabelText('领取类型编号'), tid);
    const request = (
      screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement
    ).value;
    await user.click(screen.getByRole('button', { name: '确认领取一条' }));
    await screen.findByRole('button', { name: '核对领取结果' });
    expect(
      screen.getByText(
        '领取请求已中断，结果尚未确认。请保留原编号，只读核对。',
      ),
    ).toBeTruthy();
    expect(
      screen.queryByRole('button', { name: '开始新的领取请求' }),
    ).toBeNull();
    expect(
      (screen.getByLabelText('领取类型编号') as HTMLInputElement).disabled,
    ).toBe(true);
    await user.click(screen.getByRole('button', { name: '核对领取结果' }));
    await screen.findByText(
      '暂未查到终态；原请求仍可能提交。请稍后再次核对，不能据此重新领取。',
    );
    expect(
      (screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement)
        .value,
    ).toBe(request);
    expect(
      calls.filter((c) => c.method === 'post' && c.url === '/data-claims'),
    ).toHaveLength(1);
    expect(calls.some((c) => c.url?.endsWith('/payload'))).toBe(false);
  });
  it('does not grant recovery read permission to a cancelled claim-only account', async () => {
    const { calls, handlers, user } = fixture('/claims', {
      ...profile,
      actions: ['profile.read', 'data.claim'],
    });
    handlers.set('post /data-claims', () => {
      throw new CanceledError('synthetic cancelled claim');
    });
    await user.type(await screen.findByLabelText('领取类型编号'), tid);
    await user.click(screen.getByRole('button', { name: '确认领取一条' }));
    await screen.findByText(
      '请保留编号；需要本账号的领取记录查询权限才能核对。',
    );
    expect(screen.queryByRole('button', { name: '核对领取结果' })).toBeNull();
    expect(screen.queryByRole('button', { name: '确认领取一条' })).toBeNull();
    expect(
      screen.queryByRole('button', { name: '开始新的领取请求' }),
    ).toBeNull();
    expect(
      calls.some(
        (c) => c.method === 'get' && c.url?.startsWith('/data-claims'),
      ),
    ).toBe(false);
    expect(
      calls.filter((c) => c.method === 'post' && c.url === '/data-claims'),
    ).toHaveLength(1);
  });
  it.each([
    {
      path: '/claims',
      api: '/data-claims',
      authority: profile,
      item: claim,
      label: '领取记录',
      refresh: '刷新领取记录',
    },
    {
      path: '/publications',
      api: '/data-publications',
      authority: admin,
      item: publication,
      label: '发布记录',
      refresh: '刷新发布记录',
    },
  ])(
    'distinguishes an empty $path page from zero matches without changing requests',
    async ({ path, api, authority, item, label, refresh }) => {
      const { calls, handlers, user } = fixture(path, authority);
      handlers.set(`get ${api}`, (c) =>
        ok({
          items: c.params.page === 1 ? [item] : [],
          total: 21,
          page: c.params.page,
          page_size: 20,
        }),
      );
      await screen.findByText('第1页 · 共21项');
      const initialReads = calls.filter((c) => c.url === api).length;
      await user.click(screen.getByRole('button', { name: '下一页' }));
      await screen.findByText(`当前页没有${label}，请翻页或刷新列表核对。`);
      expect(screen.queryByText(`当前条件下没有${label}。`)).toBeNull();
      expect(screen.getByText('第2页 · 共21项')).toBeTruthy();
      const reads = () => calls.filter((c) => c.url === api);
      expect(reads()).toHaveLength(initialReads + 1);
      await user.click(screen.getByRole('button', { name: refresh }));
      await screen.findByText(`当前页没有${label}，请翻页或刷新列表核对。`);
      expect(reads()).toHaveLength(initialReads + 2);
      expect(reads().at(-1)?.params).toEqual({ page: 2, page_size: 20 });
      handlers.set(`get ${api}`, (c) =>
        ok({ items: [], total: 0, page: c.params.page, page_size: 20 }),
      );
      await user.click(screen.getByRole('button', { name: '上一页' }));
      await screen.findByText(`当前条件下没有${label}。`);
      expect(
        screen.queryByText(`当前页没有${label}，请翻页或刷新列表核对。`),
      ).toBeNull();
      expect(screen.getByText('第1页 · 共0项')).toBeTruthy();
      expect(
        calls.some((c) => c.method !== 'get' && !c.url?.startsWith('/auth/')),
      ).toBe(false);
    },
  );
  it('selects a catalogue type without claiming and freezes selection after an unknown result', async () => {
    const { handlers, user, calls } = fixture('/claims', {
      ...profile,
      actions: [...profile.actions, 'data.type.read'],
      ranges: { ...profile.ranges, 'data.type.read': ['all'] },
    });
    await screen.findByLabelText('领取类型编号');
    const requestId = (
      screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement
    ).value;
    handlers.set('get /data-types', () =>
      ok(
        page([
          {
            id: tid,
            code: 'fixture_type',
            name: 'Fixture type',
            status: 'paused',
            revision: 2,
            created_at: created,
            updated_at: created,
            frozen_at: created,
            definition: {
              mode: 'content',
              scope: 'owner',
              canonical_version: 'jcs-1',
              pointers: [],
              fields: [],
              projections: [],
            },
          },
        ]),
      ),
    );
    expect(calls.some((v) => v.url === '/data-types')).toBe(false);
    await user.click(screen.getByRole('button', { name: '从目录选择类型' }));
    await user.click(
      await screen.findByRole('button', {
        name: '选择：Fixture type · fixture_type · 已暂停',
      }),
    );
    expect(
      (screen.getByLabelText('领取类型编号') as HTMLInputElement).value,
    ).toBe(tid);
    expect(
      (screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement)
        .value,
    ).toBe(requestId);
    expect(
      calls.some((v) => v.url === '/data-claims' && v.method === 'post'),
    ).toBe(false);
    handlers.set('post /data-claims', () => fail(503, 'DATA_UNAVAILABLE'));
    await user.click(screen.getByRole('button', { name: '确认领取一条' }));
    await screen.findByRole('button', { name: '核对领取结果' });
    expect(screen.queryByRole('button', { name: '从目录选择类型' })).toBeNull();
    expect(
      (screen.getByLabelText('领取类型编号') as HTMLInputElement).disabled,
    ).toBe(true);
    expect(
      (screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement)
        .value,
    ).toBe(requestId);
    const post = calls.filter(
      (v) => v.url === '/data-claims' && v.method === 'post',
    );
    expect(post).toHaveLength(1);
    expect(JSON.parse(post[0]?.data)).toEqual({
      type_id: tid,
      request_id: requestId,
    });
  });

  it('retains manual claim entry without requesting an unauthorized catalogue', async () => {
    const { calls } = fixture();
    await screen.findByLabelText('领取类型编号');
    expect(screen.queryByRole('button', { name: '从目录选择类型' })).toBeNull();
    expect(calls.some((v) => v.url === '/data-types')).toBe(false);
  });

  it.each([
    {
      path: '/claims',
      api: '/data-statistics/claims',
      authority: profile,
      scope: 'self',
      counts: { total: 2, allocated: 1, no_candidate: 1 },
    },
    {
      path: '/publications',
      api: '/data-statistics/publications',
      authority: admin,
      scope: 'all',
      counts: { total: 2, published: 1, withdrawn: 1 },
    },
  ])(
    'validates outcome totals for the $path overview without writes',
    async ({ path, api, authority, scope, counts }) => {
      const { calls, handlers, user } = fixture(path, authority);
      await screen.findByText('尚未查询统计。');
      expect(calls.some((v) => v.url === api)).toBe(false);
      handlers.set(`get ${api}`, (config) =>
        ok({
          scope,
          created_from: config.params.created_from,
          created_to: config.params.created_to,
          as_of: created,
          counts,
        }),
      );
      await user.click(screen.getByRole('button', { name: '查询统计' }));
      await screen.findByLabelText('统计结果');
      expect(screen.getByLabelText('统计结果').textContent).toContain('合计2');
      handlers.set(`get ${api}`, (config) =>
        ok({
          scope,
          created_from: config.params.created_from,
          created_to: config.params.created_to,
          as_of: created,
          counts: { ...counts, total: 3 },
        }),
      );
      await user.click(screen.getByRole('button', { name: '查询统计' }));
      await screen.findByRole('alert');
      expect(screen.queryByLabelText('统计结果')).toBeNull();
      expect(
        calls.some((v) => v.method !== 'get' && !v.url?.startsWith('/auth/')),
      ).toBe(false);
    },
  );
  it.each([
    {
      path: '/claims',
      api: '/data-claims',
      authority: profile,
      item: claim,
      input: '筛选领取类型编号',
      query: '查询自身领取记录',
      reset: '重置领取筛选',
      unit: '领取请求',
    },
    {
      path: '/publications',
      api: '/data-publications',
      authority: admin,
      item: publication,
      input: '筛选发布类型编号',
      query: '查询发布记录',
      reset: '重置发布筛选',
      unit: '发布记录',
    },
  ])(
    'resets $path filters and page without changing permanent facts',
    async ({ path, api, authority, item, input, query, reset, unit }) => {
      const { calls, handlers, user } = fixture(path, authority);
      handlers.set(`get ${api}`, (config) =>
        ok({
          items: [item],
          total: config.params.type_id ? 21 : 45,
          page: config.params.page,
          page_size: 20,
        }),
      );
      await screen.findByText(new RegExp(`当前筛选匹配45项${unit}`));
      await user.click(screen.getByRole('button', { name: '下一页' }));
      await screen.findByText('第2页 · 共45项');
      await user.type(screen.getByLabelText(input), tid);
      expect(screen.getByText('已应用筛选：无附加条件。')).toBeTruthy();
      await user.click(screen.getByRole('button', { name: query }));
      await screen.findByText(new RegExp(`当前筛选匹配21项${unit}`));
      expect(screen.getByText('第1页 · 共21项')).toBeTruthy();
      expect(screen.getByText(`已应用类型编号：${tid}`)).toBeTruthy();
      await user.click(screen.getByRole('button', { name: reset }));
      await screen.findByText(new RegExp(`当前筛选匹配45项${unit}`));
      expect((screen.getByLabelText(input) as HTMLInputElement).value).toBe('');
      expect(screen.getByText('已应用筛选：无附加条件。')).toBeTruthy();
      expect(screen.getByText('第1页 · 共45项')).toBeTruthy();
      expect(calls.filter((v) => v.url === api).at(-1)?.params).toEqual({
        page: 1,
        page_size: 20,
      });
      expect(
        calls.some((v) => v.method !== 'get' && !v.url?.startsWith('/auth/')),
      ).toBe(false);
    },
  );
  it('offers three independent claim scopes unchecked when currently authorized', async () => {
    const p = {
      ...profile,
      actions: [...profile.actions, 'token.read', 'token.issue'],
      ranges: {
        ...profile.ranges,
        'token.read': ['self' as const],
        'token.issue': ['self' as const],
      },
    };
    const { handlers, user } = fixture('/tokens', p);
    handlers.set(`get /users/${id}/tokens`, () => ok(page([])));
    await screen.findByRole('button', { name: '签发 Token' });
    await user.click(screen.getByRole('button', { name: '签发 Token' }));
    for (const label of [
      '领取一条数据（永久归属自身）',
      '查询自身领取记录与核对结果',
      '读取自身领取原文（敏感内容）',
    ]) {
      expect(
        (screen.getByRole('checkbox', { name: label }) as HTMLInputElement)
          .checked,
      ).toBe(false);
    }
    await user.click(
      screen.getByRole('checkbox', { name: '领取一条数据（永久归属自身）' }),
    );
    expect(
      (
        screen.getByRole('checkbox', {
          name: '读取自身领取原文（敏感内容）',
        }) as HTMLInputElement
      ).checked,
    ).toBe(false);
    expect(
      (
        screen.getByRole('checkbox', {
          name: '查询自身领取记录与核对结果',
        }) as HTMLInputElement
      ).checked,
    ).toBe(false);
  });
  it('does not offer claim scopes from an action with the wrong range', async () => {
    const p = {
      ...profile,
      actions: ['profile.read', 'token.read', 'token.issue', 'data.claim'],
      ranges: {
        ...profile.ranges,
        'token.read': ['self' as const],
        'token.issue': ['self' as const],
        'data.claim': ['all' as const],
      },
    };
    const { handlers, user } = fixture('/tokens', p);
    handlers.set(`get /users/${id}/tokens`, () => ok(page([])));
    await screen.findByRole('button', { name: '签发 Token' });
    await user.click(screen.getByRole('button', { name: '签发 Token' }));
    expect(screen.queryByRole('checkbox', { name: /领取/ })).toBeNull();
  });
  it('hides disabled feature navigation and denies direct claim/publication requests', async () => {
    const { calls } = fixture('/claims', {
      ...profile,
      actions: ['profile.read'],
    });
    await screen.findByText('当前账号没有领取相关权限。');
    expect(screen.queryByRole('link', { name: '我的领取' })).toBeNull();
    expect(screen.queryByRole('link', { name: '发布管理' })).toBeNull();
    expect(calls.some((v) => v.url?.startsWith('/data-claims'))).toBe(false);
  });
  it('does not give administrators publication access without super administrator role', async () => {
    const { calls } = fixture(`/publications/${rid}`, {
      ...admin,
      role: 'admin',
    });
    await screen.findByText('无效数据记录编号或没有发布管理权限。');
    expect(calls.some((v) => v.url?.startsWith('/data-publications'))).toBe(
      false,
    );
  });
  it('never loads originals on list or allocation, and creates another key only on explicit action', async () => {
    const { calls, handlers, user } = fixture();
    handlers.set('post /data-claims', (config) =>
      ok({ ...claim, ...JSON.parse(String(config.data)) }),
    );
    await screen.findByLabelText('领取类型编号');
    const request = (
      screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement
    ).value;
    await user.type(screen.getByLabelText('领取类型编号'), tid);
    await user.click(screen.getByRole('button', { name: '确认领取一条' }));
    await screen.findByText('已永久分配一条数据。');
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-claims'),
    ).toHaveLength(1);
    expect(
      (screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement)
        .value,
    ).toBe(request);
    expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(false);
    await user.click(screen.getByRole('button', { name: '开始新的领取请求' }));
    expect(
      (screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement)
        .value,
    ).not.toBe(request);
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-claims'),
    ).toHaveLength(1);
  });
  it('keeps no-candidate as terminal and never polls or automatically allocates again', async () => {
    const { calls, handlers, user } = fixture();
    handlers.set('post /data-claims', (config) =>
      ok({
        ...claim,
        ...JSON.parse(String(config.data)),
        outcome: 'no_candidate',
        record_id: null,
      }),
    );
    await screen.findByLabelText('领取类型编号');
    await user.type(screen.getByLabelText('领取类型编号'), tid);
    await user.click(screen.getByRole('button', { name: '确认领取一条' }));
    await screen.findByText('本次未分配，结果已固定；不代表全局没有数据。');
    expect(screen.queryByRole('button', { name: '确认领取一条' })).toBeNull();
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-claims'),
    ).toHaveLength(1);
  });
  it('freezes an uncertain request, treats empty lookup as inconclusive, then recovers only its original key', async () => {
    const { calls, handlers, user } = fixture();
    handlers.set('post /data-claims', () => fail(503, 'DATA_UNAVAILABLE'));
    await screen.findByLabelText('领取类型编号');
    await user.type(screen.getByLabelText('领取类型编号'), tid);
    const request = (
      screen.getByLabelText('领取编号（请保留用于核对）') as HTMLInputElement
    ).value;
    await user.click(screen.getByRole('button', { name: '确认领取一条' }));
    await screen.findByRole('button', { name: '核对领取结果' });
    expect(
      (screen.getByLabelText('领取类型编号') as HTMLInputElement).disabled,
    ).toBe(true);
    expect(
      screen.queryByRole('button', { name: '开始新的领取请求' }),
    ).toBeNull();
    await user.click(screen.getByRole('button', { name: '核对领取结果' }));
    await screen.findByText(
      '暂未查到终态；原请求仍可能提交。请稍后再次核对，不能据此重新领取。',
    );
    handlers.set('get /data-claims', () =>
      ok(page([{ ...claim, request_id: request }])),
    );
    await user.click(screen.getByRole('button', { name: '核对领取结果' }));
    await screen.findByText('已永久分配一条数据。');
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-claims'),
    ).toHaveLength(1);
    expect(
      calls
        .filter((v) => v.params?.request_id)
        .every((v) => v.params.request_id === request),
    ).toBe(true);
  });
  it('does not query metadata or permit raw access from another permission', async () => {
    const { calls } = fixture(`/claims/${rid}`, {
      ...profile,
      actions: ['profile.read', 'data.claim.read'],
    });
    await screen.findByText(`领取编号：${rid}`);
    expect(screen.queryByRole('button', { name: '查看领取原文' })).toBeNull();
    expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(false);
  });
  it('supports independently authorized raw access without requesting metadata, and clears it on hiding', async () => {
    const { calls, handlers, user, application } = fixture(`/claims/${rid}`, {
      ...profile,
      actions: ['profile.read', 'data.claim.payload.read'],
    });
    handlers.set(`get /data-claims/${rid}/payload`, () =>
      ok({ password: 'synthetic-claim-secret' }),
    );
    await screen.findByRole('button', { name: '查看领取原文' });
    expect(calls.some((v) => v.url === `/data-claims/${rid}`)).toBe(false);
    expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(false);
    await user.click(screen.getByRole('button', { name: '查看领取原文' }));
    await screen.findByLabelText('领取原文');
    noSecrets(application);
    await user.click(
      screen.getByRole('button', { name: '隐藏并清除领取原文' }),
    );
    expect(document.body.textContent).not.toContain('synthetic-claim-secret');
    noSecrets(application);
  });
  it('clears a displayed original on tab hiding and requires another explicit read', async () => {
    const { handlers, calls, user } = fixture(`/claims/${rid}`);
    handlers.set(`get /data-claims/${rid}/payload`, () =>
      ok({ password: 'synthetic-claim-secret' }),
    );
    await screen.findByRole('button', { name: '查看领取原文' });
    await user.click(screen.getByRole('button', { name: '查看领取原文' }));
    await screen.findByLabelText('领取原文');
    const visibility = vi
      .spyOn(document, 'visibilityState', 'get')
      .mockReturnValue('hidden');
    act(() => document.dispatchEvent(new Event('visibilitychange')));
    expect(screen.queryByLabelText('领取原文')).toBeNull();
    visibility.mockReturnValue('visible');
    act(() => document.dispatchEvent(new Event('visibilitychange')));
    expect(calls.filter((v) => v.url?.endsWith('/payload'))).toHaveLength(1);
  });
  it('does not backfill a late original after clearing a pending read', async () => {
    const { calls, handlers, user, application } = fixture(`/claims/${rid}`);
    let release!: (value: Reply) => void;
    handlers.set(
      `get /data-claims/${rid}/payload`,
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    await screen.findByRole('button', { name: '查看领取原文' });
    await user.click(screen.getByRole('button', { name: '查看领取原文' }));
    await waitFor(() =>
      expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(true),
    );
    await user.click(
      screen.getByRole('button', { name: '隐藏并清除领取原文' }),
    );
    await act(async () => {
      release(ok({ password: 'synthetic-claim-secret' }));
    });
    expect(document.body.textContent).not.toContain('synthetic-claim-secret');
    noSecrets(application);
  });
  it('discards a pending original when navigating to another claim', async () => {
    const { calls, handlers, user, application } = fixture(`/claims/${rid}`);
    let release!: (value: Reply) => void;
    handlers.set(
      `get /data-claims/${rid}/payload`,
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    await screen.findByRole('button', { name: '查看领取原文' });
    await user.click(screen.getByRole('button', { name: '查看领取原文' }));
    await waitFor(() =>
      expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(true),
    );
    await user.click(screen.getByRole('button', { name: '测试切换领取' }));
    await screen.findByText(`领取记录编号：${other}`);
    await act(async () => {
      release(ok({ password: 'synthetic-claim-secret' }));
    });
    expect(document.body.textContent).not.toContain('synthetic-claim-secret');
    noSecrets(application);
  });
  it('clears originals and metadata after an observed permission change', async () => {
    const { handlers, user, application } = fixture(`/claims/${rid}`);
    handlers.set(`get /data-claims/${rid}/payload`, () =>
      ok({ password: 'synthetic-claim-secret' }),
    );
    await screen.findByRole('button', { name: '查看领取原文' });
    await user.click(screen.getByRole('button', { name: '查看领取原文' }));
    await screen.findByLabelText('领取原文');
    handlers.set('get /me', () =>
      ok({ ...profile, actions: ['profile.read'] }),
    );
    await user.click(screen.getByRole('button', { name: '更新权限' }));
    await screen.findByText('无效领取记录编号或没有领取查看权限。');
    expect(document.body.textContent).not.toContain('synthetic-claim-secret');
    noSecrets(application);
    await waitFor(() =>
      expect(
        application.queries
          .getQueryCache()
          .getAll()
          .some((v) => v.queryKey[2] === 'claim' && v.state.data),
      ).toBe(false),
    );
  });
  it('does not offer originals for a terminal no-candidate result', async () => {
    const { handlers, calls } = fixture(`/claims/${rid}`);
    handlers.set(`get /data-claims/${rid}`, () =>
      ok({ ...claim, outcome: 'no_candidate', record_id: null }),
    );
    await screen.findByText('本次未分配，结果永久保留；不代表全局没有数据。');
    expect(screen.queryByRole('button', { name: '查看领取原文' })).toBeNull();
    expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(false);
  });
  it('does not offer a super administrator a foreign claim after backend 404', async () => {
    const { handlers, calls } = fixture(`/claims/${rid}`, admin);
    handlers.set(`get /data-claims/${rid}`, () =>
      fail(404, 'RESOURCE_NOT_FOUND'),
    );
    await screen.findByRole('alert');
    expect(screen.queryByRole('button', { name: '查看领取原文' })).toBeNull();
    expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(false);
  });
});
describe('explicit publication workspace', () => {
  it('hides the old publication confirmation during refresh and requires confirmation of the new state', async () => {
    const { calls, handlers, user } = fixture(`/publications/${rid}`, admin);
    await screen.findByText('已发布 · 版本 1');
    await user.click(screen.getByRole('checkbox'));
    let finish!: (reply: Reply) => void;
    handlers.set(
      `get /data-publications/${rid}`,
      () =>
        new Promise<Reply>((resolve) => {
          finish = resolve;
        }),
    );
    await user.click(screen.getByRole('button', { name: '读取当前发布状态' }));
    await waitFor(() => expect(finish).toBeTypeOf('function'));
    expect(screen.queryByText('已发布 · 版本 1')).toBeNull();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.queryByRole('button', { name: '确认撤回' })).toBeNull();
    expect(screen.getByText('正在读取发布设置…')).toBeTruthy();
    await act(async () =>
      finish(ok({ ...publication, revision: 2, status: 'withdrawn' })),
    );
    await screen.findByText('已撤回 · 版本 2');
    expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(
      false,
    );
    expect(
      (screen.getByRole('button', { name: '确认发布' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    expect(calls.some((c) => c.method === 'put')).toBe(false);
    expect(calls.some((c) => c.url?.endsWith('/payload'))).toBe(false);
  });
  it('requires confirmation and uses the read revision without loading plaintext', async () => {
    const { calls, handlers, user } = fixture(`/publications/${rid}`, admin);
    handlers.set(`get /data-publications/${rid}`, () =>
      fail(404, 'RESOURCE_NOT_FOUND'),
    );
    handlers.set(`put /data-publications/${rid}`, () => {
      handlers.set(`get /data-publications/${rid}`, () => ok(publication));
      return { status: 201, data: publication };
    });
    await screen.findByText('尚无发布记录（首次发布使用版本0）。');
    expect(
      (screen.getByRole('button', { name: '确认发布' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    await user.click(screen.getByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: '确认发布' }));
    await screen.findByText('已明确发布，可供永久领取。');
    const writes = calls.filter((v) => v.method === 'put');
    expect(writes).toHaveLength(1);
    expect(JSON.parse(String(writes[0]!.data))).toEqual({
      expected_revision: 0,
      status: 'published',
    });
    expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(false);
  });
  it('blocks stale writes until an explicit fresh read and confirmation', async () => {
    const { handlers, calls, user } = fixture(`/publications/${rid}`, admin);
    handlers.set(`put /data-publications/${rid}`, () =>
      fail(409, 'DATA_PUBLICATION_CONFLICT'),
    );
    await screen.findByText('已发布 · 版本 1');
    await user.click(screen.getByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: '确认撤回' }));
    await screen.findByText('发布版本已变化，请先读取当前状态，再确认操作。');
    expect((screen.getByRole('checkbox') as HTMLInputElement).disabled).toBe(
      true,
    );
    handlers.set(`get /data-publications/${rid}`, () =>
      ok({ ...publication, revision: 2 }),
    );
    await user.click(screen.getByRole('button', { name: '读取当前发布状态' }));
    await screen.findByText('已发布 · 版本 2');
    expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(
      false,
    );
    expect(calls.filter((v) => v.method === 'put')).toHaveLength(1);
  });
  it('freezes unknown publication until a higher revision proves old write cannot apply later', async () => {
    const { handlers, calls, user } = fixture(`/publications/${rid}`, admin);
    handlers.set(`put /data-publications/${rid}`, () =>
      fail(503, 'DATA_UNAVAILABLE'),
    );
    await screen.findByText('已发布 · 版本 1');
    await user.click(screen.getByRole('checkbox'));
    await user.click(screen.getByRole('button', { name: '确认撤回' }));
    await screen.findByRole('button', { name: '核对发布结果' });
    const oldMessage = screen.getByRole('alert').textContent!;
    let finish!: (reply: Reply) => void;
    handlers.set(
      `get /data-publications/${rid}`,
      () =>
        new Promise<Reply>((resolve) => {
          finish = resolve;
        }),
    );
    await user.click(screen.getByRole('button', { name: '核对发布结果' }));
    await waitFor(() => expect(finish).toBeTypeOf('function'));
    expect(screen.queryByText(oldMessage)).toBeNull();
    expect(screen.queryByRole('checkbox')).toBeNull();
    expect(screen.getByText('正在读取发布设置…')).toBeTruthy();
    await act(async () => finish(ok(publication)));
    await screen.findByText(
      '暂未查到更高版本；旧请求仍可能提交，请稍后继续核对，不能重复写入。',
    );
    expect((screen.getByRole('checkbox') as HTMLInputElement).disabled).toBe(
      true,
    );
    handlers.set(`get /data-publications/${rid}`, () =>
      ok({ ...publication, revision: 2, status: 'withdrawn' }),
    );
    await user.click(screen.getByRole('button', { name: '核对发布结果' }));
    await screen.findByText(
      '已核对当前版本，旧版本写入不会再生效；请按当前状态重新确认后续操作。',
    );
    expect(calls.filter((v) => v.method === 'put')).toHaveLength(1);
    expect((screen.getByRole('checkbox') as HTMLInputElement).checked).toBe(
      false,
    );
  });
  it('requires independent global raw permission to publish a new representative', async () => {
    const { handlers, calls } = fixture(`/publications/${rid}`, {
      ...admin,
      ranges: { ...admin.ranges, 'data.payload.read': ['self'] },
    });
    handlers.set(`get /data-publications/${rid}`, () =>
      fail(404, 'RESOURCE_NOT_FOUND'),
    );
    await screen.findByText('发布还需要全局数据原文读取权限。');
    expect(
      (screen.getByRole('button', { name: '确认发布' }) as HTMLButtonElement)
        .disabled,
    ).toBe(true);
    expect(calls.some((v) => v.method === 'put')).toBe(false);
  });
});
