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
import { afterEach, expect, it, vi } from 'vitest';
import { App } from '@/app/app';
import {
  createApplicationSession,
  type ApplicationSession,
} from '@/app/session';
import { createApiClient } from '@/lib/http';
import type { Profile } from '@/features/auth/profile';
import { permitsTask, taskEnvelope, taskSchema, type Task } from './contracts';

const root = '00000000-0000-4000-8000-000000000001';
const device = '00000000-0000-4000-8000-000000000002';
const id = '00000000-0000-4000-8000-000000000003';
const at = '2026-10-19T00:00:00+00:00';
const actions = [
  'profile.read',
  'device.read',
  'device.manage',
  'task.read',
  'task.manage',
  'task.reconcile',
  'task.payload.read',
];
const profile: Profile = {
  id: root,
  principal_type: 'human',
  role: 'super_admin',
  must_change_password: false,
  actions,
  ranges: Object.fromEntries(
    actions.map((a) => [a, a === 'profile.read' ? ['self'] : ['all']]),
  ),
};
const task: Task = {
  id,
  device_id: device,
  created_by: root,
  task_type: 'fixture_action',
  task_version: 1,
  timeout_seconds: 30,
  revision: 1,
  status: 'queued',
  created_at: at,
  updated_at: at,
  delivery_id: null,
  delivered_at: null,
  instance_id: null,
  started_at: null,
  report_id: null,
  report_outcome: null,
  reported_at: null,
  terminal_at: null,
  reconciled_by: null,
  resolution: null,
  has_result: false,
  has_reconciliation: false,
  deadline_at: null,
  observation: 'queued',
  observation_reason: null,
  requires_manual_review: false,
  checked_at: at,
};
type Reply = { status: number; data: unknown };
const ok = (data: unknown): Reply => ({ status: 200, data });
const apps: ApplicationSession[] = [];
function fixture(path = `/device-tasks/${id}`, selected = profile) {
  const calls: InternalAxiosRequestConfig[] = [];
  const handlers = new Map<
    string,
    (c: InternalAxiosRequestConfig) => Reply | Promise<Reply>
  >();
  handlers.set(`get /device-tasks/${id}`, () => ok(task));
  handlers.set('get /device-tasks', () =>
    ok({ items: [task], total: 1, page: 1, page_size: 20 }),
  );
  const adapter: AxiosAdapter = async (c) => {
    calls.push(c);
    const custom = handlers.get(`${c.method} ${c.url}`);
    const reply = custom
      ? await custom(c)
      : c.url === '/auth/context'
        ? ok({ csrf_token: 'fixture', expires_in: 300 })
        : c.url === '/auth/refresh'
          ? ok({
              access_token: 'fixture',
              token_type: 'Bearer',
              expires_in: 600,
              must_change_password: false,
            })
          : c.url === '/me'
            ? ok(selected)
            : ok({});
    return {
      status: reply.status,
      statusText: '',
      data: { code: reply.status, message: 'fixture', data: reply.data },
      headers: new AxiosHeaders(),
      config: c,
    };
  };
  const application = createApplicationSession(createApiClient(adapter), {
    run: (_s, action) => action(),
  });
  apps.push(application);
  render(
    <StrictMode>
      <MemoryRouter initialEntries={[path]}>
        <App application={application} />
      </MemoryRouter>
    </StrictMode>,
  );
  return { calls, handlers, application, user: userEvent.setup() };
}
afterEach(() => {
  cleanup();
  for (const a of apps.splice(0)) {
    a.session.clear();
    a.queries.clear();
  }
  vi.restoreAllMocks();
});
it.each(['admin', 'user', 'api_user'] as const)(
  'rejects forged task access for %s',
  (role) => {
    expect(permitsTask({ ...profile, role })).toBe(false);
  },
);
it('requires exact task and device ranges, and manage independently', () => {
  for (const action of [
    'task.read',
    'device.read',
    'task.manage',
    'device.manage',
  ]) {
    expect(
      permitsTask(
        { ...profile, ranges: { ...profile.ranges, [action]: ['self'] } },
        'task.manage',
      ),
    ).toBe(false);
  }
  expect(permitsTask({ ...profile, principal_type: 'machine' })).toBe(false);
});
it('rejects payload-bearing metadata and inconsistent unknown state', () => {
  expect(
    taskSchema.safeParse({ ...task, input: { secret: 'x' } }).success,
  ).toBe(false);
  expect(taskSchema.safeParse({ ...task, has_result: true }).success).toBe(
    false,
  );
  expect(
    taskSchema.safeParse({ ...task, requires_manual_review: true }).success,
  ).toBe(false);
});
it('keeps duplicate JSON keys and numeric spelling for strict server validation', () => {
  expect(
    taskEnvelope(
      { expected_revision: 2, execution_stopped: true },
      'evidence',
      '{"x":1,"x":1.0}',
    ),
  ).toContain('"x":1,"x":1.0');
  expect(() =>
    taskEnvelope({}, 'input', JSON.stringify({ x: 'a'.repeat(16400) })),
  ).toThrow();
});
it('does not request tasks without precise read permission', async () => {
  const { calls } = fixture(undefined, {
    ...profile,
    ranges: { ...profile.ranges, 'task.read': ['self'] },
  });
  await screen.findByText('无效任务编号或没有任务查看权限。');
  expect(calls.some((c) => c.url?.startsWith('/device-task'))).toBe(false);
});
it('lists only one device with explicit stable pagination and state filters', async () => {
  const { calls, handlers, user } = fixture(`/devices/${device}/tasks`);
  await screen.findByRole('link', { name: `fixture_action · ${id}` });
  handlers.set('get /device-tasks', (c) =>
    ok({ items: [], total: 0, page: c.params.page, page_size: 20 }),
  );
  await user.selectOptions(screen.getByLabelText('任务事实状态'), 'running');
  await screen.findByText('当前条件下没有任务。');
  const requests = calls.filter((c) => c.url === '/device-tasks');
  expect(requests.at(-1)?.params).toEqual({
    device_id: device,
    page: 1,
    page_size: 20,
    status: 'running',
  });
  expect(
    calls.filter(
      (c) => c.method === 'post' && c.url?.startsWith('/device-tasks'),
    ),
  ).toHaveLength(0);
});
it('keeps an empty task page distinct from no matching tasks without resetting the query', async () => {
  const { calls, handlers, user } = fixture(`/devices/${device}/tasks`);
  handlers.set('get /device-tasks', (c) =>
    ok({
      items: c.params.page === 1 ? [task] : [],
      total: 21,
      page: c.params.page,
      page_size: 20,
    }),
  );
  await screen.findByText('第1页 · 共21项');
  const initialReads = calls.filter((c) => c.url === '/device-tasks').length;
  await user.click(screen.getByRole('button', { name: '下一页' }));
  await screen.findByText('当前页没有任务，请翻页或刷新列表核对。');
  expect(screen.queryByText('当前条件下没有任务。')).toBeNull();
  expect(screen.getByText('第2页 · 共21项')).toBeTruthy();
  const reads = () => calls.filter((c) => c.url === '/device-tasks');
  expect(reads()).toHaveLength(initialReads + 1);
  await user.click(screen.getByRole('button', { name: '读取当前任务列表' }));
  await screen.findByText('当前页没有任务，请翻页或刷新列表核对。');
  expect(reads()).toHaveLength(initialReads + 2);
  expect(reads().at(-1)?.params).toEqual({
    device_id: device,
    page: 2,
    page_size: 20,
  });
  handlers.set('get /device-tasks', (c) =>
    ok({ items: [], total: 0, page: c.params.page, page_size: 20 }),
  );
  await user.click(screen.getByRole('button', { name: '上一页' }));
  await screen.findByText('当前条件下没有任务。');
  expect(
    screen.queryByText('当前页没有任务，请翻页或刷新列表核对。'),
  ).toBeNull();
  expect(screen.getByText('第1页 · 共0项')).toBeTruthy();
  expect(
    calls.some((c) => c.method !== 'get' && !c.url?.startsWith('/auth/')),
  ).toBe(false);
});
async function createDraft() {
  const ctx = fixture(`/devices/${device}/tasks`);
  await ctx.user.click(await screen.findByRole('button', { name: '创建任务' }));
  const number = (
    screen.getByLabelText('任务编号（提交前请保存）') as HTMLInputElement
  ).value;
  await ctx.user.type(
    screen.getByLabelText('任务类型', { exact: true }),
    'fixture_action',
  );
  await ctx.user.type(screen.getByLabelText('任务类型版本'), '1');
  await ctx.user.type(
    screen.getByLabelText('交付后期限（秒，30–86400）'),
    '30',
  );
  await ctx.user.click(screen.getByLabelText('任务输入 JSON'));
  await ctx.user.paste('{"secret":"synthetic-input"}');
  return { ...ctx, number };
}
it('shows task id before writing, clears raw input and only reads the original after unknown create', async () => {
  const { user, handlers, calls, number, application } = await createDraft();
  let failWrite!: (error: Error) => void;
  let finishRead!: (reply: Reply) => void;
  handlers.set(
    'post /device-tasks',
    () =>
      new Promise<Reply>((_done, reject) => {
        failWrite = reject;
      }),
  );
  handlers.set(
    `get /device-tasks/${number}`,
    () =>
      new Promise<Reply>((done) => {
        finishRead = done;
      }),
  );
  expect(
    calls.filter(
      (c) => c.method === 'post' && c.url?.startsWith('/device-tasks'),
    ),
  ).toHaveLength(0);
  await user.click(
    screen.getByLabelText('我已保存任务编号，核对设备、类型、版本、期限和输入'),
  );
  await user.click(screen.getByRole('button', { name: '确认创建任务' }));
  await screen.findByText(
    '正在创建任务，请勿重复提交；返回结果前尚不能确认创建成功。',
  );
  expect(screen.queryByRole('link', { name: '查看已核对任务' })).toBeNull();
  expect(
    (
      screen.getByRole('button', {
        name: '按原任务编号核对',
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  await waitFor(() => expect(failWrite).toBeTypeOf('function'));
  await act(async () => failWrite(new Error('synthetic network loss')));
  await screen.findByRole('button', { name: '按原任务编号核对' });
  await waitFor(() =>
    expect(
      (
        screen.getByRole('button', {
          name: '按原任务编号核对',
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(false),
  );
  expect(screen.queryByLabelText('任务输入 JSON')).toBeNull();
  const writes = calls.filter(
    (c) =>
      c.url === '/device-tasks' &&
      c.method === 'post' &&
      c.url?.startsWith('/device-tasks'),
  );
  expect(writes).toHaveLength(1);
  expect(JSON.parse(writes[0]!.data).task_id).toBe(number);
  await user.click(screen.getByRole('button', { name: '按原任务编号核对' }));
  await screen.findByText('正在按原任务编号只读核对，请稍候。');
  expect(
    screen.queryByText(
      '正在创建任务，请勿重复提交；返回结果前尚不能确认创建成功。',
    ),
  ).toBeNull();
  await user.click(screen.getByRole('button', { name: '按原任务编号核对' }));
  expect(calls.filter((c) => c.url === `/device-tasks/${number}`)).toHaveLength(
    1,
  );
  await waitFor(() => expect(finishRead).toBeTypeOf('function'));
  await act(async () => finishRead(ok({ ...task, id: number })));
  await screen.findByRole('link', { name: '查看已核对任务' });
  expect(screen.queryByText('正在按原任务编号只读核对，请稍候。')).toBeNull();
  expect(
    calls.filter(
      (c) =>
        c.url === '/device-tasks' &&
        c.method === 'post' &&
        c.url?.startsWith('/device-tasks'),
    ),
  ).toHaveLength(1);
  expect(
    JSON.stringify(application.queries.getQueryCache().getAll()),
  ).not.toContain('synthetic-input');
  expect(application.queries.getMutationCache().getAll()).toHaveLength(0);
});
it('does not confirm creation until an independent read succeeds and keeps recovery read-only after read failure', async () => {
  const { user, handlers, calls, number } = await createDraft();
  handlers.set('post /device-tasks', () => ({
    status: 201,
    data: { ...task, id: number },
  }));
  let finishRead!: (reply: Reply) => void;
  handlers.set(
    `get /device-tasks/${number}`,
    () =>
      new Promise<Reply>((done) => {
        finishRead = done;
      }),
  );
  await user.click(
    screen.getByLabelText('我已保存任务编号，核对设备、类型、版本、期限和输入'),
  );
  await user.click(screen.getByRole('button', { name: '确认创建任务' }));
  await screen.findByText('正在按原任务编号只读核对，请稍候。');
  expect(screen.queryByRole('link', { name: '查看已核对任务' })).toBeNull();
  await waitFor(() => expect(finishRead).toBeTypeOf('function'));
  await act(async () =>
    finishRead({ status: 503, data: { error_code: 'TASK_UNAVAILABLE' } }),
  );
  await waitFor(() =>
    expect(
      (
        screen.getByRole('button', {
          name: '按原任务编号核对',
        }) as HTMLButtonElement
      ).disabled,
    ).toBe(false),
  );
  expect(screen.queryByText('正在按原任务编号只读核对，请稍候。')).toBeNull();
  expect(screen.queryByRole('link', { name: '查看已核对任务' })).toBeNull();
  expect(screen.queryByRole('button', { name: '确认创建任务' })).toBeNull();
  expect(
    (screen.getByLabelText('任务编号（提交前请保存）') as HTMLInputElement)
      .value,
  ).toBe(number);
  handlers.set(`get /device-tasks/${number}`, () =>
    ok({ ...task, id: number }),
  );
  await user.click(screen.getByRole('button', { name: '按原任务编号核对' }));
  await screen.findByRole('link', { name: '查看已核对任务' });
  expect(
    calls.filter((c) => c.method === 'post' && c.url === '/device-tasks'),
  ).toHaveLength(1);
  expect(calls.filter((c) => c.url === `/device-tasks/${number}`)).toHaveLength(
    2,
  );
});

it('changing create input removes confirmation and hidden drafts clear plaintext', async () => {
  const { user, calls } = await createDraft();
  await user.click(
    screen.getByLabelText('我已保存任务编号，核对设备、类型、版本、期限和输入'),
  );
  await user.type(screen.getByLabelText('任务类型', { exact: true }), 'x');
  expect(
    (screen.getByRole('button', { name: '确认创建任务' }) as HTMLButtonElement)
      .disabled,
  ).toBe(true);
  vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(
    (screen.getByLabelText('任务输入 JSON') as HTMLTextAreaElement).value,
  ).toBe('');
  expect(
    calls.some(
      (c) => c.method === 'post' && c.url?.startsWith('/device-tasks'),
    ),
  ).toBe(false);
});
it('unknown cancellation is never resent and same revision cannot unlock writes', async () => {
  const { handlers, user, calls } = fixture();
  let finish!: (reply: Reply) => void;
  handlers.set(
    `post /device-tasks/${id}/cancellations`,
    () =>
      new Promise<Reply>((done) => {
        finish = done;
      }),
  );
  await user.click(
    await screen.findByLabelText('我已核对当前任务、版本及本次操作的影响'),
  );
  await user.click(screen.getByRole('button', { name: '确认取消未交付任务' }));
  await screen.findByText('正在提交任务取消，请勿重复操作。');
  expect(screen.queryByText('正在读取任务原文，请稍候。')).toBeNull();
  expect(screen.getByRole('main').getAttribute('aria-busy')).toBe('true');
  await user.click(screen.getByRole('button', { name: '确认取消未交付任务' }));
  await waitFor(() => expect(finish).toBeTypeOf('function'));
  await act(async () =>
    finish({ status: 503, data: { error_code: 'TASK_UNAVAILABLE' } }),
  );
  await screen.findByText('任务修改结果尚未确认，只读核对，不自动重发。');
  expect(screen.queryByText('正在提交任务取消，请勿重复操作。')).toBeNull();
  await user.click(screen.getByRole('button', { name: '读取当前任务资料' }));
  await screen.findByText(
    '尚未读到更高版本；旧请求仍可能提交，请继续只读核对。',
  );
  expect(
    (
      screen.getByRole('button', {
        name: '确认取消未交付任务',
      }) as HTMLButtonElement
    ).disabled,
  ).toBe(true);
  expect(
    calls.filter(
      (c) => c.method === 'post' && c.url?.startsWith('/device-tasks'),
    ),
  ).toHaveLength(1);
});
it('a known version conflict requires reading and a new explicit confirmation', async () => {
  const { handlers, user } = fixture();
  handlers.set(`post /device-tasks/${id}/cancellations`, () => ({
    status: 409,
    data: { error_code: 'TASK_REVISION_CONFLICT' },
  }));
  await user.click(
    await screen.findByLabelText('我已核对当前任务、版本及本次操作的影响'),
  );
  await user.click(screen.getByRole('button', { name: '确认取消未交付任务' }));
  await screen.findByText('任务版本已变化，请读取当前任务后重新确认。');
  handlers.set(`get /device-tasks/${id}`, () => ok({ ...task, revision: 2 }));
  await user.click(screen.getByRole('button', { name: '读取当前任务资料' }));
  await screen.findByText('已读取当前任务，请核对事实并重新确认。');
  expect(
    (
      screen.getByLabelText(
        '我已核对当前任务、版本及本次操作的影响',
      ) as HTMLInputElement
    ).checked,
  ).toBe(false);
});
function unknownTask(): Task {
  return {
    ...task,
    status: 'running',
    revision: 4,
    delivery_id: root,
    delivered_at: at,
    instance_id: device,
    started_at: at,
    report_id: id,
    report_outcome: 'succeeded',
    reported_at: at,
    has_result: true,
    deadline_at: at,
    observation: 'result_unknown',
    observation_reason: 'deadline_exceeded',
    requires_manual_review: true,
  };
}
it('late evidence stays unknown and manual close requires stopped declaration, evidence and current version', async () => {
  const { handlers, user, calls } = fixture();
  handlers.set(`get /device-tasks/${id}`, () => ok(unknownTask()));
  // Lazy route request may already have run; explicitly read the current facts.
  await user.click(
    await screen.findByRole('button', { name: '读取当前任务资料' }),
  );
  await screen.findByText(/结果未知，仍占用在途资格，禁止自动转派/);
  expect(
    screen.queryByRole('button', { name: '确认取消未交付任务' }),
  ).toBeNull();
  const button = screen.getByRole('button', {
    name: '确认人工结案',
  }) as HTMLButtonElement;
  expect(button.disabled).toBe(true);
  await user.click(screen.getByLabelText('人工核对证据 JSON（非空）'));
  await user.paste('{"reference":"synthetic-evidence"}');
  await user.click(screen.getByLabelText('我已在平台外核对设备执行已停止'));
  await user.click(
    screen.getByLabelText('我已核对当前任务、版本及本次操作的影响'),
  );
  let finishWrite!: () => void;
  let finishRead!: () => void;
  handlers.set(`post /device-tasks/${id}/reconciliations`, (c) => {
    expect(JSON.parse(c.data)).toEqual({
      expected_revision: 4,
      execution_stopped: true,
      resolution: 'stopped_unknown',
      evidence: { reference: 'synthetic-evidence' },
    });
    const closed = {
      ...unknownTask(),
      revision: 5,
      status: 'reconciled',
      reconciled_by: root,
      resolution: 'stopped_unknown',
      has_reconciliation: true,
      terminal_at: at,
      observation: 'terminal',
      observation_reason: null,
      requires_manual_review: false,
    };
    handlers.set(
      `get /device-tasks/${id}`,
      () =>
        new Promise<Reply>((done) => {
          finishRead = () => done(ok(closed));
        }),
    );
    return new Promise<Reply>((done) => {
      finishWrite = () => done(ok(closed));
    });
  });
  await user.click(button);
  await screen.findByText('正在提交人工结案，请勿重复操作。');
  expect(screen.queryByText('正在提交任务取消，请勿重复操作。')).toBeNull();
  await user.click(button);
  await waitFor(() => expect(finishWrite).toBeTypeOf('function'));
  await act(async () => finishWrite());
  await screen.findByText('修改请求已返回，正在读取当前任务资料，请稍候。');
  expect(screen.queryByText('事实状态：人工结案 · 版本 5')).toBeNull();
  expect(screen.getByRole('main').getAttribute('aria-busy')).toBe('true');
  await waitFor(() => expect(finishRead).toBeTypeOf('function'));
  await act(async () => finishRead());
  await screen.findByText('事实状态：人工结案 · 版本 5');
  expect(
    screen.queryByText('修改请求已返回，正在读取当前任务资料，请稍候。'),
  ).toBeNull();
  expect(screen.getByRole('main').getAttribute('aria-busy')).toBe('false');
  expect(screen.queryByLabelText('人工核对证据 JSON（非空）')).toBeNull();
  expect(
    calls.filter(
      (c) => c.method === 'post' && c.url?.startsWith('/device-tasks'),
    ),
  ).toHaveLength(1);
});
it('does not expose original actions without the independent permission', async () => {
  fixture(undefined, {
    ...profile,
    actions: actions.filter((a) => a !== 'task.payload.read'),
  });
  await screen.findByText(`任务编号：${id}`);
  expect(screen.queryByRole('button', { name: '查看任务输入' })).toBeNull();
});
it.each(['hidden', 'permission', 'navigate'] as const)(
  'discards late originals after %s and never caches plaintext',
  async (mode) => {
    const { handlers, user, application } = fixture();
    let resolve!: (r: Reply) => void;
    handlers.set(
      `get /device-tasks/${id}/payload`,
      () =>
        new Promise<Reply>((r) => {
          resolve = r;
        }),
    );
    await user.click(
      await screen.findByRole('button', { name: '查看任务输入' }),
    );
    await waitFor(() => expect(resolve).toBeTypeOf('function'));
    await screen.findByText('正在读取任务原文，请稍候。');
    expect(screen.queryByText('正在提交任务取消，请勿重复操作。')).toBeNull();
    if (mode === 'hidden') {
      vi.spyOn(document, 'visibilityState', 'get').mockReturnValue('hidden');
      act(() => document.dispatchEvent(new Event('visibilitychange')));
    } else if (mode === 'permission') {
      act(() =>
        application.queries.setQueryData(['identity', 'me'], {
          ...profile,
          actions: actions.filter((a) => a !== 'task.payload.read'),
        }),
      );
    } else {
      await user.click(screen.getByRole('link', { name: '前往验证当前密码' }));
    }
    await act(async () => {
      resolve(
        ok({
          task_id: id,
          kind: 'input',
          payload: { secret: 'synthetic-late' },
        }),
      );
    });
    expect(screen.queryByLabelText('任务原文')).toBeNull();
    expect(document.body.textContent).not.toContain('synthetic-late');
    expect(
      JSON.stringify(application.queries.getQueryCache().getAll()),
    ).not.toContain('synthetic-late');
  },
);
it('clears a displayed original on hiding and does not refetch on returning', async () => {
  const { handlers, user, calls } = fixture();
  handlers.set(`get /device-tasks/${id}/payload`, () =>
    ok({
      task_id: id,
      kind: 'input',
      payload: { secret: 'synthetic-original' },
    }),
  );
  await user.click(await screen.findByRole('button', { name: '查看任务输入' }));
  await screen.findByLabelText('任务原文');
  const visible = vi
    .spyOn(document, 'visibilityState', 'get')
    .mockReturnValue('hidden');
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(screen.queryByLabelText('任务原文')).toBeNull();
  visible.mockReturnValue('visible');
  act(() => document.dispatchEvent(new Event('visibilitychange')));
  expect(calls.filter((c) => c.url?.endsWith('/payload'))).toHaveLength(1);
});
