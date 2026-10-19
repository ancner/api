import { randomUUID } from 'node:crypto';
import { readFileSync } from 'node:fs';
import { test, expect, type Page } from '@playwright/test';

type Task = {
  id: string;
  device_id: string;
  revision: number;
  delivery_id: string;
  instance_id: string;
  deadline_at: string;
  status: string;
  requires_manual_review: boolean;
  observation_reason: string;
  has_result: boolean;
};
type Device = { id: string; revision: number };
type Token = { id: string; secret: string; user: string };
function phase(description: string) {
  test.info().annotations.splice(0);
  test.info().annotations.push({ type: 'phase', description });
}
async function http(
  page: Page,
  access: string,
  path: string,
  method = 'GET',
  body?: unknown,
) {
  return page.evaluate(
    async ({ access, path, method, body }) => {
      const response = await fetch(`/api/v1${path}`, {
        method,
        signal: AbortSignal.timeout(15_000),
        headers: {
          Authorization: `Bearer ${access}`,
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
      return {
        status: response.status,
        data: (await response.json()).data,
        cache: response.headers.get('Cache-Control'),
      };
    },
    { access, path, method, body },
  );
}
async function login(page: Page, root: { username: string; password: string }) {
  await page.goto('/login');
  await page.getByLabel('账号', { exact: true }).fill(root.username);
  await page.getByLabel('密码', { exact: true }).fill(root.password);
  const reply = page.waitForResponse(
    (r) => new URL(r.url()).pathname === '/api/v1/auth/login',
  );
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const result = await reply;
  expect(result.status()).toBe(200);
  const access: string = (await result.json()).data.access_token;
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  await page.getByLabel('当前密码', { exact: true }).fill(root.password);
  await page.getByRole('button', { name: '验证密码', exact: true }).click();
  await expect(
    page.getByText('密码验证完成，可以继续操作。', { exact: true }),
  ).toBeVisible();
  return access;
}
const scopes = ['task.read', 'task.payload.read', 'task.pull', 'task.execute'];
const labels = [
  '核对此设备的任务',
  '读取此设备任务原文（敏感内容）',
  '拉取指定给此设备的任务',
  '确认任务开始与回报结果',
];
async function issue(
  page: Page,
  access: string,
  d: Device,
  name: string,
  ui = false,
): Promise<Token> {
  if (!ui) {
    const r = await http(page, access, `/users/${d.id}/tokens`, 'POST', {
      name,
      scopes: name === 'task_b_read' ? ['task.read'] : scopes,
    });
    expect(r.status).toBe(201);
    return { id: r.data.id, secret: r.data.token, user: d.id };
  }
  await page.goto(`/devices/${d.id}`);
  await page
    .getByRole('link', { name: '管理此设备的 Token', exact: true })
    .click();
  await page.getByRole('button', { name: '签发 Token', exact: true }).click();
  await page.getByLabel('Token 名称', { exact: true }).fill(name);
  for (const label of labels) {
    const box = page.getByLabel(label, { exact: true });
    await expect(box).not.toBeChecked();
    await box.check();
  }
  await expect(
    page.getByLabel('读取自身资料', { exact: true }),
  ).not.toBeChecked();
  const reply = page.waitForResponse(
    (r) =>
      new URL(r.url()).pathname === `/api/v1/users/${d.id}/tokens` &&
      r.request().method() === 'POST',
  );
  await page.getByRole('button', { name: '确认签发', exact: true }).click();
  const response = await reply;
  expect(response.status()).toBe(201);
  const data = (await response.json()).data;
  expect([...data.scopes].sort()).toEqual([...scopes].sort());
  const secret = await page
    .getByLabel('API Token 原文', { exact: true })
    .inputValue();
  await page
    .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
    .click();
  return { id: data.id, secret, user: d.id };
}
async function create(
  page: Page,
  access: string,
  device: Device,
  type: string,
  secret: string,
) {
  const id = randomUUID();
  const r = await http(page, access, '/device-tasks', 'POST', {
    task_id: id,
    device_id: device.id,
    task_type: type,
    task_version: 1,
    timeout_seconds: type === 'late' ? 30 : 300,
    input: { secret },
  });
  expect(r.status).toBe(201);
  expect(r.cache).toBe('no-store');
  expect(r.data).not.toHaveProperty('input');
  expect(r.data).not.toHaveProperty('delivery_epoch');
  return r.data as Task;
}
async function get(page: Page, access: string, task: Task): Promise<Task> {
  const r = await http(page, access, `/device-tasks/${task.id}`);
  expect(r.status).toBe(200);
  return r.data;
}
async function pull(page: Page, token: Token, id = randomUUID()) {
  const r = await http(page, token.secret, '/device-task-pulls', 'POST', {
    pull_id: id,
  });
  expect(r.status).toBe(201);
  return { id, ...r.data };
}
async function start(page: Page, token: Token, t: Task) {
  const r = await http(
    page,
    token.secret,
    `/device-tasks/${t.id}/starts`,
    'POST',
    {
      delivery_id: t.delivery_id,
      instance_id: randomUUID(),
      expected_revision: t.revision,
    },
  );
  expect(r.status).toBe(200);
  return r.data as Task;
}
async function report(
  page: Page,
  token: Token,
  t: Task,
  outcome: string,
  secret: string,
) {
  const body = {
    delivery_id: t.delivery_id,
    instance_id: outcome === 'rejected' ? null : t.instance_id,
    report_id: randomUUID(),
    expected_revision: t.revision,
    outcome,
    result: { secret },
  };
  const r = await http(
    page,
    token.secret,
    `/device-tasks/${t.id}/reports`,
    'POST',
    body,
  );
  expect(r.status).toBe(200);
  return { task: r.data as Task, body };
}
async function reconcile(
  page: Page,
  t: Task,
  resolution: string,
  secret: string,
  unknown = false,
) {
  await page.goto(`/device-tasks/${t.id}`);
  if (unknown)
    await expect(
      page.getByText(/结果未知，仍占用在途资格，禁止自动转派/),
    ).toBeVisible();
  await expect(
    page.getByRole('button', { name: '确认人工结案', exact: true }),
  ).toBeDisabled();
  await page
    .getByLabel('人工核对结论', { exact: true })
    .selectOption(resolution);
  await page
    .getByLabel('人工核对证据 JSON（非空）', { exact: true })
    .fill(JSON.stringify({ secret }));
  await page
    .getByLabel('我已在平台外核对设备执行已停止', { exact: true })
    .check();
  await page
    .getByLabel('我已核对当前任务、版本及本次操作的影响', { exact: true })
    .check();
  await page.getByRole('button', { name: '确认人工结案', exact: true }).click();
  await expect(
    page.getByText('事实状态：人工结案 · 版本 5', { exact: true }),
  ).toBeVisible();
}

test('B23-TASKS device protocol unknown results independent secrets and permanent receipts', async ({
  page,
  browser,
}) => {
  test.setTimeout(300_000);
  page.setDefaultTimeout(15_000);
  const root = JSON.parse(readFileSync('/credentials/admin.json', 'utf8'));
  const admin = JSON.parse(
    readFileSync('/credentials/devices-admin.json', 'utf8'),
  );
  const unbound = JSON.parse(
    readFileSync('/credentials/data-members.json', 'utf8'),
  ).api_user;
  const secrets = [
    `task-input-${randomUUID()}`,
    `task-result-${randomUUID()}`,
    `task-evidence-${randomUUID()}`,
  ];
  const tokens: Token[] = [];
  const peerContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
    ignoreHTTPSErrors: false,
  });
  const peer = await peerContext.newPage();
  peer.setDefaultTimeout(15_000);
  try {
    phase('task-setup');
    const access = await login(page, root);
    const pair: Device[] = [];
    for (const suffix of ['a', 'b']) {
      const r = await http(page, access, '/devices', 'POST', {
        code: `task_device_${suffix}`,
        name: `Task device ${suffix}`,
      });
      expect(r.status).toBe(201);
      pair.push(r.data);
    }
    const a = pair[0]!,
      b = pair[1]!;
    const first = await issue(page, access, a, 'task_a_first', true);
    tokens.push(first);
    const twin = await issue(page, access, a, 'task_a_peer');
    tokens.push(twin);
    const second = await issue(page, access, b, 'task_b_full');
    tokens.push(second);
    const readOnly = await issue(page, access, b, 'task_b_read');
    tokens.push(readOnly);
    expect((await http(page, first.secret, '/me')).status).toBe(403);
    expect(
      (
        await http(page, access, `/users/${unbound.id}/tokens`, 'POST', {
          name: 'blocked',
          scopes,
        })
      ).status,
    ).toBe(403);
    const adminAccess = await login(peer, admin);
    expect(
      (await http(peer, adminAccess, `/device-tasks?device_id=${a.id}`)).status,
    ).toBe(403);
    expect((await http(page, access, '/device-tasks')).status).toBe(422);
    expect(
      (await http(page, first.secret, `/device-tasks?device_id=${a.id}`))
        .status,
    ).toBe(422);
    expect(
      (
        await http(page, readOnly.secret, '/device-task-pulls', 'POST', {
          pull_id: randomUUID(),
        })
      ).status,
    ).toBe(403);
    phase('task-ui-unknown-create');
    await page.goto(`/devices/${a.id}`);
    await page
      .getByRole('link', { name: '管理此设备的任务', exact: true })
      .click();
    await page.getByRole('button', { name: '创建任务', exact: true }).click();
    const uiId = await page
      .getByLabel('任务编号（提交前请保存）', { exact: true })
      .inputValue();
    await page.getByLabel('任务类型', { exact: true }).fill('ui_cancel');
    await page.getByLabel('任务类型版本', { exact: true }).fill('1');
    await page
      .getByLabel('交付后期限（秒，30–86400）', { exact: true })
      .fill('300');
    await page
      .getByLabel('任务输入 JSON', { exact: true })
      .fill(JSON.stringify({ secret: secrets[0] }));
    let creates = 0;
    await page.route('**/api/v1/device-tasks', async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      creates++;
      const r = await route.fetch();
      expect(r.status()).toBe(201);
      await r.dispose();
      await route.abort('connectionreset');
    });
    await page
      .getByLabel('我已保存任务编号，核对设备、类型、版本、期限和输入', {
        exact: true,
      })
      .check();
    await page
      .getByRole('button', { name: '确认创建任务', exact: true })
      .click();
    await page
      .getByRole('button', { name: '按原任务编号核对', exact: true })
      .click();
    await page
      .getByRole('link', { name: '查看已核对任务', exact: true })
      .click();
    expect(creates).toBe(1);
    await page.unroute('**/api/v1/device-tasks');
    await expect(
      page.getByText(`任务编号：${uiId}`, { exact: true }),
    ).toBeVisible();
    await page
      .getByRole('button', { name: '查看任务输入', exact: true })
      .click();
    await expect(page.getByLabel('任务原文', { exact: true })).toContainText(
      secrets[0]!,
    );
    await page
      .getByRole('button', { name: '隐藏并清除任务原文', exact: true })
      .click();
    await expect(page.getByLabel('任务原文', { exact: true })).toHaveCount(0);
    await page
      .getByLabel('我已核对当前任务、版本及本次操作的影响', { exact: true })
      .check();
    await page.route(
      `**/api/v1/device-tasks/${uiId}/cancellations`,
      async (route) => {
        const response = await route.fetch();
        expect(response.status()).toBe(200);
        await response.dispose();
        await route.abort('connectionreset');
      },
    );
    await page
      .getByRole('button', { name: '确认取消未交付任务', exact: true })
      .click();
    await expect(
      page.getByText('任务修改结果尚未确认，只读核对，不自动重发。', {
        exact: true,
      }),
    ).toBeVisible();
    await page
      .getByRole('button', { name: '读取当前任务资料', exact: true })
      .click();
    await expect(
      page.getByText('事实状态：未交付取消 · 版本 2', { exact: true }),
    ).toBeVisible();
    phase('task-multitoken');
    let normal = await create(page, access, a, 'normal', secrets[0]!);
    expect(
      (await http(page, second.secret, `/device-tasks/${normal.id}`)).status,
    ).toBe(404);
    const receipts = await Promise.all([pull(page, first), pull(page, twin)]);
    expect(receipts.map((r) => r.outcome).sort()).toEqual([
      'delivered',
      'existing',
    ]);
    expect(receipts.every((r) => r.task_id === normal.id)).toBe(true);
    normal = await get(page, first.secret, normal);
    expect(
      (
        await http(
          page,
          first.secret,
          `/device-tasks/${normal.id}/payload?kind=input`,
        )
      ).data.payload.secret,
    ).toBe(secrets[0]);
    const instance = randomUUID();
    const startBody = {
      delivery_id: normal.delivery_id,
      instance_id: instance,
      expected_revision: normal.revision,
    };
    const started = await http(
      page,
      first.secret,
      `/device-tasks/${normal.id}/starts`,
      'POST',
      startBody,
    );
    expect(started.status).toBe(200);
    normal = started.data;
    expect(
      (
        await http(
          page,
          twin.secret,
          `/device-tasks/${normal.id}/starts`,
          'POST',
          startBody,
        )
      ).status,
    ).toBe(200);
    expect(
      (
        await http(
          page,
          twin.secret,
          `/device-tasks/${normal.id}/starts`,
          'POST',
          { ...startBody, instance_id: randomUUID() },
        )
      ).status,
    ).toBe(409);
    const completed = await report(
      page,
      first,
      normal,
      'succeeded',
      secrets[1]!,
    );
    normal = completed.task;
    expect(normal.status).toBe('succeeded');
    await page.goto(`/device-tasks/${normal.id}`);
    await page
      .getByRole('button', { name: '查看任务结果', exact: true })
      .click();
    await expect(page.getByLabel('任务原文', { exact: true })).toContainText(
      secrets[1]!,
    );
    await page
      .getByRole('button', { name: '隐藏并清除任务原文', exact: true })
      .click();
    expect(
      (
        await http(
          page,
          twin.secret,
          `/device-tasks/${normal.id}/reports`,
          'POST',
          completed.body,
        )
      ).status,
    ).toBe(200);
    expect(
      (
        await http(
          page,
          twin.secret,
          `/device-tasks/${normal.id}/reports`,
          'POST',
          { ...completed.body, result: { different: true } },
        )
      ).status,
    ).toBe(409);
    for (const old of receipts)
      expect(
        (await http(page, twin.secret, `/device-task-pulls/${old.id}`)).data
          .task_id,
      ).toBe(normal.id);
    phase('task-late-and-isolation');
    let late = await create(page, access, a, 'late', secrets[0]!);
    await pull(page, first);
    late = await start(page, first, await get(page, first.secret, late));
    let epoch = await create(page, access, a, 'epoch', secrets[0]!);
    let unsupported = await create(page, access, b, 'unsupported', secrets[0]!);
    await pull(page, second);
    unsupported = await get(page, second.secret, unsupported);
    expect(
      (
        await http(
          page,
          readOnly.secret,
          `/device-tasks/${unsupported.id}/payload?kind=input`,
        )
      ).status,
    ).toBe(403);
    unsupported = (
      await report(page, second, unsupported, 'rejected', secrets[1]!)
    ).task;
    expect(unsupported.status).toBe('failed');
    const empty = await pull(page, second);
    expect(empty.outcome).toBe('no_task');
    let other = await create(page, access, b, 'peer', secrets[0]!);
    const emptyReplay = await http(
      page,
      second.secret,
      '/device-task-pulls',
      'POST',
      { pull_id: empty.id },
    );
    expect(emptyReplay.status).toBe(200);
    expect(emptyReplay.data.outcome).toBe('no_task');
    await pull(page, second);
    other = await start(page, second, await get(page, second.secret, other));
    other = (await report(page, second, other, 'succeeded', secrets[1]!)).task;
    expect(
      (
        await http(
          page,
          second.secret,
          `/device-tasks/${other.id}/payload?kind=result`,
        )
      ).data.payload.secret,
    ).toBe(secrets[1]);
    // Server-derived deadline; real waiting only, no clock modification or original identity-window changes.
    await expect
      .poll(
        async () =>
          (await get(page, first.secret, late)).requires_manual_review,
        { timeout: 45_000, intervals: [2000] },
      )
      .toBe(true);
    late = (await report(page, first, late, 'succeeded', secrets[1]!)).task;
    expect(late.status).toBe('running');
    expect(late.has_result).toBe(true);
    expect(late.requires_manual_review).toBe(true);
    const held = await pull(page, twin);
    expect(held.outcome).toBe('review_required');
    expect(held.task_id).toBe(late.id);
    expect(
      (await http(page, access, `/device-tasks/${late.id}/payload?kind=result`))
        .data.payload.secret,
    ).toBe(secrets[1]);
    await reconcile(page, late, 'stopped_unknown', secrets[2]!, true);
    expect(
      (
        await http(
          page,
          first.secret,
          `/device-tasks/${late.id}/payload?kind=reconciliation`,
        )
      ).status,
    ).toBe(403);
    expect(
      (await http(page, twin.secret, `/device-task-pulls/${held.id}`)).data
        .task_id,
    ).toBe(late.id);
    phase('task-epoch-and-recovery');
    await pull(page, first);
    epoch = await start(page, first, await get(page, first.secret, epoch));
    for (const status of ['disabled', 'active']) {
      const current = await http(page, access, `/devices/${a.id}`);
      const r = await http(page, access, `/devices/${a.id}/status`, 'PUT', {
        expected_revision: current.data.revision,
        status,
      });
      expect(r.status).toBe(200);
    }
    expect(
      (await http(page, first.secret, `/device-tasks/${epoch.id}`)).status,
    ).toBe(401);
    const replacement = await issue(page, access, a, 'task_a_new_epoch');
    tokens.push(replacement);
    epoch = await get(page, replacement.secret, epoch);
    expect(epoch.observation_reason).toBe('identity_changed');
    expect(
      (
        await http(
          page,
          replacement.secret,
          `/device-tasks/${epoch.id}/starts`,
          'POST',
          {
            delivery_id: epoch.delivery_id,
            instance_id: randomUUID(),
            expected_revision: epoch.revision,
          },
        )
      ).status,
    ).toBe(409);
    epoch = (await report(page, replacement, epoch, 'failed', secrets[1]!))
      .task;
    expect(epoch.status).toBe('running');
    expect(epoch.requires_manual_review).toBe(true);
    await reconcile(page, epoch, 'confirmed_failure', secrets[2]!, true);
    await page
      .getByRole('button', { name: '查看核对证据', exact: true })
      .click();
    await expect(page.getByLabel('任务原文', { exact: true })).toContainText(
      secrets[2]!,
    );
    await page
      .getByRole('link', { name: '返回此设备任务', exact: true })
      .click();
    await expect(page.getByLabel('任务原文', { exact: true })).toHaveCount(0);
    for (const token of tokens) {
      // Already revoked by device disable is a read-only idempotent revoke, not a new grant.
      expect(
        (
          await http(
            page,
            access,
            `/users/${token.user}/tokens/${token.id}`,
            'DELETE',
          )
        ).status,
      ).toBe(200);
    }
    phase('task-secrets-and-logout');
    for (const target of [peer, page]) {
      await target
        .getByRole('button', { name: '退出登录', exact: true })
        .click();
      await expect(
        target.getByRole('button', { name: '登录', exact: true }),
      ).toBeVisible();
    }
    expect(
      await page.evaluate(
        (values) =>
          localStorage.length + sessionStorage.length === 0 &&
          !values.some((v) => document.body.textContent?.includes(v)) &&
          !Array.from(
            document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(
              'input,textarea',
            ),
          ).some((e) => values.some((v) => e.value.includes(v))),
        [...secrets, ...tokens.map((t) => t.secret)],
      ),
    ).toBe(true);
  } finally {
    await peerContext.close();
  }
});
