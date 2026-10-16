import { readFileSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { test, expect, type Page } from '@playwright/test';
import { measurement, type DataMeasurement } from './data-metrics';
import { verifyListFilters, verifyStatisticOverview } from './list-query';
import { verifyTypeSelection } from './type-selection';

test('B17-DATA encrypted receive reject reconcile and clear', async ({
  page,
}) => {
  test.setTimeout(180_000);
  page.setDefaultTimeout(15_000);
  expect(process.getuid?.()).toBe(1000);
  expect(process.version).toBe('v20.20.2');
  expect(page.context().browser()?.version().startsWith('156.')).toBe(true);
  const measurements: DataMeasurement[] = [];
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const fixture: { secret: string } = JSON.parse(
    readFileSync('/credentials/data.json', 'utf8'),
  );
  const payload = (account: string) => ({
    account,
    secret: fixture.secret,
    region: 'test',
  });
  const response = (path: string, method: string) =>
    page.waitForResponse(
      (item) =>
        new URL(item.url()).pathname === `/api/v1${path}` &&
        item.request().method() === method,
    );
  async function clearSecrets(target: Page) {
    expect(
      await target.evaluate((secret) => {
        const stored = [localStorage, sessionStorage].flatMap((storage) =>
          Object.keys(storage).map((key) => storage.getItem(key) ?? ''),
        );
        const inputs = Array.from(
          document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(
            'input,textarea',
          ),
        );
        return (
          !document.body.textContent?.includes(secret) &&
          inputs.every((input) => !input.value.includes(secret)) &&
          stored.every((value) => !value.includes(secret)) &&
          localStorage.length + sessionStorage.length === 0
        );
      }, fixture.secret),
    ).toBe(true);
  }
  phase('data-login');
  await page.goto('/login');
  await page.getByLabel('账号', { exact: true }).fill(admin.username);
  await page.getByLabel('密码', { exact: true }).fill(admin.password);
  const login = response('/auth/login', 'POST');
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const access: string = (await (await login).json()).data.access_token;
  await expect(page.getByRole('heading', { name: '个人资料' })).toBeVisible();
  await page.getByLabel('当前密码', { exact: true }).fill(admin.password);
  await page.getByRole('button', { name: '验证密码', exact: true }).click();
  await expect(
    page.getByText('密码验证完成，可以继续操作。', { exact: true }),
  ).toBeVisible();

  phase('data-type');
  await page.getByRole('link', { name: '数据类型', exact: true }).click();
  await page.getByLabel('类型代码', { exact: true }).fill('browser_dataset');
  await page.getByLabel('类型名称', { exact: true }).fill('浏览器数据验收');
  await page.getByLabel('类型定义（JSON对象）', { exact: true }).fill(
    JSON.stringify({
      mode: 'fields',
      scope: 'owner',
      pointers: ['/account'],
      fields: [{ pointer: '/account', kinds: ['string'] }],
      projections: [
        { code: 'region', pointer: '/region', low_sensitivity: true },
      ],
    }),
  );
  await page
    .getByLabel(
      '已确认去重范围及激活后冻结；type范围跨提交者拒重可能透露数据已存在',
    )
    .check();
  const created = response('/data-types', 'POST');
  await page.getByRole('button', { name: '创建草稿', exact: true }).click();
  const createdResponse = await created;
  expect(createdResponse.status()).toBe(201);
  const typeId: string = (await createdResponse.json()).data.id;
  await page
    .getByRole('button', {
      name: '浏览器数据验收 · draft · 版本1',
      exact: true,
    })
    .click();
  const confirm = '确认当前版本、去重范围和本次状态变更影响';
  await page.getByLabel(confirm, { exact: true }).check();
  const activate = response(`/data-types/${typeId}/status`, 'PUT');
  await page
    .getByRole('button', { name: '激活并冻结类型', exact: true })
    .click();
  expect((await activate).status()).toBe(200);
  await expect(
    page.getByRole('button', {
      name: '浏览器数据验收 · active · 版本2',
      exact: true,
    }),
  ).toBeVisible();

  phase('data-submit');
  await page.getByRole('link', { name: '数据中心', exact: true }).click();
  phase('data-type-picker');
  await verifyTypeSelection(page, '类型编号', typeId);
  phase('data-submit');
  let posts = 0;
  page.on('request', (item) => {
    if (
      new URL(item.url()).pathname === '/api/v1/data-records' &&
      item.method() === 'POST'
    )
      posts += 1;
  });
  async function submit(account: string) {
    await page.getByLabel('类型编号', { exact: true }).fill(typeId);
    await page
      .getByLabel('数据内容（JSON对象）', { exact: true })
      .fill(JSON.stringify(payload(account)));
    const result = response('/data-records', 'POST');
    await page.getByRole('button', { name: '提交数据', exact: true }).click();
    return result;
  }
  const accepted = await submit('first');
  expect(accepted.status()).toBe(201);
  expect(accepted.headers()['cache-control']).toContain('no-store');
  const first = (await accepted.json()).data;
  expect(Object.keys(first).sort()).toEqual([
    'created_at',
    'id',
    'owner_id',
    'projection',
    'submission_id',
    'type_id',
  ]);
  expect(first.projection).toEqual({ region: 'test' });
  await expect(
    page.getByText('数据已接收，未执行数据领取。', { exact: true }),
  ).toBeVisible();
  phase('data-list-filters');
  await verifyListFilters(page, {
    path: '/data-records',
    input: '筛选类型编号',
    query: '查询记录',
    reset: '重置记录筛选',
    typeId,
    count: 1,
    unit: '数据记录',
  });
  phase('data-statistics');
  await verifyStatisticOverview(page, 'records', { total: 1 });
  await clearSecrets(page);
  await page
    .getByRole('button', { name: '开始新的数据提交', exact: true })
    .click();
  phase('data-duplicate');
  expect((await submit('first')).status()).toBe(409);
  await expect(
    page.getByLabel('数据内容（JSON对象）', { exact: true }),
  ).toHaveValue('');
  await clearSecrets(page);

  phase('data-reconcile');
  await page
    .getByRole('button', { name: '开始新的数据提交', exact: true })
    .click();
  const submission = await page
    .getByLabel('提交编号（请保留用于核对）')
    .inputValue();
  await page.route(
    '**/api/v1/data-records',
    async (route) => {
      if (route.request().method() !== 'POST') return route.continue();
      const result = await route.fetch();
      expect(result.status()).toBe(201);
      await route.abort('failed');
    },
    { times: 1 },
  );
  await page.getByLabel('类型编号', { exact: true }).fill(typeId);
  await page
    .getByLabel('数据内容（JSON对象）', { exact: true })
    .fill(JSON.stringify(payload('lost')));
  await page.getByRole('button', { name: '提交数据', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '核对提交结果', exact: true }),
  ).toBeVisible();
  await clearSecrets(page);
  const lookup = page.waitForResponse(
    (item) =>
      new URL(item.url()).searchParams.get('submission_id') === submission,
  );
  await page.getByRole('button', { name: '核对提交结果', exact: true }).click();
  const matched = (await (await lookup).json()).data;
  expect(matched.total).toBe(1);
  expect(matched.items[0].submission_id).toBe(submission);
  expect(matched.items[0].owner_id).toBe(first.owner_id);
  await expect(
    page.getByText('已找到该提交编号对应的记录。', { exact: true }),
  ).toBeVisible();
  expect(posts).toBe(3);

  phase('data-concurrent');
  const wave = await page.evaluate(
    async ({ access, typeId, data }) => {
      const headers = { Authorization: `Bearer ${access}` };
      const before = await fetch('/api/v1/data-records', {
        headers,
        signal: AbortSignal.timeout(15_000),
      });
      if (before.status !== 200 || (await before.json()).data.total !== 2)
        throw new Error('Invalid measurement baseline');
      const start = performance.now();
      const samples = await Promise.all(
        Array.from({ length: 8 }, async () => {
          const began = performance.now();
          const result = await fetch('/api/v1/data-records', {
            signal: AbortSignal.timeout(15_000),
            method: 'POST',
            headers: {
              Authorization: `Bearer ${access}`,
              'Content-Type': 'application/json',
            },
            body: JSON.stringify({
              type_id: typeId,
              submission_id: crypto.randomUUID(),
              payload: data,
            }),
          });
          await result.json();
          return { status: result.status, ms: performance.now() - began };
        }),
      );
      return {
        samples,
        window: performance.now() - start,
        bytes: new TextEncoder().encode(JSON.stringify(data)).length,
      };
    },
    { access, typeId, data: payload('race') },
  );
  expect(wave.samples.filter((sample) => sample.status === 201)).toHaveLength(
    1,
  );
  expect(wave.samples.filter((sample) => sample.status === 409)).toHaveLength(
    7,
  );
  for (const status of [201, 409] as const)
    measurements.push(
      measurement(
        {
          name: status === 201 ? 'write_race_success' : 'write_race_duplicate',
          status,
          concurrency: 8,
          wave_requests: 8,
          records_before: 2,
          records_after: 3,
          payload_bytes: wave.bytes,
          warmup_requests: 0,
          window_ms: wave.window,
        },
        wave.samples
          .filter((sample) => sample.status === status)
          .map((sample) => sample.ms),
      ),
    );

  phase('data-measurements');
  for (const concurrency of [1, 4, 8] as const) {
    const measured = await page.evaluate(
      async ({ access, concurrency }) => {
        const headers = { Authorization: `Bearer ${access}` };
        const read = async () => {
          const began = performance.now();
          const result = await fetch('/api/v1/data-records', {
            headers,
            signal: AbortSignal.timeout(15_000),
          });
          const body = await result.json();
          if (
            result.status !== 200 ||
            body.data.total !== 3 ||
            body.data.items.length !== 3
          )
            throw new Error('Invalid measured metadata response');
          return performance.now() - began;
        };
        await read();
        const start = performance.now();
        const samples: number[] = [];
        // Fixed batches: 32 requests per cohort, never more than eight in flight.
        for (let offset = 0; offset < 32; offset += concurrency)
          samples.push(
            ...(await Promise.all(Array.from({ length: concurrency }, read))),
          );
        return { samples, window: performance.now() - start };
      },
      { access, concurrency },
    );
    measurements.push(
      measurement(
        {
          name: `metadata_c${concurrency}`,
          status: 200,
          concurrency,
          wave_requests: 32,
          records_before: 3,
          records_after: 3,
          payload_bytes: 0,
          warmup_requests: 1,
          window_ms: measured.window,
        },
        measured.samples,
      ),
    );
  }
  const originals = await page.evaluate(
    async ({ access, id, secret }) => {
      const samples: number[] = [];
      const start = performance.now();
      for (let index = 0; index < 8; index += 1) {
        const began = performance.now();
        const response = await fetch(`/api/v1/data-records/${id}/payload`, {
          headers: { Authorization: `Bearer ${access}` },
          signal: AbortSignal.timeout(15_000),
        });
        const body = await response.json();
        if (
          response.status !== 200 ||
          body.data.secret !== secret ||
          body.data.account !== 'first'
        )
          throw new Error('Invalid measured payload response');
        samples.push(performance.now() - began);
      }
      return { samples, window: performance.now() - start };
    },
    { access, id: first.id as string, secret: fixture.secret },
  );
  measurements.push(
    measurement(
      {
        name: 'payload_c1',
        status: 200,
        concurrency: 1,
        wave_requests: 8,
        records_before: 3,
        records_after: 3,
        payload_bytes: 0,
        warmup_requests: 0,
        window_ms: originals.window,
      },
      originals.samples,
    ),
  );

  phase('data-payload');
  await page.getByRole('link', { name: '查看已接收记录', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: '数据详情', exact: true }),
  ).toBeVisible();
  let reads = 0;
  page.on('request', (item) => {
    if (item.url().endsWith('/payload')) reads += 1;
  });
  await expect(
    page.getByRole('button', { name: '查看数据原文', exact: true }),
  ).toBeEnabled();
  expect(reads).toBe(0);
  for (let index = 0; index < 2; index += 1) {
    phase('data-hide');
    await page
      .getByRole('button', { name: '查看数据原文', exact: true })
      .click();
    await expect(page.getByLabel('数据原文', { exact: true })).toBeVisible();
    expect(
      (
        await page.getByLabel('数据原文', { exact: true }).textContent()
      )?.includes(fixture.secret),
    ).toBe(true);
    await page
      .getByRole('button', { name: '隐藏并清除原文', exact: true })
      .click();
    await expect(page.getByLabel('数据原文', { exact: true })).toHaveCount(0);
    await clearSecrets(page);
  }
  expect(reads).toBe(2);
  await page.getByRole('button', { name: '查看数据原文', exact: true }).click();
  await expect(page.getByLabel('数据原文', { exact: true })).toBeVisible();
  phase('data-navigation');
  await page.getByRole('link', { name: '返回数据中心', exact: true }).click();
  await expect(
    page.getByRole('heading', { name: '数据中心', exact: true }),
  ).toBeVisible();
  await expect(page.getByLabel('数据原文', { exact: true })).toHaveCount(0);
  await clearSecrets(page);

  phase('data-pause');
  await page.getByRole('link', { name: '数据类型', exact: true }).click();
  await page
    .getByRole('button', {
      name: '浏览器数据验收 · active · 版本2',
      exact: true,
    })
    .click();
  await expect(page.getByLabel('修订草稿定义', { exact: true })).toHaveCount(0);
  await page.getByLabel(confirm, { exact: true }).check();
  const pause = response(`/data-types/${typeId}/status`, 'PUT');
  await page.getByRole('button', { name: '暂停接收', exact: true }).click();
  expect((await pause).status()).toBe(200);
  const denied = await page.evaluate(
    async ({ access, typeId, data, submission }) => {
      const headers = { Authorization: `Bearer ${access}` };
      const result = await fetch('/api/v1/data-records', {
        method: 'POST',
        headers: { ...headers, 'Content-Type': 'application/json' },
        body: JSON.stringify({
          type_id: typeId,
          submission_id: submission,
          payload: data,
        }),
      });
      const history = await fetch(`/api/v1/data-records?type_id=${typeId}`, {
        headers,
      });
      return { write: result.status, total: (await history.json()).data.total };
    },
    { access, typeId, data: payload('paused'), submission: randomUUID() },
  );
  expect(denied).toEqual({ write: 409, total: 3 });
  await page.getByRole('link', { name: '数据中心', exact: true }).click();
  await page
    .getByRole('link', { name: matched.items[0].id, exact: true })
    .click();
  await page.getByRole('button', { name: '查看数据原文', exact: true }).click();
  await expect(page.getByLabel('数据原文', { exact: true })).toBeVisible();
  phase('data-logout');
  const logoutResponse = response('/auth/logout', 'POST');
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await clearSecrets(page);
  const loggedOut = await logoutResponse;
  expect(loggedOut.status()).toBe(200);
  await loggedOut.finished();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
  await clearSecrets(page);
  test.info().annotations.push({
    type: 'data-measurements',
    description: JSON.stringify(measurements),
  });
});

