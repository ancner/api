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
import { permitsPresence, presenceSchemaFor } from './presence-contracts';
import { App } from '@/app/app';
import {
  createApplicationSession,
  type ApplicationSession,
} from '@/app/session';
import { ApiError, createApiClient } from '@/lib/http';
import type { Profile } from '@/features/auth/profile';
import {
  deviceCode,
  deviceName,
  deviceSchema,
  permitsDevice,
  type Device,
} from './contracts';

const root = '00000000-0000-4000-8000-000000000001';
const key = '00000000-0000-4000-8000-000000000002';
const profile: Profile = {
  id: root,
  role: 'super_admin',
  principal_type: 'human',
  must_change_password: false,
  actions: [
    'profile.read',
    'device.read',
    'device.manage',
    'user.read',
    'token.read',
  ],
  ranges: {
    'profile.read': ['self'],
    'device.read': ['all'],
    'device.manage': ['all'],
    'user.read': ['all'],
    'token.read': ['all'],
  },
};
const device: Device = {
  id: key,
  subject_id: key,
  code: 'fixture_device',
  name: '设备名称',
  status: 'active',
  revision: 1,
  created_by: root,
  created_at: '2026-10-17T00:00:00+00:00',
  updated_at: '2026-10-17T00:00:00+00:00',
};
type Reply = { status: number; data: unknown };
const ok = (data: unknown): Reply => ({ status: 200, data });
const applications: ApplicationSession[] = [];
function fixture(selected = profile, path = '/devices') {
  const calls: InternalAxiosRequestConfig[] = [];
  const handlers = new Map<
    string,
    (config: InternalAxiosRequestConfig) => Reply | Promise<Reply>
  >();
  handlers.set('get /devices', () =>
    ok({ items: [device], total: 1, page: 1, page_size: 20 }),
  );
  handlers.set(`get /devices/${key}`, () => ok(device));
  const adapter: AxiosAdapter = async (config) => {
    calls.push(config);
    const custom = handlers.get(`${config.method} ${config.url}`);
    const reply = custom
      ? await custom(config)
      : config.url === '/auth/context'
        ? ok({ csrf_token: 'fixture', expires_in: 300 })
        : config.url === '/auth/refresh'
          ? ok({
              access_token: 'fixture',
              token_type: 'Bearer',
              expires_in: 600,
              must_change_password: false,
            })
          : config.url === '/me'
            ? ok(selected)
            : ok({});
    return {
      status: reply.status,
      statusText: '',
      data: { code: reply.status, message: 'fixture', data: reply.data },
      headers: new AxiosHeaders(),
      config,
    };
  };
  const application = createApplicationSession(createApiClient(adapter), {
    run: (_signal, action) => action(),
  });
  applications.push(application);
  render(
    <StrictMode>
      <MemoryRouter initialEntries={[path]}>
        <App application={application} />
      </MemoryRouter>
    </StrictMode>,
  );
  return { application, calls, handlers, user: userEvent.setup() };
}
afterEach(() => {
  cleanup();
  for (const app of applications.splice(0)) {
    app.session.clear();
    app.queries.clear();
  }
});

describe('device contracts', () => {
  it.each(['abc\n', ' Abc', 'ABc', 'ab', 'a'.repeat(65), 'abc '])(
    'rejects noncanonical code %s',
    (v) => expect(deviceCode.safeParse(v).success).toBe(false),
  );
  it('counts Unicode codepoints and rejects invalid names and mismatched identities', () => {
    expect(deviceName.safeParse('😀'.repeat(100)).success).toBe(true);
    for (const value of ['😀'.repeat(101), ' ', '\0', '\ud800'])
      expect(deviceName.safeParse(value).success).toBe(false);
    expect(
      deviceSchema.safeParse({ ...device, subject_id: root }).success,
    ).toBe(false);
    expect(
      deviceSchema.safeParse({ ...device, token: 'untrusted' }).success,
    ).toBe(false);
  });
  it.each(['admin', 'user', 'api_user'] as const)(
    'rejects forged device actions for %s',
    (role) => expect(permitsDevice({ ...profile, role })).toBe(false),
  );
});

it('does not request or expose devices without the exact all range', async () => {
  const { calls } = fixture({
    ...profile,
    ranges: { ...profile.ranges, 'device.read': ['self'] },
  });
  await screen.findByText('当前账号没有设备查看权限。');
  expect(
    screen.queryByRole('complementary', { name: '当前设备查询条件' }),
  ).toBeNull();
  expect(calls.some((c) => c.url === '/devices')).toBe(false);
  expect(screen.queryByRole('link', { name: '设备管理' })).toBeNull();
});

