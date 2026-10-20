// @vitest-environment jsdom
import { StrictMode } from 'react';
import { MemoryRouter, useNavigate } from 'react-router';
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
  within,
} from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { afterEach, beforeAll, describe, expect, it } from 'vitest';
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
const profile: Profile = {
  id,
  role: 'user',
  principal_type: 'human',
  must_change_password: false,
  actions: [
    'profile.read',
    'data.type.read',
    'data.read',
    'data.submit',
    'data.payload.read',
  ],
  ranges: {
    'profile.read': ['self'],
    'data.type.read': ['all'],
    'data.read': ['self'],
    'data.submit': ['self'],
    'data.payload.read': ['self'],
  },
};
const row = {
  id: rid,
  type_id: tid,
  owner_id: id,
  submission_id: rid,
  created_at: '2026-10-14T00:00:00Z',
  projection: {},
};
const dtype = {
  id: tid,
  code: 'dataset',
  name: 'Data type',
  status: 'draft',
  revision: 1,
  created_at: row.created_at,
  updated_at: row.created_at,
  frozen_at: null,
  definition: {
    mode: 'content',
    scope: 'owner',
    canonical_version: 'jcs-1',
    pointers: [],
    fields: [],
    projections: [],
  },
};
const typeManager: Profile = {
  ...profile,
  role: 'super_admin',
  actions: [...profile.actions, 'data.type.manage'],
  ranges: { ...profile.ranges, 'data.type.manage': ['all'] },
};
const creationConfirmation =
  '已确认去重范围及激活后冻结；type范围跨提交者拒重可能透露数据已存在';