test('B18-MATRIX real owner boundaries machine scopes and role reduction', async ({
  page: rootPage,
  browser,
}) => {
  let page = rootPage;
  page.setDefaultTimeout(15_000);
  const memberContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
    ignoreHTTPSErrors: false,
  });
  try {
    test.setTimeout(180_000);
    const phase = (description: string) => {
      test.info().annotations.length = 0;
      test.info().annotations.push({ type: 'phase', description });
    };
    const root: { username: string; password: string } = JSON.parse(
      readFileSync('/credentials/admin.json', 'utf8'),
    );
    const members: Record<
      string,
      { id: string; username: string; password: string }
    > = JSON.parse(readFileSync('/credentials/data-members.json', 'utf8'));
    const secret: string = JSON.parse(
      readFileSync('/credentials/data.json', 'utf8'),
    ).secret;
    async function login(member: { username: string; password: string }) {
      if (new URL(page.url()).pathname !== '/login') await page.goto('/login');
      await expect(
        page.getByRole('button', { name: '登录', exact: true }),
      ).toBeEnabled();
      await page.getByLabel('账号', { exact: true }).fill(member.username);
      await page.getByLabel('密码', { exact: true }).fill(member.password);
      const received = page.waitForResponse(
        (r) =>
          r.url().endsWith('/auth/login') && r.request().method() === 'POST',
      );
      await page.getByRole('button', { name: '登录', exact: true }).click();
      const value: string = (await (await received).json()).data.access_token;
      await expect(
        page.getByRole('heading', { name: '个人资料', exact: true }),
      ).toBeVisible();
      return value;
    }
    async function reauth(password: string) {
      await page.getByLabel('当前密码', { exact: true }).fill(password);
      await page.getByRole('button', { name: '验证密码', exact: true }).click();
      await expect(
        page.getByText('密码验证完成，可以继续操作。', { exact: true }),
      ).toBeVisible();
    }
    async function http(
      access: string,
      path: string,
      method = 'GET',
      body?: unknown,
    ) {
      return page.evaluate(
        async ({ access, path, method, body }) => {
          const response = await fetch(`/api/v1${path}`, {
            signal: AbortSignal.timeout(15_000),
            method,
            headers: {
              Authorization: `Bearer ${access}`,
              ...(body === undefined
                ? {}
                : { 'Content-Type': 'application/json' }),
            },
            ...(body === undefined ? {} : { body: JSON.stringify(body) }),
          });
          return { status: response.status, body: await response.json() };
        },
        { access, path, method, body },
      );
    }
    async function logout() {
      const response = page.waitForResponse(
        (item) =>
          item.url().endsWith('/auth/logout') &&
          item.request().method() === 'POST',
        { timeout: 15_000 },
      );
      await page.getByRole('button', { name: '退出登录', exact: true }).click();
      const result = await response;
      expect(result.status()).toBe(200);
      await result.finished();
      await expect(
        page.getByRole('button', { name: '登录', exact: true }),
      ).toBeVisible();
    }
    phase('data-matrix-setup');
    const rootAccess = await login(root);
    await reauth(root.password);
    const foreignRecord: string = (await http(rootAccess, '/data-records')).body
      .data.items[0].id;
    const definition = {
      mode: 'fields',
      scope: 'owner',
      pointers: ['/account'],
      projections: [
        { code: 'region', pointer: '/region', low_sensitivity: true },
      ],
    };
    const created = await http(rootAccess, '/data-types', 'POST', {
      code: 'browser_matrix',
      name: 'Matrix',
      definition,
    });
    expect(created.status).toBe(201);
    const typeId: string = created.body.data.id;
    expect(
      (
        await http(rootAccess, `/data-types/${typeId}/status`, 'PUT', {
          expected_revision: 1,
          status: 'active',
        })
      ).status,
    ).toBe(200);
    const data = { account: 'matrix', region: 'test', secret };
    const submit = (access: string) =>
      http(access, '/data-records', 'POST', {
        type_id: typeId,
        submission_id: randomUUID(),
        payload: data,
      });
    const machine = members.api_user!;
    phase('data-machine');
    await page.goto(`/users/${machine.id}/tokens`);
    await page.getByRole('button', { name: '签发 Token', exact: true }).click();
    const scopeLabels = [
      '读取安全数据类型目录',
      '提交自身数据',
      '查询自身数据元信息',
      '读取自身数据原文（敏感内容）',
    ];
    for (const label of ['读取自身资料', ...scopeLabels])
      await expect(page.getByLabel(label, { exact: true })).not.toBeChecked();
    await page
      .getByLabel('Token 名称', { exact: true })
      .fill('data-matrix-full');
    await page.getByLabel('有效期（天）', { exact: true }).fill('1');
    for (const label of scopeLabels)
      await page.getByLabel(label, { exact: true }).check();
    await page.getByRole('button', { name: '确认签发', exact: true }).click();
    const tokenField = page.getByLabel('API Token 原文', { exact: true });
    await expect(tokenField).toBeVisible();
    const token = await tokenField.inputValue();
    await page
      .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
      .click();
    await expect(tokenField).toHaveCount(0);
    expect((await http(token, '/data-types')).status).toBe(200);
    const accepted = await submit(token);
    expect(accepted.status).toBe(201);
    const machineRecord: string = accepted.body.data.id;
    expect(accepted.body.data.owner_id).toBe(machine.id);
    expect((await http(token, '/data-records')).body.data.total).toBe(1);
    expect((await http(token, `/data-records/${foreignRecord}`)).status).toBe(
      404,
    );
    expect(
      (await http(token, `/data-records/${foreignRecord}/payload`)).status,
    ).toBe(404);
    expect(
      (await http(token, `/data-records/${machineRecord}/payload`)).status,
    ).toBe(200);
    expect(
      (await http(rootAccess, `/data-records/${machineRecord}/payload`)).status,
    ).toBe(200);
    expect(
      (
        await http(token, '/data-types', 'POST', {
          code: 'forbidden_type',
          name: 'Denied',
          definition,
        })
      ).status,
    ).toBe(403);
    const limited = await http(
      rootAccess,
      `/users/${machine.id}/tokens`,
      'POST',
      { name: 'data-matrix-read', scopes: ['data.read'], expires_in_days: 1 },
    );
    expect(limited.status).toBe(201);
    const limitedToken: string = limited.body.data.token;
    expect((await http(limitedToken, '/data-types')).status).toBe(403);
    expect(
      (await http(limitedToken, `/data-records/${machineRecord}`)).status,
    ).toBe(200);
    expect(
      (await http(limitedToken, `/data-records/${machineRecord}/payload`))
        .status,
    ).toBe(403);
    expect((await submit(limitedToken)).status).toBe(403);
    expect(
      (
        await http(
          rootAccess,
          `/users/${machine.id}/tokens/${limited.body.data.id}`,
          'DELETE',
        )
      ).status,
    ).toBe(200);
    expect((await http(limitedToken, '/data-records')).status).toBe(401);
    // The actual one-time UI token's identifier is encoded in its public middle segment.
    expect(
      (
        await http(
          rootAccess,
          `/users/${machine.id}/tokens/${token.split('.')[1]}`,
          'DELETE',
        )
      ).status,
    ).toBe(200);
    expect((await http(token, `/data-records/${machineRecord}`)).status).toBe(
      401,
    );
    page = await memberContext.newPage();
    page.setDefaultTimeout(15_000);

    phase('data-member');
    const member = members.user!;
    const memberAccess = await login(member);
    const own = await submit(memberAccess);
    expect(own.status).toBe(201);
    const memberRecord: string = own.body.data.id;
    const ownPage = await http(memberAccess, '/data-records');
    expect(ownPage.body.data.total).toBe(1);
    expect(
      ownPage.body.data.items.every(
        (item: { owner_id: string }) => item.owner_id === member.id,
      ),
    ).toBe(true);
    expect(
      (await http(memberAccess, `/data-records/${machineRecord}`)).status,
    ).toBe(404);
    expect(
      (await http(memberAccess, `/data-records?owner_id=${machine.id}`)).status,
    ).toBe(403);
    expect(
      (await http(memberAccess, `/data-records/${memberRecord}/payload`))
        .status,
    ).toBe(403);
    await reauth(member.password);
    expect(
      (await http(memberAccess, `/data-records/${machineRecord}/payload`))
        .status,
    ).toBe(404);
    await page.getByRole('link', { name: '数据类型', exact: true }).click();
    await expect(
      page.getByRole('heading', { name: '数据类型', exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole('button', { name: '创建草稿', exact: true }),
    ).toHaveCount(0);
    await page.getByRole('link', { name: '数据中心', exact: true }).click();
    await page.getByRole('link', { name: memberRecord, exact: true }).click();
    await page
      .getByRole('button', { name: '查看数据原文', exact: true })
      .click();
    await expect(page.getByLabel('数据原文', { exact: true })).toBeVisible();
    expect(
      (
        await page.getByLabel('数据原文', { exact: true }).textContent()
      )?.includes(secret),
    ).toBe(true);
    await logout();
    expect(
      await page.evaluate(
        (value) => document.body.textContent?.includes(value),
        secret,
      ),
    ).toBe(false);

    phase('data-admin');
    const admin = members.admin!;
    const adminAccess = await login(admin);
    phase('data-admin-submit');
    const adminResult = await submit(adminAccess);
    expect(adminResult.status).toBe(201);
    const adminRecord: string = adminResult.body.data.id;
    phase('data-admin-scope');
    expect(
      (await http(adminAccess, `/data-records?type_id=${typeId}`)).body.data
        .total,
    ).toBe(3);
    expect(
      (await http(adminAccess, `/data-records/${memberRecord}`)).status,
    ).toBe(200);
    phase('data-admin-proof');
    await reauth(admin.password);
    expect(
      (await http(adminAccess, `/data-records/${memberRecord}/payload`)).status,
    ).toBe(404);
    phase('data-admin-foreign');
    await page.getByRole('link', { name: '数据中心', exact: true }).click();
    await page.getByRole('link', { name: memberRecord, exact: true }).click();
    await expect(
      page.getByRole('heading', { name: '数据详情', exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole('button', { name: '查看数据原文', exact: true }),
    ).toHaveCount(0);
    await page.getByRole('link', { name: '返回数据中心', exact: true }).click();
    phase('data-admin-own');
    await page.getByRole('link', { name: adminRecord, exact: true }).click();
    await page
      .getByRole('button', { name: '查看数据原文', exact: true })
      .click();
    await expect(page.getByLabel('数据原文', { exact: true })).toBeVisible();
    phase('data-late');
    await page
      .getByRole('button', { name: '隐藏并清除原文', exact: true })
      .click();
    let release = () => {};
    let started = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const fetched = new Promise<void>((resolve) => {
      started = resolve;
    });
    const rawPath = `**/api/v1/data-records/${adminRecord}/payload`;
    await page.route(
      rawPath,
      async (route) => {
        const actual = await route.fetch();
        expect(actual.status()).toBe(200);
        started();
        await gate;
        await route.fulfill({ response: actual });
      },
      { times: 1 },
    );
    try {
      const delivered = page.waitForResponse((item) =>
        item.url().endsWith(`/data-records/${adminRecord}/payload`),
      );
      await page
        .getByRole('button', { name: '查看数据原文', exact: true })
        .click();
      await fetched;
      await page.goBack();
      await expect(
        page.getByRole('heading', { name: '数据中心', exact: true }),
      ).toBeVisible();
      release();
      await (await delivered).finished();
      await page.evaluate(
        () =>
          new Promise<void>((resolve) =>
            requestAnimationFrame(() => requestAnimationFrame(() => resolve())),
          ),
      );
      await expect(page.getByLabel('数据原文', { exact: true })).toHaveCount(0);
      expect(
        await page.evaluate(
          (value) => document.body.textContent?.includes(value),
          secret,
        ),
      ).toBe(false);
    } finally {
      release();
      await page.unroute(rawPath);
    }
    await page.getByRole('link', { name: adminRecord, exact: true }).click();
    await page
      .getByRole('button', { name: '查看数据原文', exact: true })
      .click();
    await expect(page.getByLabel('数据原文', { exact: true })).toBeVisible();
    phase('data-role-change');
    expect(
      (
        await http(rootAccess, `/users/${admin.id}/role`, 'PUT', {
          role_code: 'user',
        })
      ).status,
    ).toBe(200);
    await page.getByRole('button', { name: '更新权限', exact: true }).click();
    await expect(page.getByLabel('数据原文', { exact: true })).toHaveCount(0);
    expect(
      (await http(adminAccess, `/data-records/${memberRecord}`)).status,
    ).toBe(404);
    await page.getByRole('link', { name: '返回数据中心', exact: true }).click();
    await expect(
      page.getByRole('heading', { name: '数据中心', exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole('link', { name: memberRecord, exact: true }),
    ).toHaveCount(0);
    await expect(
      page.getByRole('link', { name: adminRecord, exact: true }),
    ).toBeVisible();
    expect((await http(adminAccess, '/data-records')).body.data.total).toBe(1);
    await logout();
    expect(
      await page.evaluate(() => localStorage.length + sessionStorage.length),
    ).toBe(0);
    page = rootPage;
    await logout();
  } finally {
    await memberContext.close();
  }
});
