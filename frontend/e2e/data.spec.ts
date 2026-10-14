import { readFileSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { test, expect, type Page } from '@playwright/test';

test('B17-DATA encrypted receive reject reconcile and clear', async ({
  page,
}) => {
  test.setTimeout(180_000);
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
  const statuses = await page.evaluate(
    async ({ access, typeId, data }) => {
      return Promise.all(
        Array.from({ length: 8 }, async () => {
          const result = await fetch('/api/v1/data-records', {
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
          return result.status;
        }),
      );
    },
    { access, typeId, data: payload('race') },
  );
  expect(statuses.filter((status) => status === 201)).toHaveLength(1);
  expect(statuses.filter((status) => status === 409)).toHaveLength(7);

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
  await page.getByRole('link', { name: '返回数据中心', exact: true }).click();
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
      const history = await fetch('/api/v1/data-records', { headers });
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
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
  await clearSecrets(page);
});