type Reply = { status: number; data: unknown };
const ok = (data: unknown): Reply => ({ status: 200, data });
const apps: ApplicationSession[] = [];
beforeAll(async () => {
  await Promise.all([
    import('./records-page'),
    import('./record-page'),
    import('./types-page'),
  ]);
});
afterEach(() => {
  cleanup();
  for (const app of apps.splice(0)) {
    app.session.clear();
    app.queries.clear();
  }
});
function NavigationProbe() {
  const navigate = useNavigate();
  return (
    <button onClick={() => navigate(`/data/${other}`)}>测试切换记录</button>
  );
}
function fixture(path = '/data', authority = profile) {
  const calls: InternalAxiosRequestConfig[] = [];
  const handlers = new Map<
    string,
    (config: InternalAxiosRequestConfig) => Reply | Promise<Reply>
  >();
  const adapter: AxiosAdapter = async (config) => {
    calls.push(config);
    const custom = handlers.get(`${config.method} ${config.url}`);
    let reply: Reply;
    if (custom) reply = await custom(config);
    else if (config.url === '/auth/context')
      reply = ok({ csrf_token: 'synthetic-csrf', expires_in: 300 });
    else if (config.url === '/auth/refresh')
      reply = ok({
        access_token: 'synthetic-jwt',
        token_type: 'Bearer',
        expires_in: 600,
        must_change_password: false,
      });
    else if (config.url === '/me') reply = ok(authority);
    else if (config.url === '/data-records')
      reply = ok({ items: [row], total: 1, page: 1, page_size: 20 });
    else if (config.url === `/data-records/${rid}`) reply = ok(row);
    else if (config.url === `/data-records/${other}`)
      reply = ok({ ...row, id: other });
    else if (config.url === '/data-types')
      reply = ok({ items: [dtype], total: 1, page: 1, page_size: 20 });
    else reply = ok({});
    return {
      status: reply.status,
      statusText: '',
      headers: new AxiosHeaders(),
      config,
      data: { code: reply.status, message: 'synthetic', data: reply.data },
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
        <NavigationProbe />
      </MemoryRouter>
    </StrictMode>,
  );
  return { calls, handlers, application, user: userEvent.setup() };
}
describe('data workspace', () => {
  it.each([
    {
      label: 'page with a match',
      page: 2,
      page_size: 20,
      found: true,
      override: {},
    },
    {
      label: 'size with a match',
      page: 1,
      page_size: 1,
      found: true,
      override: {},
    },
    {
      label: 'page with no match',
      page: 2,
      page_size: 20,
      found: false,
      override: {},
    },
    {
      label: 'size with no match',
      page: 1,
      page_size: 1,
      found: false,
      override: {},
    },
    {
      label: 'another owner',
      page: 1,
      page_size: 20,
      found: true,
      override: { owner_id: other },
    },
    {
      label: 'another type',
      page: 1,
      page_size: 20,
      found: true,
      override: { type_id: other },
    },
    {
      label: 'another submission',
      page: 1,
      page_size: 20,
      found: true,
      override: { submission_id: other },
    },
  ])(
    'keeps submission unknown after mismatched recovery $label',
    async ({ page, page_size, found, override }) => {
      const { calls, handlers, user } = fixture();
      handlers.set('post /data-records', () => ({
        status: 503,
        data: { error_code: 'DATA_UNAVAILABLE' },
      }));
      await user.type(await screen.findByLabelText('类型编号'), tid);
      const submission = (
        screen.getByLabelText('提交编号（请保留用于核对）') as HTMLInputElement
      ).value;
      await user.click(screen.getByLabelText('数据内容（JSON对象）'));
      await user.paste('{"value":"synthetic-recovery"}');
      await user.click(screen.getByRole('button', { name: '提交数据' }));
      await screen.findByRole('button', { name: '核对提交结果' });
      handlers.set('get /data-records', () =>
        ok({
          items: found
            ? [{ ...row, submission_id: submission, ...override }]
            : [],
          total: found ? 1 : 0,
          page,
          page_size,
        }),
      );
      await user.click(screen.getByRole('button', { name: '核对提交结果' }));
      await screen.findByText(
        '未能确认返回结果，请核对操作，不要直接重复写入。',
      );
      expect(screen.queryByText('已找到该提交编号对应的记录。')).toBeNull();
      expect(
        screen.queryByText(
          '暂未查到记录；旧请求仍可能稍后提交，请稍后再次核对，不要自动重发。',
        ),
      ).toBeNull();
      expect(screen.queryByRole('button', { name: '提交数据' })).toBeNull();
      expect(
        screen.queryByRole('button', { name: '开始新的数据提交' }),
      ).toBeNull();
      expect(
        (
          screen.getByLabelText(
            '提交编号（请保留用于核对）',
          ) as HTMLInputElement
        ).value,
      ).toBe(submission);
      const reads = calls.filter(
        (c) => c.method === 'get' && c.params?.submission_id,
      );
      expect(reads).toHaveLength(1);
      expect(reads[0]?.params).toEqual({
        submission_id: submission,
        owner_id: id,
        page: 1,
        page_size: 20,
      });
      expect(
        calls.filter((c) => c.method === 'post' && c.url === '/data-records'),
      ).toHaveLength(1);
      handlers.set('get /data-records', () =>
        ok({
          items: [{ ...row, submission_id: submission }],
          total: 1,
          page: 1,
          page_size: 20,
        }),
      );
      await user.click(screen.getByRole('button', { name: '核对提交结果' }));
      await screen.findByText('已找到该提交编号对应的记录。');
      expect(
        calls.filter((c) => c.method === 'post' && c.url === '/data-records'),
      ).toHaveLength(1);
    },
  );
  it('keeps a cancelled submission unknown and recovers only its original number', async () => {
    const { calls, handlers, user } = fixture();
    handlers.set('post /data-records', () => {
      throw new CanceledError('synthetic interrupted response');
    });
    await user.type(await screen.findByLabelText('类型编号'), tid);
    const submission = (
      screen.getByLabelText('提交编号（请保留用于核对）') as HTMLInputElement
    ).value;
    await user.click(screen.getByLabelText('数据内容（JSON对象）'));
    await user.paste('{"value":"synthetic-cancelled"}');
    await user.click(screen.getByRole('button', { name: '提交数据' }));
    await screen.findByRole('button', { name: '核对提交结果' });
    expect(
      screen.getByText(
        '提交请求已中断，结果尚未确认。请保留原编号，只读核对。',
      ),
    ).toBeTruthy();
    expect(screen.queryByRole('button', { name: '提交数据' })).toBeNull();
    expect(
      screen.queryByRole('button', { name: '开始新的数据提交' }),
    ).toBeNull();
    expect(screen.queryByLabelText('数据内容（JSON对象）')).toBeNull();
    handlers.set('get /data-records', () =>
      ok({ items: [], total: 0, page: 1, page_size: 20 }),
    );
    await user.click(screen.getByRole('button', { name: '核对提交结果' }));
    await screen.findByText(
      '暂未查到记录；旧请求仍可能稍后提交，请稍后再次核对，不要自动重发。',
    );
    expect(
      (screen.getByLabelText('提交编号（请保留用于核对）') as HTMLInputElement)
        .value,
    ).toBe(submission);
    expect(
      calls.filter((c) => c.method === 'get' && c.params?.submission_id)[0]
        ?.params,
    ).toEqual({
      submission_id: submission,
      owner_id: id,
      page: 1,
      page_size: 20,
    });
    expect(
      calls.filter((c) => c.method === 'post' && c.url === '/data-records'),
    ).toHaveLength(1);
    expect(calls.some((c) => c.url?.endsWith('/payload'))).toBe(false);
  });
  it('does not grant recovery read permission to a cancelled submit-only account', async () => {
    const { calls, handlers, user } = fixture('/data', {
      ...profile,
      actions: ['profile.read', 'data.submit'],
    });
    handlers.set('post /data-records', () => {
      throw new CanceledError('synthetic cancelled write');
    });
    await user.type(await screen.findByLabelText('类型编号'), tid);
    await user.click(screen.getByLabelText('数据内容（JSON对象）'));
    await user.paste('{"value":"synthetic-submit-only"}');
    await user.click(screen.getByRole('button', { name: '提交数据' }));
    await screen.findByText(
      '当前账号缺少数据查看权限，请由授权人员按本账号和编号核对。',
    );
    expect(screen.queryByRole('button', { name: '核对提交结果' })).toBeNull();
    expect(screen.queryByRole('button', { name: '提交数据' })).toBeNull();
    expect(
      screen.queryByRole('button', { name: '开始新的数据提交' }),
    ).toBeNull();
    expect(
      calls.some(
        (c) => c.method === 'get' && c.url?.startsWith('/data-records'),
      ),
    ).toBe(false);
    expect(
      calls.filter((c) => c.method === 'post' && c.url === '/data-records'),
    ).toHaveLength(1);
  });
  it('prevents reopening old type details while a new catalogue snapshot is loading', async () => {
    const { calls, handlers, user } = fixture('/data-types', typeManager);
    await user.click(
      await screen.findByRole('button', { name: 'Data type · draft · 版本1' }),
    );
    await screen.findByRole('heading', { name: '类型定义：Data type' });
    let finish!: (reply: Reply) => void;
    handlers.set(
      'get /data-types',
      () =>
        new Promise<Reply>((resolve) => {
          finish = resolve;
        }),
    );
    await user.click(screen.getByRole('button', { name: '刷新类型目录' }));
    await waitFor(() => expect(finish).toBeTypeOf('function'));
    expect(
      screen.queryByRole('button', { name: 'Data type · draft · 版本1' }),
    ).toBeNull();
    expect(
      screen.queryByRole('heading', { name: '类型定义：Data type' }),
    ).toBeNull();
    expect(screen.queryByLabelText('修订草稿定义')).toBeNull();
    expect(screen.getByText('正在读取类型目录…')).toBeTruthy();
    await act(async () =>
      finish(
        ok({
          items: [{ ...dtype, revision: 2 }],
          total: 1,
          page: 1,
          page_size: 20,
        }),
      ),
    );
    await user.click(
      await screen.findByRole('button', { name: 'Data type · draft · 版本2' }),
    );
    await screen.findByRole('heading', { name: '类型定义：Data type' });
    expect(
      (
        screen.getByLabelText(
          '确认当前版本、去重范围和本次状态变更影响',
        ) as HTMLInputElement
      ).checked,
    ).toBe(false);
    expect(
      (
        screen.getByRole('button', {
          name: '保存草稿定义',
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    expect(calls.some((c) => c.method === 'put')).toBe(false);
  });
  it('does not restore an old selected type after creation refreshes the catalogue', async () => {
    const { calls, handlers, user } = fixture('/data-types', typeManager);
    await user.click(
      await screen.findByRole('button', { name: 'Data type · draft · 版本1' }),
    );
    await screen.findByRole('heading', { name: '类型定义：Data type' });
    handlers.set('post /data-types', () => ({
      status: 201,
      data: { ...dtype, id: other, code: 'another_type', name: 'Another type' },
    }));
    handlers.set('get /data-types', () =>
      ok({
        items: [{ ...dtype, revision: 2 }],
        total: 1,
        page: 1,
        page_size: 20,
      }),
    );
    await user.type(screen.getByLabelText('类型代码'), 'another_type');
    await user.type(screen.getByLabelText('类型名称'), 'Another type');
    await user.click(screen.getByLabelText('类型定义（JSON对象）'));
    await user.paste('{"mode":"content","scope":"owner"}');
    await user.click(screen.getByLabelText(creationConfirmation));
    await user.click(screen.getByRole('button', { name: '创建草稿' }));
    await screen.findByRole('button', { name: 'Data type · draft · 版本2' });
    expect(
      screen.queryByRole('heading', { name: '类型定义：Data type' }),
    ).toBeNull();
    expect(screen.queryByLabelText('修订草稿定义')).toBeNull();
    expect(
      calls.filter((c) => c.method === 'post' && c.url === '/data-types'),
    ).toHaveLength(1);
    expect(calls.some((c) => c.method === 'put')).toBe(false);
  });
  it('keeps an empty type page distinct from an empty catalogue and preserves the requested page through failure', async () => {
    const { calls, handlers, user } = fixture('/data-types', typeManager);
    handlers.set('get /data-types', (c) =>
      ok({
        items: c.params.page === 1 ? [dtype] : [],
        total: 21,
        page: c.params.page,
        page_size: 20,
      }),
    );
    await screen.findByText('第1页 · 共21项');
    await user.click(screen.getByRole('button', { name: '下一页' }));
    await screen.findByText('当前页没有数据类型，请翻页或刷新目录核对。');
    expect(screen.queryByText('还没有数据类型。')).toBeNull();
    expect(screen.getByText('第2页 · 共21项')).toBeTruthy();
    handlers.set('get /data-types', () => ({
      status: 503,
      data: { error_code: 'DATA_UNAVAILABLE' },
    }));
    await user.click(screen.getByRole('button', { name: '刷新类型目录' }));
    await screen.findByRole('alert');
    expect(
      screen.queryByText('当前页没有数据类型，请翻页或刷新目录核对。'),
    ).toBeNull();
    expect(screen.queryByText('还没有数据类型。')).toBeNull();
    handlers.set('get /data-types', (c) =>
      ok({ items: [], total: 0, page: c.params.page, page_size: 20 }),
    );
    await user.click(screen.getByRole('button', { name: '刷新类型目录' }));
    await screen.findByText('还没有数据类型。');
    expect(screen.getByText('第2页 · 共0项')).toBeTruthy();
    expect(calls.filter((c) => c.url === '/data-types').at(-1)?.params).toEqual(
      { page: 2, page_size: 20 },
    );
    expect(
      calls.some((c) => c.method !== 'get' && !c.url?.startsWith('/auth/')),
    ).toBe(false);
  });
  it('distinguishes an empty record page from zero matches and preserves explicit paging', async () => {
    const { calls, handlers, user } = fixture();
    handlers.set('get /data-records', (c) =>
      ok({
        items: c.params.page === 1 ? [row] : [],
        total: 21,
        page: c.params.page,
        page_size: 20,
      }),
    );
    await screen.findByText('第1页 · 共21项');
    const initialReads = calls.filter((c) => c.url === '/data-records').length;
    await user.click(screen.getByRole('button', { name: '下一页' }));
    await screen.findByText('当前页没有数据记录，请翻页或刷新列表核对。');
    expect(screen.queryByText('当前条件下没有数据记录。')).toBeNull();
    expect(screen.getByText('第2页 · 共21项')).toBeTruthy();
    const reads = () => calls.filter((c) => c.url === '/data-records');
    expect(reads()).toHaveLength(initialReads + 1);
    await user.click(screen.getByRole('button', { name: '刷新数据记录' }));
    await screen.findByText('当前页没有数据记录，请翻页或刷新列表核对。');
    expect(reads()).toHaveLength(initialReads + 2);
    expect(reads().at(-1)?.params).toEqual({ page: 2, page_size: 20 });
    handlers.set('get /data-records', (c) =>
      ok({ items: [], total: 0, page: c.params.page, page_size: 20 }),
    );
    await user.click(screen.getByRole('button', { name: '上一页' }));
    await screen.findByText('当前条件下没有数据记录。');
    expect(
      screen.queryByText('当前页没有数据记录，请翻页或刷新列表核对。'),
    ).toBeNull();
    expect(screen.getByText('第1页 · 共0项')).toBeTruthy();
    expect(
      calls.some((c) => c.method !== 'get' && !c.url?.startsWith('/auth/')),
    ).toBe(false);
  });
  it('rejects lossy multiline paste and drop in assistant inputs while preserving the original JSON fallback', async () => {
    const { user, calls } = fixture('/data-types', typeManager);
    await user.click(
      await screen.findByRole('button', { name: '打开配置助手' }),
    );
    await user.selectOptions(screen.getByLabelText('去重方式'), 'fields');
    await user.selectOptions(screen.getByLabelText('去重范围'), 'owner');
    await user.click(screen.getByRole('button', { name: '添加判重字段' }));
    const pointer = screen.getByLabelText('判重字段路径 1');
    await user.type(pointer, '/safe');
    await user.click(screen.getByRole('button', { name: '生成JSON预览' }));
    await user.click(pointer);
    await user.paste('/has\nnewline');
    expect((pointer as HTMLInputElement).value).toBe('/safe');
    expect(screen.getByRole('alert').textContent).toContain('拒绝粘贴');
    expect(screen.queryByLabelText('定义预览')).toBeNull();
    expect(
      fireEvent.drop(pointer, {
        dataTransfer: { getData: () => '/has\r\nnewline' },
      }),
    ).toBe(false);
    expect(screen.getByRole('alert').textContent).toContain('拒绝拖入');
    expect((pointer as HTMLInputElement).value).toBe('/safe');
    expect(
      calls.some((v) => v.method === 'post' && v.url === '/data-types'),
    ).toBe(false);
  });

  it('removes the assistant after an unknown create result without issuing another write', async () => {
    const { calls, handlers, user } = fixture('/data-types', typeManager);
    await user.type(await screen.findByLabelText('类型代码'), 'dataset');
    await user.type(screen.getByLabelText('类型名称'), 'Data type');
    await user.click(screen.getByRole('button', { name: '打开配置助手' }));
    await user.selectOptions(screen.getByLabelText('去重方式'), 'content');
    await user.selectOptions(screen.getByLabelText('去重范围'), 'owner');
    await user.click(screen.getByRole('button', { name: '生成JSON预览' }));
    await user.click(screen.getByLabelText('已核对预览，确认替换当前JSON草稿'));
    await user.click(screen.getByRole('button', { name: '填入JSON草稿' }));
    await user.click(screen.getByLabelText(creationConfirmation));
    handlers.set('post /data-types', () => ({
      status: 503,
      data: { error_code: 'DATA_UNAVAILABLE' },
    }));
    await user.click(screen.getByRole('button', { name: '创建草稿' }));
    await screen.findByText(
      '创建结果尚未确认。请按代码刷新目录核对，不要直接重复创建。',
    );
    expect(screen.queryByRole('button', { name: '打开配置助手' })).toBeNull();
    expect(screen.queryByLabelText('定义预览')).toBeNull();
    expect(screen.queryByRole('button', { name: '创建草稿' })).toBeNull();
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-types'),
    ).toHaveLength(1);
  });

  it('keeps cancelled type creation unknown without allowing another write', async () => {
    const { calls, handlers, user } = fixture('/data-types', typeManager);
    await user.type(await screen.findByLabelText('类型代码'), 'dataset');
    await user.type(screen.getByLabelText('类型名称'), 'Data type');
    fireEvent.change(screen.getByLabelText('类型定义（JSON对象）'), {
      target: { value: JSON.stringify(dtype.definition) },
    });
    await user.click(screen.getByLabelText(creationConfirmation));
    handlers.set('post /data-types', () => {
      throw new CanceledError('synthetic cancellation');
    });
    await user.click(screen.getByRole('button', { name: '创建草稿' }));
    await screen.findByText(
      '创建结果尚未确认。请按代码刷新目录核对，不要直接重复创建。',
    );
    expect(screen.queryByRole('button', { name: '创建草稿' })).toBeNull();
    expect(screen.queryByRole('button', { name: '打开配置助手' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '刷新类型目录' }));
    await screen.findByRole('button', { name: 'Data type · draft · 版本1' });
    expect(screen.queryByRole('button', { name: '创建草稿' })).toBeNull();
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-types'),
    ).toHaveLength(1);
  });

  it.each([
    ['draft', 'definition', '保存草稿定义'],
    ['draft', 'status', '激活并冻结类型'],
    ['active', 'status', '暂停接收'],
    ['paused', 'status', '恢复接收'],
  ])(
    'keeps cancelled type %s %s unknown until explicit catalogue review',
    async (status, target, label) => {
      const { calls, handlers, user } = fixture('/data-types', typeManager);
      const current = {
        ...dtype,
        status,
        frozen_at: status === 'draft' ? null : row.created_at,
      };
      handlers.set('get /data-types', () =>
        ok({ items: [current], total: 1, page: 1, page_size: 20 }),
      );
      handlers.set(`put /data-types/${tid}/${target}`, () => {
        throw new CanceledError('synthetic cancellation');
      });
      await user.click(
        await screen.findByRole('button', {
          name: `Data type · ${status} · 版本1`,
        }),
      );
      const confirmation = '确认当前版本、去重范围和本次状态变更影响';
      expect(
        (screen.getByRole('button', { name: label }) as HTMLButtonElement)
          .disabled,
      ).toBe(true);
      await user.click(screen.getByLabelText(confirmation));
      await user.click(screen.getByRole('button', { name: label }));
      await screen.findByText('结果未知，请刷新目录核对，禁止直接重复写入。');
      expect(screen.queryByLabelText(confirmation)).toBeNull();
      expect(screen.queryByLabelText('修订草稿定义')).toBeNull();
      expect(screen.queryByRole('button', { name: label })).toBeNull();
      const writes = calls.filter((v) => v.method === 'put');
      expect(writes).toHaveLength(1);
      expect(JSON.parse(writes[0]?.data as string).expected_revision).toBe(1);
      await user.click(screen.getByRole('button', { name: '刷新类型目录' }));
      await user.click(
        await screen.findByRole('button', {
          name: `Data type · ${status} · 版本1`,
        }),
      );
      expect(
        (screen.getByLabelText(confirmation) as HTMLInputElement).checked,
      ).toBe(false);
      expect(
        (screen.getByRole('button', { name: label }) as HTMLButtonElement)
          .disabled,
      ).toBe(true);
      if (status !== 'draft')
        expect(screen.queryByLabelText('修订草稿定义')).toBeNull();
      expect(calls.filter((v) => v.method === 'put')).toHaveLength(1);
    },
  );

  it('does not provide an assistant to a catalogue-only user', async () => {
    const { user } = fixture('/data-types');
    await user.click(
      await screen.findByRole('button', { name: 'Data type · draft · 版本1' }),
    );
    await screen.findByRole('heading', { name: '类型定义：Data type' });
    expect(screen.queryByRole('button', { name: '打开配置助手' })).toBeNull();
    expect(screen.queryByLabelText('修订草稿定义')).toBeNull();
  });

  it('previews a guided definition without writing, requires low-sensitivity and resets creation confirmation', async () => {
    const { calls, handlers, user } = fixture('/data-types', typeManager);
    await user.type(await screen.findByLabelText('类型代码'), 'dataset');
    await user.type(screen.getByLabelText('类型名称'), 'Data type');
    const raw = screen.getByLabelText('类型定义（JSON对象）');
    const original = '{"mode":"content","scope":"owner"}';
    await user.click(raw);
    await user.paste(original);
    await user.click(screen.getByLabelText(creationConfirmation));
    expect(screen.queryByRole('region', { name: '类型配置助手' })).toBeNull();
    await user.click(screen.getByRole('button', { name: '打开配置助手' }));
    const assistant = within(
      screen.getByRole('region', { name: '类型配置助手' }),
    );
    for (const name of ['去重方式', '去重范围']) {
      const select = assistant.getByLabelText(name) as HTMLSelectElement;
      expect(select.labels?.[0]?.textContent).toBe(name);
      expect(select.labels?.[0]?.contains(select)).toBe(false);
    }
    await user.selectOptions(assistant.getByLabelText('去重方式'), 'fields');
    await user.selectOptions(assistant.getByLabelText('去重范围'), 'owner');
    await user.click(assistant.getByRole('button', { name: '添加判重字段' }));
    await user.type(assistant.getByLabelText('判重字段路径 1'), '/key{Enter}');
    await user.click(assistant.getByRole('button', { name: '添加字段校验' }));
    await user.type(assistant.getByLabelText('校验字段路径 1'), '/key');
    await user.click(assistant.getByLabelText('字符串'));
    await user.click(assistant.getByRole('button', { name: '添加查询投影' }));
    await user.type(assistant.getByLabelText('投影代码 1'), 'label');
    await user.type(assistant.getByLabelText('投影字段路径 1'), '/label');
    await user.click(assistant.getByRole('button', { name: '生成JSON预览' }));
    expect(assistant.getByRole('alert').textContent).toContain('明确确认低敏');
    expect(assistant.queryByLabelText('定义预览')).toBeNull();
    await user.click(
      assistant.getByLabelText('投影 1 已确认低敏，不含密码、Token或API Key'),
    );
    await user.click(assistant.getByRole('button', { name: '生成JSON预览' }));
    const generated = assistant.getByLabelText('定义预览').textContent ?? '';
    expect(JSON.parse(generated)).toEqual({
      mode: 'fields',
      scope: 'owner',
      canonical_version: 'jcs-1',
      pointers: ['/key'],
      fields: [
        {
          pointer: '/key',
          kinds: ['string'],
          required: true,
          min_length: 0,
          max_length: 65536,
        },
      ],
      projections: [
        { code: 'label', pointer: '/label', low_sensitivity: true },
      ],
    });
    expect((raw as HTMLTextAreaElement).value).toBe(original);
    expect(
      (
        assistant.getByRole('button', {
          name: '填入JSON草稿',
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    expect(
      calls.filter(
        (v) =>
          ['post', 'put'].includes(v.method ?? '') &&
          v.url?.startsWith('/data-types'),
      ),
    ).toHaveLength(0);
    await user.click(
      assistant.getByLabelText('已核对预览，确认替换当前JSON草稿'),
    );
    await user.click(assistant.getByRole('button', { name: '填入JSON草稿' }));
    expect((raw as HTMLTextAreaElement).value).toBe(generated);
    expect(document.activeElement).toBe(
      screen.getByRole('button', { name: '打开配置助手' }),
    );
    expect(
      (screen.getByLabelText(creationConfirmation) as HTMLInputElement).checked,
    ).toBe(false);
    await user.click(screen.getByRole('button', { name: '创建草稿' }));
    await screen.findByText('请确认去重范围及冻结规则');
    expect(
      calls.some((v) => v.method === 'post' && v.url === '/data-types'),
    ).toBe(false);
    handlers.set('post /data-types', (config) => ({
      status: 201,
      data: { ...dtype, definition: JSON.parse(config.data).definition },
    }));
    await user.click(screen.getByLabelText(creationConfirmation));
    await user.click(screen.getByRole('button', { name: '创建草稿' }));
    await screen.findByText(`草稿已创建：${tid}`);
    const writes = calls.filter(
      (v) =>
        ['post', 'put'].includes(v.method ?? '') &&
        v.url?.startsWith('/data-types'),
    );
    expect(writes).toHaveLength(1);
    expect(JSON.parse(writes[0]?.data)).toEqual({
      code: 'dataset',
      name: 'Data type',
      definition: JSON.parse(generated),
    });
  });

  it('invalidates a preview after option edits, raw editing and closing without replacing the raw definition', async () => {
    const { user, calls } = fixture('/data-types', typeManager);
    await user.click(
      await screen.findByRole('button', { name: '打开配置助手' }),
    );
    await user.selectOptions(screen.getByLabelText('去重方式'), 'content');
    await user.selectOptions(screen.getByLabelText('去重范围'), 'owner');
    await user.click(screen.getByRole('button', { name: '生成JSON预览' }));
    await user.click(screen.getByLabelText('已核对预览，确认替换当前JSON草稿'));
    await user.selectOptions(screen.getByLabelText('去重范围'), 'type');
    expect(screen.queryByLabelText('定义预览')).toBeNull();
    await user.click(screen.getByRole('button', { name: '生成JSON预览' }));
    expect(
      (
        screen.getByLabelText(
          '已核对预览，确认替换当前JSON草稿',
        ) as HTMLInputElement
      ).checked,
    ).toBe(false);
    await user.click(screen.getByLabelText('类型定义（JSON对象）'));
    await user.paste('{"mode":"content","scope":"owner"}');
    expect(screen.queryByRole('region', { name: '类型配置助手' })).toBeNull();
    expect(screen.queryByLabelText('定义预览')).toBeNull();
    await user.click(screen.getByRole('button', { name: '打开配置助手' }));
    expect((screen.getByLabelText('去重方式') as HTMLSelectElement).value).toBe(
      '',
    );
    await user.selectOptions(screen.getByLabelText('去重方式'), 'content');
    await user.click(
      screen.getByRole('button', { name: '关闭并清空配置助手' }),
    );
    await user.click(screen.getByRole('button', { name: '打开配置助手' }));
    expect((screen.getByLabelText('去重方式') as HTMLSelectElement).value).toBe(
      '',
    );
    expect(
      calls.some((v) => v.method === 'post' && v.url === '/data-types'),
    ).toBe(false);
  });

  it('fills a draft revision without saving or activating and requires the original version confirmation again', async () => {
    const { user, handlers, calls } = fixture('/data-types', typeManager);
    await user.click(
      await screen.findByRole('button', { name: 'Data type · draft · 版本1' }),
    );
    const section = screen
      .getByRole('heading', { name: '类型定义：Data type' })
      .closest('section');
    if (!section) throw new Error('Missing draft detail');
    const detail = within(section);
    const confirm = detail.getByLabelText(
      '确认当前版本、去重范围和本次状态变更影响',
    );
    await user.click(confirm);
    await user.click(detail.getByRole('button', { name: '打开配置助手' }));
    await user.selectOptions(detail.getByLabelText('去重方式'), 'content');
    await user.selectOptions(detail.getByLabelText('去重范围'), 'type');
    await user.click(detail.getByRole('button', { name: '生成JSON预览' }));
    const generated = detail.getByLabelText('定义预览').textContent ?? '';
    await user.click(detail.getByLabelText('已核对预览，确认替换当前JSON草稿'));
    await user.click(detail.getByRole('button', { name: '填入JSON草稿' }));
    expect((confirm as HTMLInputElement).checked).toBe(false);
    expect(
      (
        detail.getByRole('button', {
          name: '保存草稿定义',
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(true);
    expect(
      (detail.getByLabelText('修订草稿定义') as HTMLTextAreaElement).value,
    ).toBe(generated);
    expect(calls.some((v) => v.method === 'put')).toBe(false);
    handlers.set(`put /data-types/${tid}/definition`, () =>
      ok({ ...dtype, revision: 2, definition: JSON.parse(generated) }),
    );
    await user.click(confirm);
    await user.click(detail.getByRole('button', { name: '保存草稿定义' }));
    await waitFor(() =>
      expect(calls.filter((v) => v.method === 'put')).toHaveLength(1),
    );
    expect(JSON.parse(calls.find((v) => v.method === 'put')?.data)).toEqual({
      expected_revision: 1,
      definition: JSON.parse(generated),
    });
  });

  it.each(['active', 'paused'] as const)(
    'does not offer definition editing for a frozen %s type',
    async (status) => {
      const { handlers, user } = fixture('/data-types', typeManager);
      handlers.set('get /data-types', () =>
        ok({
          items: [{ ...dtype, status, frozen_at: row.created_at }],
          total: 1,
          page: 1,
          page_size: 20,
        }),
      );
      await user.click(
        await screen.findByRole('button', {
          name: `Data type · ${status} · 版本1`,
        }),
      );
      const section = screen
        .getByRole('heading', { name: '类型定义：Data type' })
        .closest('section');
      if (!section) throw new Error('Missing frozen detail');
      expect(
        within(section).queryByRole('button', { name: '打开配置助手' }),
      ).toBeNull();
      expect(within(section).queryByLabelText('修订草稿定义')).toBeNull();
    },
  );

  it('clears a local preview after management permission is reduced and never caches it', async () => {
    const { user, handlers, calls, application } = fixture(
      '/data-types',
      typeManager,
    );
    await user.click(
      await screen.findByRole('button', { name: '打开配置助手' }),
    );
    await user.selectOptions(screen.getByLabelText('去重方式'), 'fields');
    await user.selectOptions(screen.getByLabelText('去重范围'), 'owner');
    await user.click(screen.getByRole('button', { name: '添加判重字段' }));
    await user.type(
      screen.getByLabelText('判重字段路径 1'),
      '/local-preview-only',
    );
    await user.click(screen.getByRole('button', { name: '生成JSON预览' }));
    expect(screen.getByLabelText('定义预览').textContent).toContain(
      '/local-preview-only',
    );
    expect(
      JSON.stringify(
        application.queries
          .getQueryCache()
          .getAll()
          .map((v) => v.state.data),
      ),
    ).not.toContain('/local-preview-only');
    expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
    handlers.set('get /me', () => ok(profile));
    await user.click(screen.getByRole('button', { name: '更新权限' }));
    await waitFor(() =>
      expect(screen.queryByRole('button', { name: '打开配置助手' })).toBeNull(),
    );
    expect(screen.queryByLabelText('定义预览')).toBeNull();
    expect(
      calls.some((v) => v.method === 'post' && v.url === '/data-types'),
    ).toBe(false);
  });

  it('browses a bounded type catalogue and selects without submitting or clearing payload', async () => {
    const { calls, handlers, user } = fixture();
    await screen.findByLabelText('类型编号');
    const submission = (
      screen.getByLabelText('提交编号（请保留用于核对）') as HTMLInputElement
    ).value;
    await user.type(screen.getByLabelText('类型编号'), tid);
    await user.click(screen.getByLabelText('数据内容（JSON对象）'));
    await user.paste('{"value":1}');
    expect(calls.some((v) => v.url === '/data-types')).toBe(false);
    handlers.set('get /data-types', (config) =>
      ok({
        items:
          config.params.page === 1
            ? [dtype]
            : [{ ...dtype, id: other, name: 'Second type' }],
        total: 21,
        page: config.params.page,
        page_size: 20,
      }),
    );
    await user.click(screen.getByRole('button', { name: '从目录选择类型' }));
    await screen.findByRole('button', {
      name: '选择：Data type · dataset · 草稿',
    });
    await user.click(
      within(
        screen.getByRole('navigation', { name: '可选类型分页' }),
      ).getByRole('button', { name: '下一页' }),
    );
    await screen.findByRole('button', {
      name: '选择：Second type · dataset · 草稿',
    });
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-records'),
    ).toHaveLength(0);
    await user.click(
      screen.getByRole('button', {
        name: '选择：Second type · dataset · 草稿',
      }),
    );
    expect(screen.queryByRole('region', { name: '选择数据类型' })).toBeNull();
    expect((screen.getByLabelText('类型编号') as HTMLInputElement).value).toBe(
      other,
    );
    expect(
      (screen.getByLabelText('数据内容（JSON对象）') as HTMLTextAreaElement)
        .value,
    ).toBe('{"value":1}');
    expect(
      (screen.getByLabelText('提交编号（请保留用于核对）') as HTMLInputElement)
        .value,
    ).toBe(submission);
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-records'),
    ).toHaveLength(0);
    const pages = calls.filter((v) => v.url === '/data-types');
    // StrictMode may cancel the initial observer's read and mount it again.
    // Only cancelled reads may repeat; the live requests remain page-bounded.
    expect(
      pages.filter((v) => !v.signal?.aborted).map((v) => v.params),
    ).toEqual([
      { page: 1, page_size: 20 },
      { page: 2, page_size: 20 },
    ]);
  });

  it('hides stale type choices during refresh and retains manual input after a failure', async () => {
    const { handlers, user, calls } = fixture();
    await user.type(await screen.findByLabelText('类型编号'), tid);
    await user.click(screen.getByRole('button', { name: '从目录选择类型' }));
    await screen.findByRole('button', {
      name: '选择：Data type · dataset · 草稿',
    });
    let finish!: (reply: Reply) => void;
    handlers.set(
      'get /data-types',
      () =>
        new Promise<Reply>((resolve) => {
          finish = resolve;
        }),
    );
    await user.click(screen.getByRole('button', { name: '刷新可选类型' }));
    await screen.findByText('正在读取可选类型…');
    expect(
      screen.queryByRole('button', {
        name: '选择：Data type · dataset · 草稿',
      }),
    ).toBeNull();
    await act(async () =>
      finish({ status: 503, data: { error_code: 'DATA_UNAVAILABLE' } }),
    );
    await waitFor(() =>
      expect(screen.queryByText('正在读取可选类型…')).toBeNull(),
    );
    expect(
      screen.queryByRole('button', {
        name: '选择：Data type · dataset · 草稿',
      }),
    ).toBeNull();
    expect((screen.getByLabelText('类型编号') as HTMLInputElement).value).toBe(
      tid,
    );
    handlers.set('get /data-types', () =>
      ok({ items: [dtype], total: 1, page: 1, page_size: 20 }),
    );
    await user.click(screen.getByRole('button', { name: '刷新可选类型' }));
    await screen.findByRole('button', {
      name: '选择：Data type · dataset · 草稿',
    });
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-records'),
    ).toHaveLength(0);
  });

  it.each(['action', 'range'])(
    'keeps manual entry without loading types when the catalogue %s is missing',
    async (missing) => {
      const { calls } = fixture('/data', {
        ...profile,
        actions:
          missing === 'action'
            ? profile.actions.filter((v) => v !== 'data.type.read')
            : profile.actions,
        ranges:
          missing === 'range'
            ? { ...profile.ranges, 'data.type.read': [] }
            : profile.ranges,
      });
      await screen.findByLabelText('类型编号');
      expect(
        screen.queryByRole('button', { name: '从目录选择类型' }),
      ).toBeNull();
      expect(calls.some((v) => v.url === '/data-types')).toBe(false);
    },
  );

  it('discards late catalogue choices after authority reduction', async () => {
    const { handlers, user, application } = fixture();
    await screen.findByLabelText('类型编号');
    let finish!: (reply: Reply) => void;
    handlers.set(
      'get /data-types',
      () =>
        new Promise<Reply>((resolve) => {
          finish = resolve;
        }),
    );
    await user.click(screen.getByRole('button', { name: '从目录选择类型' }));
    await screen.findByText('正在读取可选类型…');
    handlers.set('get /me', () =>
      ok({
        ...profile,
        actions: profile.actions.filter((v) => v !== 'data.type.read'),
      }),
    );
    await user.click(screen.getByRole('button', { name: '更新权限' }));
    await waitFor(() =>
      expect(
        screen.queryByRole('button', { name: '从目录选择类型' }),
      ).toBeNull(),
    );
    await act(async () =>
      finish(ok({ items: [dtype], total: 1, page: 1, page_size: 20 })),
    );
    expect(screen.queryByRole('region', { name: '选择数据类型' })).toBeNull();
    expect(
      application.queries
        .getQueryCache()
        .getAll()
        .filter((v) => v.queryKey.includes('type-picker') && v.state.data),
    ).toHaveLength(0);
  });

  it('fills a fresh seven-day draft without querying or changing applied filters', async () => {
    const { calls, handlers, user } = fixture();
    await screen.findByText('尚未查询统计。');
    const from = screen.getByLabelText('统计开始时间（含时区）');
    const to = screen.getByLabelText('统计结束时间（含时区）');
    const type = screen.getByLabelText('统计类型编号（可选）');
    const statisticCalls = () =>
      calls.filter((v) => v.url === '/data-statistics/records');
    await user.clear(from);
    await user.type(from, '2026-01-01T00:00:00Z');
    await user.clear(to);
    await user.type(to, '2026-01-02T00:00:00Z');
    await user.type(type, tid);
    handlers.set('get /data-statistics/records', (config) =>
      ok({
        scope: 'self',
        created_from: config.params.created_from,
        created_to: config.params.created_to,
        as_of: new Date().toISOString(),
        counts: { total: 1 },
      }),
    );
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await screen.findByLabelText('统计结果');
    const original = screen.getByLabelText('统计结果').textContent;
    await user.clear(type);
    await user.type(type, other);
    const before = Date.now();
    await user.click(
      screen.getByRole('button', { name: '填入最近7天（截至现在）' }),
    );
    const end = Date.parse((to as HTMLInputElement).value);
    expect(end).toBeGreaterThanOrEqual(before);
    expect(end).toBeLessThanOrEqual(Date.now());
    expect(end - Date.parse((from as HTMLInputElement).value)).toBe(
      7 * 86400000,
    );
    expect((type as HTMLInputElement).value).toBe(other);
    expect(statisticCalls()).toHaveLength(1);
    expect(screen.getByLabelText('统计结果').textContent).toBe(original);
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await waitFor(() =>
      expect(screen.getByLabelText('统计结果').textContent).toContain(
        `已应用统计类型：${other}`,
      ),
    );
    expect(statisticCalls()).toHaveLength(2);
    const selected = statisticCalls()[1];
    if (!selected) throw new Error('Missing explicit statistic query');
    expect(selected.params.type_id).toBe(other);
    expect(Date.parse(selected.params.created_to)).toBe(end);
  });

  it('keeps an administrator applied owner visible while editing a new draft', async () => {
    const { handlers, user } = fixture('/data', {
      ...profile,
      role: 'admin',
      ranges: { ...profile.ranges, 'data.read': ['all'] },
    });
    await screen.findByText('尚未查询统计。');
    const owner = screen.getByLabelText('统计提交者编号（可选）');
    await user.type(owner, id);
    handlers.set('get /data-statistics/records', (config) =>
      ok({
        scope: config.params.owner_id ? 'self' : 'all',
        created_from: config.params.created_from,
        created_to: config.params.created_to,
        as_of: new Date().toISOString(),
        counts: { total: 0 },
      }),
    );
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await screen.findByLabelText('统计结果');
    await user.clear(owner);
    await user.click(
      screen.getByRole('button', { name: '填入最近7天（截至现在）' }),
    );
    expect(screen.getByLabelText('统计结果').textContent).toContain(
      `已应用统计提交者：${id}`,
    );
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await waitFor(() =>
      expect(screen.getByLabelText('统计结果').textContent).toContain(
        '已应用统计提交者：未指定（限当前授权范围）',
      ),
    );
    expect(screen.getByLabelText('统计结果').textContent).toContain(
      '当前获准全部范围',
    );
  });

  it('discards a late statistic result after the known authority is reduced', async () => {
    const { handlers, user, application } = fixture();
    await screen.findByText('尚未查询统计。');
    let finish!: (reply: Reply) => void;
    let selected!: Record<string, string>;
    handlers.set('get /data-statistics/records', (config) => {
      selected = config.params;
      return new Promise<Reply>((resolve) => {
        finish = resolve;
      });
    });
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await screen.findByText('正在读取统计…');
    handlers.set('get /me', () =>
      ok({ ...profile, actions: ['profile.read'] }),
    );
    await user.click(screen.getByRole('button', { name: '更新权限' }));
    await screen.findByText('当前账号没有数据查看或接收权限。');
    await act(async () =>
      finish(
        ok({
          scope: 'self',
          created_from: selected.created_from,
          created_to: selected.created_to,
          as_of: new Date().toISOString(),
          counts: { total: 999 },
        }),
      ),
    );
    expect(screen.queryByLabelText('统计结果')).toBeNull();
    expect(
      application.queries
        .getQueryCache()
        .getAll()
        .filter(
          (query) =>
            query.queryKey.includes('statistics') &&
            query.state.data !== undefined,
        ),
    ).toHaveLength(0);
  });
  it('requires an explicit bounded statistic query and hides old results during refresh and failure', async () => {
    const { calls, handlers, user } = fixture();
    await screen.findByText('尚未查询统计。');
    expect(calls.some((v) => v.url?.startsWith('/data-statistics'))).toBe(
      false,
    );
    handlers.set('get /data-statistics/records', (config) =>
      ok({
        scope: 'self',
        created_from: config.params.created_from,
        created_to: config.params.created_to,
        as_of: new Date().toISOString(),
        counts: { total: 0 },
      }),
    );
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await screen.findByLabelText('统计结果');
    expect(screen.getByLabelText('统计结果').textContent).toContain('合计0');
    const count = calls.filter(
      (v) => v.url === '/data-statistics/records',
    ).length;
    await user.clear(screen.getByLabelText('统计开始时间（含时区）'));
    await user.type(
      screen.getByLabelText('统计开始时间（含时区）'),
      '2020-01-01T00:00:00Z',
    );
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await screen.findByText(/时间窗口须大于零且不超过31天/);
    expect(
      calls.filter((v) => v.url === '/data-statistics/records'),
    ).toHaveLength(count);
    const previous = calls.filter(
      (v) => v.url === '/data-statistics/records',
    )[0]?.params as { created_from: string };
    await user.clear(screen.getByLabelText('统计开始时间（含时区）'));
    await user.type(
      screen.getByLabelText('统计开始时间（含时区）'),
      previous.created_from,
    );
    let finish!: (reply: Reply) => void;
    handlers.set(
      'get /data-statistics/records',
      () =>
        new Promise<Reply>((resolve) => {
          finish = resolve;
        }),
    );
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await screen.findByText('正在读取统计…');
    expect(screen.queryByLabelText('统计结果')).toBeNull();
    await act(async () =>
      finish({ status: 503, data: { error_code: 'DATA_UNAVAILABLE' } }),
    );
    await screen.findByRole('alert');
    expect(screen.queryByLabelText('统计结果')).toBeNull();
  });
  it('clears statistics after a known permission change and rejects a mismatched scope response', async () => {
    const { handlers, user } = fixture();
    await screen.findByText('尚未查询统计。');
    handlers.set('get /data-statistics/records', (config) =>
      ok({
        scope: 'all',
        created_from: config.params.created_from,
        created_to: config.params.created_to,
        as_of: new Date().toISOString(),
        counts: { total: 12 },
      }),
    );
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await screen.findByRole('alert');
    expect(screen.queryByLabelText('统计结果')).toBeNull();
    handlers.set('get /data-statistics/records', (config) =>
      ok({
        scope: 'self',
        created_from: config.params.created_from,
        created_to: config.params.created_to,
        as_of: new Date().toISOString(),
        counts: { total: 7 },
      }),
    );
    await user.click(screen.getByRole('button', { name: '查询统计' }));
    await screen.findByLabelText('统计结果');
    handlers.set('get /me', () =>
      ok({ ...profile, actions: ['profile.read'] }),
    );
    await user.click(screen.getByRole('button', { name: '更新权限' }));
    await screen.findByText('当前账号没有数据查看或接收权限。');
    expect(screen.queryByLabelText('统计结果')).toBeNull();
  });
  it('keeps draft filters separate and resets inputs, applied filters and pagination without writes', async () => {
    const { calls, handlers, user } = fixture();
    handlers.set('get /data-records', (config) =>
      ok({
        items: [row],
        total: config.params.type_id ? 23 : 41,
        page: config.params.page,
        page_size: 20,
      }),
    );
    await screen.findByText(/当前筛选匹配41项数据记录/);
    await user.click(screen.getByRole('button', { name: '下一页' }));
    await screen.findByText('第2页 · 共41项');
    const count = calls.filter((v) => v.url === '/data-records').length;
    await user.type(screen.getByLabelText('筛选类型编号'), tid);
    expect(calls.filter((v) => v.url === '/data-records')).toHaveLength(count);
    expect(screen.getByText('已应用筛选：无附加条件。')).toBeTruthy();
    await user.click(screen.getByRole('button', { name: '查询记录' }));
    await screen.findByText(/当前筛选匹配23项数据记录/);
    expect(screen.getByText('第1页 · 共23项')).toBeTruthy();
    expect(screen.getByText(`已应用类型编号：${tid}`)).toBeTruthy();
    await user.type(screen.getByLabelText('核对提交编号'), 'invalid');
    await user.click(screen.getByRole('button', { name: '查询记录' }));
    await screen.findByText(/编号或时间格式有误/);
    expect(screen.getByText(`已应用类型编号：${tid}`)).toBeTruthy();
    await user.click(screen.getByRole('button', { name: '重置记录筛选' }));
    await screen.findByText(/当前筛选匹配41项数据记录/);
    expect(
      (screen.getByLabelText('筛选类型编号') as HTMLInputElement).value,
    ).toBe('');
    expect(
      (screen.getByLabelText('核对提交编号') as HTMLInputElement).value,
    ).toBe('');
    expect(screen.queryByText(/编号或时间格式有误/)).toBeNull();
    expect(screen.getByText('第1页 · 共41项')).toBeTruthy();
    expect(
      calls.filter((v) => v.url === '/data-records').at(-1)?.params,
    ).toEqual({ page: 1, page_size: 20 });
    expect(
      calls.some((v) => v.method !== 'get' && !v.url?.startsWith('/auth/')),
    ).toBe(false);
  });
  it('hides an old count during refresh and failure, and displays a successful zero count', async () => {
    const { handlers, user } = fixture();
    await screen.findByText(/当前筛选匹配1项数据记录/);
    let finish!: (reply: Reply) => void;
    handlers.set(
      'get /data-records',
      () =>
        new Promise<Reply>((resolve) => {
          finish = resolve;
        }),
    );
    await user.click(screen.getByRole('button', { name: '刷新数据记录' }));
    expect(screen.queryByText(/当前筛选匹配\d+项数据记录/)).toBeNull();
    await act(async () =>
      finish({ status: 503, data: { error_code: 'data_unavailable' } }),
    );
    await screen.findByRole('alert');
    expect(screen.queryByText(/当前筛选匹配\d+项数据记录/)).toBeNull();
    handlers.set('get /data-records', () =>
      ok({ items: [], total: 0, page: 1, page_size: 20 }),
    );
    await user.click(screen.getByRole('button', { name: '刷新数据记录' }));
    await screen.findByText(/当前筛选匹配0项数据记录/);
    expect(screen.getByText('查询范围：仅当前账号提交的记录。')).toBeTruthy();
  });
  it('denies direct data route without action and does not request metadata', async () => {
    const { calls } = fixture('/data', {
      ...profile,
      actions: ['profile.read'],
    });
    await screen.findByText('当前账号没有数据查看或接收权限。');
    expect(calls.some((v) => v.url?.startsWith('/data-records'))).toBe(false);
    expect(screen.queryByRole('link', { name: '数据中心' })).toBeNull();
  });
  it('reads only metadata by default and clears original DOM/cache/storage on hiding', async () => {
    const { calls, handlers, application, user } = fixture(`/data/${rid}`);
    handlers.set(`get /data-records/${rid}/payload`, () =>
      ok({ password: 'synthetic-data-secret' }),
    );
    await screen.findByRole('button', { name: '查看数据原文' });
    expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(false);
    await user.click(screen.getByRole('button', { name: '查看数据原文' }));
    await screen.findByLabelText('数据原文');
    expect(screen.getByLabelText('数据原文').textContent).toContain(
      'synthetic-data-secret',
    );
    expect(
      JSON.stringify(
        application.queries
          .getQueryCache()
          .getAll()
          .map((v) => v.state.data),
      ),
    ).not.toContain('synthetic-data-secret');
    expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
    expect(
      JSON.stringify({ ...localStorage, ...sessionStorage }),
    ).not.toContain('synthetic-data-secret');
    await user.click(screen.getByRole('button', { name: '隐藏并清除原文' }));
    expect(screen.queryByLabelText('数据原文')).toBeNull();
    expect(document.body.textContent).not.toContain('synthetic-data-secret');
    await user.click(screen.getByRole('button', { name: '查看数据原文' }));
    await screen.findByLabelText('数据原文');
    expect(calls.filter((v) => v.url?.endsWith('/payload'))).toHaveLength(2);
  });
  it('does not offer foreign originals to an administrator', async () => {
    const admin = {
      ...profile,
      role: 'admin' as const,
      ranges: { ...profile.ranges, 'data.read': ['all' as const] },
    };
    const { handlers, calls } = fixture(`/data/${rid}`, admin);
    handlers.set(`get /data-records/${rid}`, () =>
      ok({ ...row, owner_id: other }),
    );
    await screen.findByText(`提交者：${other}`);
    expect(screen.queryByRole('button', { name: '查看数据原文' })).toBeNull();
    expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(false);
  });
  it('shows authorized foreign metadata in an administrator list without loading originals', async () => {
    const admin = {
      ...profile,
      role: 'admin' as const,
      ranges: { ...profile.ranges, 'data.read': ['all' as const] },
    };
    const { handlers, calls } = fixture('/data', admin);
    handlers.set('get /data-records', () =>
      ok({
        items: [row, { ...row, id: other, owner_id: other }],
        total: 2,
        page: 1,
        page_size: 20,
      }),
    );
    await screen.findByRole('link', { name: rid });
    await screen.findByRole('link', { name: other });
    expect(calls.some((v) => v.url?.endsWith('/payload'))).toBe(false);
  });
  it('discards a late original after navigating to another record', async () => {
    const { handlers, user } = fixture(`/data/${rid}`);
    let release!: (value: Reply) => void;
    handlers.set(
      `get /data-records/${rid}/payload`,
      () =>
        new Promise((resolve) => {
          release = resolve;
        }),
    );
    await user.click(
      await screen.findByRole('button', { name: '查看数据原文' }),
    );
    await waitFor(() => expect(release).toBeTypeOf('function'));
    await user.click(screen.getByRole('button', { name: '测试切换记录' }));
    await screen.findByText(`记录编号：${other}`);
    await act(async () => {
      release(ok({ password: 'late-synthetic-secret' }));
    });
    expect(document.body.textContent).not.toContain('late-synthetic-secret');
    expect(screen.queryByLabelText('数据原文')).toBeNull();
  });
  it('clears input on unknown write, performs no replay and recovers own submission', async () => {
    const { calls, handlers, user } = fixture();
    handlers.set('post /data-records', () => {
      throw new Error('synthetic network interruption');
    });
    await screen.findByLabelText('类型编号');
    const submission = (
      screen.getByLabelText('提交编号（请保留用于核对）') as HTMLInputElement
    ).value;
    await user.type(screen.getByLabelText('类型编号'), tid);
    // Paste-sized input avoids interpreting JSON braces as keyboard commands.
    await user.click(screen.getByLabelText('数据内容（JSON对象）'));
    await user.paste('{"password":"synthetic-submit-secret"}');
    await user.click(screen.getByRole('button', { name: '提交数据' }));
    await screen.findByRole('button', { name: '核对提交结果' });
    expect(screen.queryByLabelText('数据内容（JSON对象）')).toBeNull();
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-records'),
    ).toHaveLength(1);
    handlers.set('get /data-records', () =>
      ok({
        items: [{ ...row, submission_id: submission }],
        total: 1,
        page: 1,
        page_size: 20,
      }),
    );
    await user.click(screen.getByRole('button', { name: '核对提交结果' }));
    await screen.findByText('已找到该提交编号对应的记录。');
    const query = calls
      .filter((v) => v.method === 'get' && v.url === '/data-records')
      .find(
        (v) =>
          (v.params as Record<string, string>).submission_id === submission,
      );
    expect(query?.params).toMatchObject({
      owner_id: id,
      submission_id: submission,
    });
    expect(document.body.textContent).not.toContain('synthetic-submit-secret');
    expect(
      calls.filter((v) => v.method === 'post' && v.url === '/data-records'),
    ).toHaveLength(1);
  });
  it('keeps readonly type catalog and requires explicit confirmation for configuration', async () => {
    const { calls } = fixture('/data-types');
    await screen.findByRole('button', { name: 'Data type · draft · 版本1' });
    expect(screen.queryByRole('button', { name: '创建草稿' })).toBeNull();
    expect(
      calls.some((v) => v.method === 'post' && v.url === '/data-types'),
    ).toBe(false);
  });
});

it('clears pending submit input and prevents duplicate POST or implicit metadata read', async () => {
  const { calls, handlers, user } = fixture('/data', {
    ...profile,
    actions: ['profile.read', 'data.submit'],
  });
  let release!: (value: Reply) => void;
  handlers.set(
    'post /data-records',
    () =>
      new Promise((resolve) => {
        release = resolve;
      }),
  );
  await screen.findByLabelText('类型编号');
  const submission = (
    screen.getByLabelText('提交编号（请保留用于核对）') as HTMLInputElement
  ).value;
  await user.type(screen.getByLabelText('类型编号'), tid);
  await user.click(screen.getByLabelText('数据内容（JSON对象）'));
  await user.paste('{"password":"pending-sensitive"}');
  await user.dblClick(screen.getByRole('button', { name: '提交数据' }));
  await waitFor(() => expect(release).toBeTypeOf('function'));
  expect(
    (screen.getByLabelText('数据内容（JSON对象）') as HTMLTextAreaElement)
      .value,
  ).toBe('');
  expect(
    calls.filter((v) => v.method === 'post' && v.url === '/data-records'),
  ).toHaveLength(1);
  await act(async () =>
    release({ status: 201, data: { ...row, submission_id: submission } }),
  );
  await screen.findByText('数据已接收，未执行数据领取。');
  expect(
    calls.some((v) => v.method === 'get' && v.url === '/data-records'),
  ).toBe(false);
});
it('reports duplicate rejection without marking it as stored or issuing another write', async () => {
  const { calls, handlers, user } = fixture();
  handlers.set('post /data-records', () => ({
    status: 409,
    data: { error_code: 'DATA_DUPLICATE' },
  }));
  await user.type(await screen.findByLabelText('类型编号'), tid);
  await user.click(screen.getByLabelText('数据内容（JSON对象）'));
  await user.paste('{"account":"duplicate"}');
  await user.click(screen.getByRole('button', { name: '提交数据' }));
  await screen.findByText('重复数据已拒绝，未覆盖或领取已有记录。');
  expect(screen.queryByText('数据已接收，未执行数据领取。')).toBeNull();
  expect(
    calls.filter((v) => v.method === 'post' && v.url === '/data-records'),
  ).toHaveLength(1);
});
it('requires explicit type confirmation and sends expected revision for activation', async () => {
  const superProfile = {
    ...profile,
    role: 'super_admin' as const,
    actions: [...profile.actions, 'data.type.manage'],
    ranges: { ...profile.ranges, 'data.type.manage': ['all' as const] },
  };
  const { handlers, calls, user } = fixture('/data-types', superProfile);
  handlers.set(`put /data-types/${tid}/status`, () =>
    ok({ ...dtype, status: 'active', revision: 2, frozen_at: row.created_at }),
  );
  await user.click(
    await screen.findByRole('button', { name: 'Data type · draft · 版本1' }),
  );
  expect(
    (
      screen.getByRole('button', {
        name: '激活并冻结类型',
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  await user.click(
    screen.getByLabelText('确认当前版本、去重范围和本次状态变更影响'),
  );
  await user.click(screen.getByRole('button', { name: '激活并冻结类型' }));
  await waitFor(() => expect(calls.some((v) => v.method === 'put')).toBe(true));
  const call = calls.find((v) => v.method === 'put');
  expect(JSON.parse(call?.data as string)).toEqual({
    expected_revision: 1,
    status: 'active',
  });
});
it('does not place invalid filter text in API query URLs', async () => {
  const { calls, user } = fixture();
  await user.type(
    await screen.findByLabelText('核对提交编号'),
    'invalid-sensitive-filter',
  );
  const count = calls.filter((v) => v.url === '/data-records').length;
  await user.click(screen.getByRole('button', { name: '查询记录' }));
  await screen.findByText('编号或时间格式有误；时间须含时区，结束须晚于开始。');
  expect(calls.filter((v) => v.url === '/data-records')).toHaveLength(count);
});
it('clears original and old authority metadata after known permission change', async () => {
  const { handlers, application, user } = fixture(`/data/${rid}`);
  handlers.set(`get /data-records/${rid}/payload`, () =>
    ok({ password: 'authority-sensitive' }),
  );
  await user.click(await screen.findByRole('button', { name: '查看数据原文' }));
  await screen.findByLabelText('数据原文');
  handlers.set('get /me', () => ok({ ...profile, actions: ['profile.read'] }));
  await user.click(screen.getByRole('button', { name: '更新权限' }));
  await screen.findByText('无效记录编号或没有数据查看权限。');
  expect(document.body.textContent).not.toContain('authority-sensitive');
  await waitFor(() =>
    expect(
      application.queries
        .getQueryCache()
        .getAll()
        .filter((v) => v.queryKey[0] === 'data' && v.state.data !== undefined),
    ).toHaveLength(0),
  );
});
it('never selects sensitive data scopes by default in the token form', async () => {
  const tokenProfile = {
    ...profile,
    actions: [...profile.actions, 'token.read', 'token.issue'],
    ranges: {
      ...profile.ranges,
      'token.read': ['self' as const],
      'token.issue': ['self' as const],
    },
  };
  const { handlers, user } = fixture('/tokens', tokenProfile);
  handlers.set(`get /users/${id}/tokens`, () =>
    ok({ items: [], total: 0, page: 1, page_size: 20 }),
  );
  await user.click(await screen.findByRole('button', { name: '签发 Token' }));
  for (const checkbox of screen.getAllByRole('checkbox'))
    expect((checkbox as HTMLInputElement).checked).toBe(false);
  expect(screen.getByLabelText('读取自身数据原文（敏感内容）')).toBeDefined();
});

it('clears displayed original immediately while server logout is still pending', async () => {
  const { handlers, application, user } = fixture(`/data/${rid}`);
  handlers.set(`get /data-records/${rid}/payload`, () =>
    ok({ password: 'logout-sensitive' }),
  );
  let release!: (value: Reply) => void;
  handlers.set(
    'post /auth/logout',
    () =>
      new Promise((resolve) => {
        release = resolve;
      }),
  );
  await user.click(await screen.findByRole('button', { name: '查看数据原文' }));
  await screen.findByLabelText('数据原文');
  await user.click(screen.getByRole('button', { name: '退出登录' }));
  await waitFor(() =>
    expect(document.body.textContent).not.toContain('logout-sensitive'),
  );
  expect(screen.queryByLabelText('数据原文')).toBeNull();
  expect(
    application.queries
      .getQueryCache()
      .getAll()
      .some((v) => v.queryKey[0] === 'data' && v.state.data !== undefined),
  ).toBe(false);
  await waitFor(() => expect(release).toBeTypeOf('function'));
  await act(async () => release(ok({})));
});
it('does not replay an unknown submission when lookup finds no record yet', async () => {
  const { calls, handlers, user } = fixture();
  handlers.set('post /data-records', () => {
    throw new Error('synthetic response loss');
  });
  await user.type(await screen.findByLabelText('类型编号'), tid);
  await user.click(screen.getByLabelText('数据内容（JSON对象）'));
  await user.paste('{"password":"unknown-sensitive"}');
  await user.click(screen.getByRole('button', { name: '提交数据' }));
  await screen.findByRole('button', { name: '核对提交结果' });
  handlers.set('get /data-records', () =>
    ok({ items: [], total: 0, page: 1, page_size: 20 }),
  );
  await user.click(screen.getByRole('button', { name: '核对提交结果' }));
  await screen.findByText(
    '暂未查到记录；旧请求仍可能稍后提交，请稍后再次核对，不要自动重发。',
  );
  expect(
    calls.filter((v) => v.method === 'post' && v.url === '/data-records'),
  ).toHaveLength(1);
  expect(screen.queryByRole('button', { name: '提交数据' })).toBeNull();
});

it('creates draft only after explicit confirmation and preserves raw definition request', async () => {
  const superProfile = {
    ...profile,
    role: 'super_admin' as const,
    actions: [...profile.actions, 'data.type.manage'],
    ranges: { ...profile.ranges, 'data.type.manage': ['all' as const] },
  };
  const { handlers, calls, user } = fixture('/data-types', superProfile);
  handlers.set('post /data-types', () => ({ status: 201, data: dtype }));
  await user.type(await screen.findByLabelText('类型代码'), 'dataset');
  await user.type(screen.getByLabelText('类型名称'), 'Data type');
  await user.click(screen.getByLabelText('类型定义（JSON对象）'));
  await user.paste('{"mode":"content","scope":"owner"}');
  await user.click(screen.getByRole('button', { name: '创建草稿' }));
  await screen.findByText('请确认去重范围及冻结规则');
  expect(
    calls.some((v) => v.method === 'post' && v.url === '/data-types'),
  ).toBe(false);
  await user.click(
    screen.getByLabelText(
      '已确认去重范围及激活后冻结；type范围跨提交者拒重可能透露数据已存在',
    ),
  );
  await user.click(screen.getByRole('button', { name: '创建草稿' }));
  await screen.findByText(`草稿已创建：${tid}`);
  const request = calls.find(
    (v) => v.method === 'post' && v.url === '/data-types',
  );
  expect(request?.data).toBe(
    '{"code":"dataset","name":"Data type","definition":{"mode":"content","scope":"owner"}}',
  );
});