async function fillCreate(user: ReturnType<typeof userEvent.setup>) {
  await user.click(await screen.findByRole('button', { name: '创建设备' }));
  await user.type(
    screen.getByLabelText('设备代码', { exact: true }),
    device.code,
  );
  await user.type(
    screen.getByLabelText('设备名称', { exact: true }),
    device.name,
  );
}
it('requires confirmation, clears it on changes and never issues a credential during creation', async () => {
  const { handlers, user, calls } = fixture();
  handlers.set('post /devices', () => ({ status: 201, data: device }));
  await fillCreate(user);
  expect(
    (screen.getByRole('button', { name: '确认创建设备' }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  const confirm = screen.getByLabelText(
    '我确认创建独立设备主体，之后单独签发凭据',
  );
  await user.click(confirm);
  await user.type(screen.getByLabelText('设备名称', { exact: true }), 'x');
  expect((confirm as HTMLInputElement).checked).toBe(false);
  await user.clear(screen.getByLabelText('设备名称', { exact: true }));
  await user.type(
    screen.getByLabelText('设备名称', { exact: true }),
    device.name,
  );
  await user.click(confirm);
  await user.dblClick(screen.getByRole('button', { name: '确认创建设备' }));
  await screen.findByRole('heading', { name: '设备已创建' });
  expect(
    calls.filter((c) => c.method === 'post' && c.url === '/devices'),
  ).toHaveLength(1);
  expect(calls.some((c) => c.url?.includes('/tokens'))).toBe(false);
});

it('announces pending creation and read-only recovery without claiming success or resending', async () => {
  const { handlers, user, calls } = fixture();
  let rejectWrite!: (error: Error) => void;
  handlers.set(
    'post /devices',
    () =>
      new Promise<Reply>((_done, reject) => {
        rejectWrite = reject;
      }),
  );
  await fillCreate(user);
  await user.click(
    screen.getByLabelText('我确认创建独立设备主体，之后单独签发凭据'),
  );
  await user.click(screen.getByRole('button', { name: '确认创建设备' }));
  await screen.findByText(
    '正在创建设备，请勿重复提交；返回结果前尚不能确认创建成功。',
  );
  expect(screen.queryByRole('heading', { name: '设备已创建' })).toBeNull();
  expect(
    (screen.getByRole('button', { name: '确认创建设备' }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  await user.click(screen.getByRole('button', { name: '确认创建设备' }));
  await act(async () => rejectWrite(new ApiError(0, 'NETWORK_UNAVAILABLE')));
  await screen.findByRole('heading', { name: '设备创建结果尚未确认' });
  expect(
    screen.queryByText(
      '正在创建设备，请勿重复提交；返回结果前尚不能确认创建成功。',
    ),
  ).toBeNull();
  let finishRead!: (reply: Reply) => void;
  handlers.set(
    'get /devices',
    () =>
      new Promise<Reply>((done) => {
        finishRead = done;
      }),
  );
  await user.click(screen.getByRole('button', { name: '按原代码核对' }));
  await screen.findByText('正在按原代码只读核对，请稍候。');
  expect(
    (screen.getByRole('button', { name: '按原代码核对' }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  await act(async () =>
    finishRead(ok({ items: [], total: 0, page: 1, page_size: 20 })),
  );
  await screen.findByText(
    '暂未查到原代码；请求仍可能提交，请稍后继续只读核对。',
  );
  expect(screen.queryByText('正在按原代码只读核对，请稍候。')).toBeNull();
  expect(screen.queryByRole('button', { name: '确认创建设备' })).toBeNull();
  expect(
    calls.filter((c) => c.method === 'post' && c.url === '/devices'),
  ).toHaveLength(1);
});

it('keeps unknown creation read-only including an empty or foreign candidate result', async () => {
  const { handlers, user, calls } = fixture();
  handlers.set('post /devices', () => {
    throw new ApiError(0, 'NETWORK_UNAVAILABLE');
  });
  await fillCreate(user);
  await user.click(
    screen.getByLabelText('我确认创建独立设备主体，之后单独签发凭据'),
  );
  await user.click(screen.getByRole('button', { name: '确认创建设备' }));
  await screen.findByRole('heading', { name: '设备创建结果尚未确认' });
  handlers.set('get /devices', () =>
    ok({ items: [], total: 0, page: 1, page_size: 20 }),
  );
  await user.click(screen.getByRole('button', { name: '按原代码核对' }));
  await screen.findByText(/暂未查到原代码/);
  handlers.set('get /devices', () =>
    ok({
      items: [{ ...device, created_by: key }],
      total: 1,
      page: 1,
      page_size: 20,
    }),
  );
  await user.click(screen.getByRole('button', { name: '按原代码核对' }));
  await screen.findByText(/候选设备由其他账号创建/);
  expect(
    screen.queryByRole('link', { name: '打开已核对的候选设备' }),
  ).toBeNull();
  expect(screen.queryByRole('button', { name: '确认创建设备' })).toBeNull();
  expect(
    calls.filter((c) => c.method === 'post' && c.url === '/devices'),
  ).toHaveLength(1);
  expect(
    calls.filter((c) => c.url === '/devices' && c.params?.code === device.code),
  ).toHaveLength(2);
});

it('blocks unknown modifications until a strictly higher revision has been read', async () => {
  const { handlers, user, calls } = fixture(profile, `/devices/${key}`);
  await screen.findByRole('heading', { name: device.name });
  handlers.set(`put /devices/${key}`, () => {
    throw new ApiError(0, 'NETWORK_UNAVAILABLE');
  });
  await user.clear(screen.getByLabelText('新的设备名称'));
  await user.type(screen.getByLabelText('新的设备名称'), '新名称');
  await user.click(
    screen.getByLabelText('我已核对当前设备、版本及本次修改的影响'),
  );
  await user.click(screen.getByRole('button', { name: '确认修改设备名称' }));
  await screen.findByText(/设备修改结果尚未确认/);
  await user.click(screen.getByRole('button', { name: '核对设备修改结果' }));
  await screen.findByText(/暂未查到更高版本/);
  expect(
    (
      screen.getByRole('button', {
        name: '确认停用设备并撤销凭据',
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  handlers.set(`get /devices/${key}`, () =>
    ok({ ...device, name: '新名称', revision: 2 }),
  );
  await user.click(screen.getByRole('button', { name: '核对设备修改结果' }));
  await screen.findByRole('heading', { name: '新名称' });
  expect(
    (
      screen.getByLabelText(
        '我已核对当前设备、版本及本次修改的影响',
      ) as HTMLInputElement
    ).checked,
  ).toBe(false);
  expect(calls.filter((c) => c.method === 'put')).toHaveLength(1);
  expect(
    screen
      .getByRole('link', { name: '管理此设备的 Token' })
      .getAttribute('href'),
  ).toBe(`/users/${key}/tokens`);
});

it('discards pending creation after permission reduction and clears old device queries', async () => {
  const { handlers, user, calls, application } = fixture();
  let resolve!: (value: Reply) => void;
  handlers.set(
    'post /devices',
    () =>
      new Promise<Reply>((done) => {
        resolve = done;
      }),
  );
  await fillCreate(user);
  await user.click(
    screen.getByLabelText('我确认创建独立设备主体，之后单独签发凭据'),
  );
  await user.click(screen.getByRole('button', { name: '确认创建设备' }));
  await waitFor(() =>
    expect(
      calls.filter((c) => c.method === 'post' && c.url === '/devices'),
    ).toHaveLength(1),
  );
  act(() =>
    application.queries.setQueryData(['identity', 'me'], {
      ...profile,
      role: 'admin',
    }),
  );
  await screen.findByText('当前账号没有设备查看权限。');
  await act(async () => {
    resolve({ status: 201, data: device });
  });
  expect(screen.queryByRole('heading', { name: '设备已创建' })).toBeNull();
  expect(
    application.queries
      .getQueryCache()
      .getAll()
      .filter((q) => q.queryKey[0] === 'data' && q.state.data),
  ).toHaveLength(0);
});

it('paginates with bounded parameters, hides stale rows while refreshing and applies exact filters', async () => {
  const { handlers, user, calls } = fixture();
  handlers.set('get /devices', (c) =>
    ok({
      items: [device],
      total: 21,
      page: Number(c.params?.page ?? 1),
      page_size: 20,
    }),
  );
  await screen.findByRole('link', { name: `${device.name} · ${device.code}` });
  await screen.findByText(
    '本次查询匹配21台设备；这是目录查询快照，启停与心跳需分别核对。',
  );
  await user.click(screen.getByRole('button', { name: '下一页' }));
  await screen.findByText('第2页 · 共21项');
  expect(
    calls.some(
      (c) =>
        c.url === '/devices' &&
        c.params?.page === 2 &&
        c.params?.page_size === 20,
    ),
  ).toBe(true);
  let resolve!: (value: Reply) => void;
  handlers.set(
    'get /devices',
    () =>
      new Promise<Reply>((done) => {
        resolve = done;
      }),
  );
  await user.click(screen.getByRole('button', { name: '刷新设备目录' }));
  await screen.findByText('正在读取设备…');
  expect(
    screen.queryByText(
      '本次查询匹配21台设备；这是目录查询快照，启停与心跳需分别核对。',
    ),
  ).toBeNull();
  expect(
    screen.queryByRole('link', { name: `${device.name} · ${device.code}` }),
  ).toBeNull();
  await act(async () =>
    resolve(ok({ items: [device], total: 21, page: 2, page_size: 20 })),
  );
  await screen.findByRole('link', { name: `${device.name} · ${device.code}` });
  handlers.set('get /devices', () =>
    ok({ items: [], total: 0, page: 1, page_size: 20 }),
  );
  await user.type(screen.getByLabelText('精确设备代码'), 'unknown_device');
  await user.selectOptions(screen.getByLabelText('设备状态'), 'disabled');
  await user.click(screen.getByRole('button', { name: '查询设备' }));
  await screen.findByText('当前条件下没有设备。');
  expect(calls.at(-1)?.params).toEqual({
    code: 'unknown_device',
    status: 'disabled',
    page: 1,
    page_size: 20,
  });
});

it('keeps draft and invalid filters separate from applied conditions across refresh, pagination and reset', async () => {
  const { handlers, user, calls } = fixture();
  handlers.set('get /devices', (c) =>
    ok({
      items:
        Number(c.params?.page ?? 1) === 1
          ? [{ ...device, status: c.params?.status ?? 'active' }]
          : [],
      total: 21,
      page: Number(c.params?.page ?? 1),
      page_size: 20,
    }),
  );
  const reads = () =>
    calls.filter((c) => c.method === 'get' && c.url === '/devices');
  await screen.findByRole('link', { name: `${device.name} · ${device.code}` });
  expect(screen.getByText('已应用设备代码：不限')).toBeTruthy();
  expect(screen.getByText('已应用设备状态：全部')).toBeTruthy();
  const before = reads().length;
  await user.type(screen.getByLabelText('精确设备代码'), 'BAD');
  await user.selectOptions(screen.getByLabelText('设备状态'), 'disabled');
  expect(reads()).toHaveLength(before);
  await user.click(screen.getByRole('button', { name: '查询设备' }));
  await screen.findByText('请检查完整设备代码和状态。');
  expect(reads()).toHaveLength(before);
  expect(screen.getByText('已应用设备代码：不限')).toBeTruthy();
  expect(screen.getByText('已应用设备状态：全部')).toBeTruthy();
  await user.clear(screen.getByLabelText('精确设备代码'));
  await user.type(screen.getByLabelText('精确设备代码'), device.code);
  await user.click(screen.getByRole('button', { name: '查询设备' }));
  await screen.findByText(`已应用设备代码：${device.code}`);
  await waitFor(() =>
    expect(reads().at(-1)?.params).toEqual({
      code: device.code,
      status: 'disabled',
      page: 1,
      page_size: 20,
    }),
  );
  const applied = reads().length;
  await user.clear(screen.getByLabelText('精确设备代码'));
  await user.type(screen.getByLabelText('精确设备代码'), 'other_device');
  await user.selectOptions(screen.getByLabelText('设备状态'), 'active');
  expect(reads()).toHaveLength(applied);
  expect(screen.getByText(`已应用设备代码：${device.code}`)).toBeTruthy();
  expect(screen.getByText('已应用设备状态：已停用')).toBeTruthy();
  await user.click(screen.getByRole('button', { name: '刷新设备目录' }));
  await waitFor(() => expect(reads()).toHaveLength(applied + 1));
  expect(reads().at(-1)?.params).toEqual({
    code: device.code,
    status: 'disabled',
    page: 1,
    page_size: 20,
  });
  await user.click(await screen.findByRole('button', { name: '下一页' }));
  await screen.findByText('第2页 · 共21项');
  expect(
    screen.getByText('当前页没有设备，请翻页或刷新目录核对。'),
  ).toBeTruthy();
  expect(screen.queryByText('当前条件下没有设备。')).toBeNull();
  expect(reads().at(-1)?.params).toEqual({
    code: device.code,
    status: 'disabled',
    page: 2,
    page_size: 20,
  });
  await user.click(screen.getByRole('button', { name: '重置设备筛选' }));
  await screen.findByText('已应用设备代码：不限');
  await waitFor(() =>
    expect(reads().at(-1)?.params).toEqual({ page: 1, page_size: 20 }),
  );
  expect(screen.getByText('已应用设备状态：全部')).toBeTruthy();
  expect(
    (screen.getByLabelText('精确设备代码') as HTMLInputElement).value,
  ).toBe('');
  expect((screen.getByLabelText('设备状态') as HTMLSelectElement).value).toBe(
    '',
  );
  expect(
    calls.some((c) => c.method !== 'get' && c.url?.startsWith('/devices')),
  ).toBe(false);
});

it('hides old snapshot counts on a failed refresh and restores a verified empty result', async () => {
  const { handlers, user, calls } = fixture();
  await screen.findByText(
    '本次查询匹配1台设备；这是目录查询快照，启停与心跳需分别核对。',
  );
  handlers.set('get /devices', () => ({
    status: 503,
    data: { error_code: 'SERVICE_BUSY' },
  }));
  await user.click(screen.getByRole('button', { name: '刷新设备目录' }));
  await screen.findByText('服务繁忙，请稍后再试。');
  expect(
    screen.queryByText(
      '本次查询匹配1台设备；这是目录查询快照，启停与心跳需分别核对。',
    ),
  ).toBeNull();
  expect(screen.getByText('已应用设备代码：不限')).toBeTruthy();
  expect(screen.getByText('已应用设备状态：全部')).toBeTruthy();
  handlers.set('get /devices', () =>
    ok({ items: [], total: 0, page: 1, page_size: 20 }),
  );
  await user.click(screen.getByRole('button', { name: '刷新设备目录' }));
  await screen.findByText(
    '本次查询匹配0台设备；这是目录查询快照，启停与心跳需分别核对。',
  );
  expect(screen.getByText('当前条件下没有设备。')).toBeTruthy();
  expect(
    calls.some((c) => c.method !== 'get' && c.url?.startsWith('/devices')),
  ).toBe(false);
});

it('requires an explicit candidate check even for unknown creation by the same operator', async () => {
  const { handlers, user, calls } = fixture();
  handlers.set('post /devices', () => {
    throw new ApiError(0, 'NETWORK_UNAVAILABLE');
  });
  await fillCreate(user);
  await user.click(
    screen.getByLabelText('我确认创建独立设备主体，之后单独签发凭据'),
  );
  await user.click(screen.getByRole('button', { name: '确认创建设备' }));
  await screen.findByRole('heading', { name: '设备创建结果尚未确认' });
  await user.click(screen.getByRole('button', { name: '按原代码核对' }));
  await screen.findByText(/找到同代码的候选设备/);
  expect(
    screen.queryByRole('link', { name: '打开已核对的候选设备' }),
  ).toBeNull();
  await user.click(screen.getByLabelText('我已人工核对创建者与候选设备资料'));
  expect(
    screen
      .getByRole('link', { name: '打开已核对的候选设备' })
      .getAttribute('href'),
  ).toBe(`/devices/${key}`);
  expect(
    calls.filter((c) => c.method === 'post' && c.url === '/devices'),
  ).toHaveLength(1);
});

it('keeps a successful status change locked until current metadata is independently read', async () => {
  const { handlers, user, calls } = fixture(profile, `/devices/${key}`);
  await screen.findByRole('heading', { name: device.name });
  const next = { ...device, status: 'disabled', revision: 2 };
  let finishWrite!: (v: Reply) => void;
  let resolve!: (v: Reply) => void;
  handlers.set(
    `put /devices/${key}/status`,
    () =>
      new Promise<Reply>((done) => {
        finishWrite = done;
      }),
  );
  handlers.set(
    `get /devices/${key}`,
    () =>
      new Promise<Reply>((done) => {
        resolve = done;
      }),
  );
  await user.click(
    screen.getByLabelText('我已核对当前设备、版本及本次修改的影响'),
  );
  await user.click(
    screen.getByRole('button', { name: '确认停用设备并撤销凭据' }),
  );
  await screen.findByText('正在提交设备修改并读取当前资料，请勿重复操作。');
  expect(screen.getByRole('main').getAttribute('aria-busy')).toBe('true');
  await user.click(
    screen.getByRole('button', { name: '确认停用设备并撤销凭据' }),
  );
  expect(calls.filter((c) => c.method === 'put')).toHaveLength(1);
  await act(async () => finishWrite(ok(next)));
  await screen.findByText('正在读取设备资料…');
  expect(
    screen.getByText('正在提交设备修改并读取当前资料，请勿重复操作。'),
  ).toBeTruthy();
  expect(screen.queryByRole('button', { name: '确认重新启用设备' })).toBeNull();
  await act(async () => resolve(ok(next)));
  const enable = await screen.findByRole('button', {
    name: '确认重新启用设备',
  });
  expect((enable as HTMLButtonElement).disabled).toBe(true);
  expect(
    screen.queryByText('正在提交设备修改并读取当前资料，请勿重复操作。'),
  ).toBeNull();
  expect(screen.getByRole('main').getAttribute('aria-busy')).toBe('false');
  expect(calls.filter((c) => c.method === 'put')).toHaveLength(1);
  expect(JSON.parse(calls.find((c) => c.method === 'put')!.data)).toEqual({
    expected_revision: 1,
    status: 'disabled',
  });
});

it('does not resend a known version conflict and requires a fresh read and confirmation', async () => {
  const { handlers, user, calls } = fixture(profile, `/devices/${key}`);
  await screen.findByRole('heading', { name: device.name });
  handlers.set(`put /devices/${key}/status`, () => {
    throw new ApiError(409, 'DEVICE_REVISION_CONFLICT');
  });
  await user.click(
    screen.getByLabelText('我已核对当前设备、版本及本次修改的影响'),
  );
  await user.click(
    screen.getByRole('button', { name: '确认停用设备并撤销凭据' }),
  );
  await screen.findByRole('alert');
  expect(
    (
      screen.getByRole('button', {
        name: '确认停用设备并撤销凭据',
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  handlers.set(`get /devices/${key}`, () => ok({ ...device, revision: 2 }));
  await user.click(screen.getByRole('button', { name: '读取当前设备资料' }));
  await screen.findByText(/已读取当前资料/);
  expect(
    (
      screen.getByLabelText(
        '我已核对当前设备、版本及本次修改的影响',
      ) as HTMLInputElement
    ).checked,
  ).toBe(false);
  expect(calls.filter((c) => c.method === 'put')).toHaveLength(1);
});

it('provides no write controls when manage scope is absent or the version is exhausted', async () => {
  const { handlers, user } = fixture({
    ...profile,
    actions: profile.actions.filter((a) => a !== 'device.manage'),
  });
  await screen.findByRole('heading', { name: '设备管理' });
  expect(screen.queryByRole('button', { name: '创建设备' })).toBeNull();
  handlers.set(`get /devices/${key}`, () =>
    ok({ ...device, revision: 2147483647 }),
  );
  await user.click(
    await screen.findByRole('link', {
      name: `${device.name} · ${device.code}`,
    }),
  );
  await screen.findByRole('heading', { name: '设备资料' });
  expect(screen.queryByLabelText('新的设备名称')).toBeNull();
});

const observer: Profile = {
  ...profile,
  actions: [...profile.actions, 'device.presence.read'],
  ranges: { ...profile.ranges, 'device.presence.read': ['all'] },
};
function snapshot(
  ids = [key],
  state: 'online' | 'offline' | 'unreported' | 'unknown' = 'online',
) {
  return {
    items: ids.map((device_id) => ({
      device_id,
      state,
      last_heartbeat_at:
        state === 'unreported' || state === 'unknown'
          ? null
          : '2026-10-19T00:00:00+00:00',
      reason: state === 'unknown' ? 'device_disabled' : null,
    })),
    checked_at: '2026-10-19T00:00:01+00:00',
    heartbeat_interval_seconds: 60,
    offline_after_seconds: 180,
  };
}
it.each([
  { ...observer, actions: profile.actions },
  {
    ...observer,
    ranges: {
      ...observer.ranges,
      'device.presence.read': ['self'] as Profile['ranges'][string],
    },
  },
  { ...observer, role: 'admin' as const },
  { ...observer, principal_type: 'machine' as const },
  { ...observer, must_change_password: true },
])(
  'requires the exact formal human root dual all permissions for presence %j',
  (selected) => {
    expect(permitsPresence(selected)).toBe(false);
  },
);
it.each([
  { ...snapshot(), items: [] },
  { ...snapshot(), items: [...snapshot().items, ...snapshot().items] },
  snapshot([root]),
  { ...snapshot(), heartbeat_interval_seconds: 9 },
  { ...snapshot(), offline_after_seconds: 179 },
  { ...snapshot(), token: 'unexpected' },
  { ...snapshot(), checked_at: '2026-10-19T00:00:01' },
  {
    ...snapshot(),
    items: [{ ...snapshot().items[0], reason: 'device_disabled' }],
  },
  {
    ...snapshot(),
    items: [{ ...snapshot().items[0], last_heartbeat_at: null }],
  },
])('rejects mismatched or contradictory presence response %j', (value) => {
  expect(presenceSchemaFor([key]).safeParse(value).success).toBe(false);
});
it('accepts all observation states and never classifies by the browser clock', () => {
  for (const state of ['online', 'offline', 'unreported', 'unknown'] as const)
    expect(
      presenceSchemaFor([key]).safeParse(snapshot([key], state)).success,
    ).toBe(true);
  expect(
    presenceSchemaFor([root, key]).safeParse(snapshot([key, root])).success,
  ).toBe(false);
});
it('keeps presence absent without scope and for an empty directory', async () => {
  const { calls, handlers, user } = fixture(observer);
  handlers.set('get /devices', () =>
    ok({ items: [], total: 0, page: 1, page_size: 20 }),
  );
  await screen.findByText('当前条件下没有设备。');
  expect(screen.queryByRole('region', { name: '设备心跳快照' })).toBeNull();
  expect(calls.some((c) => c.url === '/device-presence')).toBe(false);
  handlers.set('get /devices', () =>
    ok({ items: [device], total: 1, page: 1, page_size: 20 }),
  );
  handlers.set('get /device-presence', () => ok(snapshot()));
  await user.click(screen.getByRole('button', { name: '刷新设备目录' }));
  await screen.findByText('在线（最近收到心跳）');
});
it('reads a snapshot without polling or heartbeat writes and hides old state on refresh failure', async () => {
  const { calls, handlers, user } = fixture(observer);
  handlers.set('get /device-presence', () => ok(snapshot()));
  await screen.findByText('在线（最近收到心跳）');
  expect(
    calls
      .filter((c) => c.url === '/device-presence')
      .every(
        (c) =>
          c.method === 'get' &&
          JSON.stringify(c.params) == JSON.stringify({ device_id: [key] }),
      ),
  ).toBe(true);
  const count = calls.filter((c) => c.url === '/device-presence').length;
  window.dispatchEvent(new Event('focus'));
  window.dispatchEvent(new Event('online'));
  await new Promise((resolve) => setTimeout(resolve, 30));
  expect(calls.filter((c) => c.url === '/device-presence')).toHaveLength(count);
  let release!: (value: Reply) => void;
  handlers.set(
    'get /device-presence',
    () =>
      new Promise<Reply>((resolve) => {
        release = resolve;
      }),
  );
  await user.click(screen.getByRole('button', { name: '刷新心跳状态' }));
  await screen.findByText('正在读取心跳状态…');
  expect(screen.queryByText('在线（最近收到心跳）')).toBeNull();
  await act(async () =>
    release({ status: 503, data: { error_code: 'AUTH_UNAVAILABLE' } }),
  );
  await screen.findByText('心跳状态暂不可用，请显式刷新重试。');
  expect(screen.queryByText('离线（超过上报阈值）')).toBeNull();
  handlers.set('get /device-presence', () => ok(snapshot([key], 'offline')));
  await user.click(screen.getByRole('button', { name: '刷新心跳状态' }));
  await screen.findByText('离线（超过上报阈值）');
  expect(calls.some((c) => c.url === '/device-heartbeats')).toBe(false);
  expect(
    calls.filter((c) => ['put', 'delete'].includes(c.method ?? '')),
  ).toHaveLength(0);
});
it('cancels old page observations and requests only current bounded IDs', async () => {
  const { calls, handlers, user } = fixture(observer);
  const ids = Array.from(
    { length: 20 },
    (_, i) => `00000000-0000-4000-8000-${String(i + 10).padStart(12, '0')}`,
  );
  handlers.set('get /devices', (c) =>
    ok({
      items:
        c.params.page === 1
          ? ids.map((id) => ({ ...device, id, subject_id: id }))
          : [{ ...device, id: root, subject_id: root }],
      total: 21,
      page: c.params.page,
      page_size: 20,
    }),
  );
  let release!: (value: Reply) => void;
  handlers.set('get /device-presence', (c) =>
    c.params.device_id[0] === root
      ? ok(snapshot([root], 'unreported'))
      : new Promise<Reply>((resolve) => {
          release = resolve;
        }),
  );
  await screen.findByText('正在读取心跳状态…');
  await waitFor(() => expect(release).toBeTypeOf('function'));
  await user.click(screen.getByRole('button', { name: '下一页' }));
  await screen.findByText('本次启用后尚未上报');
  await act(async () => release(ok(snapshot(ids))));
  expect(screen.queryByText('在线（最近收到心跳）')).toBeNull();
  const requests = calls.filter((c) => c.url === '/device-presence');
  expect(
    requests.some(
      (c) => JSON.stringify(c.params.device_id) === JSON.stringify(ids),
    ),
  ).toBe(true);
  expect(requests.at(-1)?.params.device_id).toEqual([root]);
  expect(
    requests
      .filter((c) => c.params.device_id[0] !== root)
      .every((c) => c.signal?.aborted),
  ).toBe(true);
});
it('discards late presence when authority is removed', async () => {
  const { application, handlers } = fixture(observer);
  let release!: (v: Reply) => void;
  handlers.set(
    'get /device-presence',
    () =>
      new Promise<Reply>((done) => {
        release = done;
      }),
  );
  await waitFor(() => expect(release).toBeTypeOf('function'));
  handlers.set('get /me', () => ok(profile));
  await act(async () => {
    await application.queries.invalidateQueries({
      queryKey: ['identity', 'me'],
    });
  });
  await waitFor(() =>
    expect(screen.queryByRole('region', { name: '设备心跳快照' })).toBeNull(),
  );
  await act(async () => release(ok(snapshot())));
  expect(screen.queryByText('在线（最近收到心跳）')).toBeNull();
});
it('refreshing a detail snapshot never releases unknown modification or changes confirmation', async () => {
  const { handlers, user, calls } = fixture(observer, `/devices/${key}`);
  handlers.set('get /device-presence', () => ok(snapshot()));
  await screen.findByText('在线（最近收到心跳）');
  await user.click(
    screen.getByLabelText('我已核对当前设备、版本及本次修改的影响'),
  );
  await user.click(screen.getByRole('button', { name: '刷新心跳状态' }));
  await screen.findByText('在线（最近收到心跳）');
  expect(
    (
      screen.getByLabelText(
        '我已核对当前设备、版本及本次修改的影响',
      ) as HTMLInputElement
    ).checked,
  ).toBe(true);
  handlers.set(`put /devices/${key}/status`, () => {
    throw new ApiError(0, 'NETWORK_UNAVAILABLE');
  });
  await user.click(
    screen.getByRole('button', { name: '确认停用设备并撤销凭据' }),
  );
  await screen.findByText(/设备修改结果尚未确认/);
  await user.click(screen.getByRole('button', { name: '刷新心跳状态' }));
  await screen.findByText('在线（最近收到心跳）');
  expect(
    (
      screen.getByRole('button', {
        name: '确认停用设备并撤销凭据',
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  expect(calls.filter((c) => c.method === 'put')).toHaveLength(1);
});
it('hides observations during a directory metadata refresh and re-reads after it', async () => {
  const { handlers, user, calls } = fixture(observer);
  handlers.set('get /device-presence', () => ok(snapshot()));
  await screen.findByText('在线（最近收到心跳）');
  let release!: (v: Reply) => void;
  handlers.set(
    'get /devices',
    () =>
      new Promise<Reply>((done) => {
        release = done;
      }),
  );
  await user.click(screen.getByRole('button', { name: '刷新设备目录' }));
  expect(screen.queryByRole('region', { name: '设备心跳快照' })).toBeNull();
  const count = calls.filter((c) => c.url === '/device-presence').length;
  handlers.set('get /device-presence', () => ok(snapshot([key], 'unknown')));
  await act(async () =>
    release(ok({ items: [device], total: 1, page: 1, page_size: 20 })),
  );
  await screen.findByText('设备已停用，暂不作在线判断。');
  expect(
    calls.filter((c) => c.url === '/device-presence').length,
  ).toBeGreaterThan(count);
});

it('does not query snapshots when presence feature declarations are absent', async () => {
  const { calls } = fixture();
  await screen.findByRole('link', { name: `${device.name} · ${device.code}` });
  expect(screen.queryByRole('region', { name: '设备心跳快照' })).toBeNull();
  expect(calls.some((c) => c.url === '/device-presence')).toBe(false);
});
it('shows server clock anomalies as unknown without a browser time comparison', async () => {
  const { handlers } = fixture(observer);
  const value = snapshot([key], 'unknown');
  value.items[0]!.last_heartbeat_at = '2026-10-20T00:00:00+00:00';
  value.items[0]!.reason = 'clock_anomaly';
  handlers.set('get /device-presence', () => ok(value));
  await screen.findByText('服务器时间异常，暂不作在线判断。');
  expect(screen.queryByText('离线（超过上报阈值）')).toBeNull();
});
