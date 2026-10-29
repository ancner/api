import { readFileSync } from 'node:fs';
import { test, expect, type Page } from '@playwright/test';
import { openAccount } from './account';

type Credentials = { username: string; password: string };

function response(page: Page, path: string, method: string) {
  return page.waitForResponse(
    (item) =>
      new URL(item.url()).pathname === `/api/v1${path}` &&
      item.request().method() === method,
  );
}

test('B19-CLAIMS claim order result reporting and release', async ({
  page,
}) => {
  test.setTimeout(180_000);
  page.setDefaultTimeout(15_000);
  expect(process.getuid?.()).toBe(1000);
  expect(process.version).toBe('v20.20.2');
  expect(page.context().browser()?.version().startsWith('156.')).toBe(true);
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const admin: Credentials = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const fixture: { secret: string } = JSON.parse(
    readFileSync('/credentials/data.json', 'utf8'),
  );

  phase('claim-login');
  await page.goto('/login');
  await page.getByLabel('账号', { exact: true }).fill(admin.username);
  await page.getByLabel('密码', { exact: true }).fill(admin.password);
  const login = response(page, '/auth/login', 'POST');
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const access: string = (await (await login).json()).data.access_token;
  await openAccount(page);
  await page.getByLabel('当前密码', { exact: true }).fill(admin.password);
  await page.getByRole('button', { name: '验证密码', exact: true }).click();
  await expect(
    page.getByText('密码验证完成，可以继续操作。', { exact: true }),
  ).toBeVisible();

  phase('claim-setup');
  await page.getByRole('link', { name: '数据模型', exact: true }).click();
  await page.getByRole('button', { name: '新建数据模型', exact: true }).click();
  const designer = page.getByRole('dialog', { name: '新建数据模型' });
  await designer.getByLabel('模型名称', { exact: true }).fill('领取验收');
  await designer.getByLabel('模型代码').fill('browser_claims');
  await designer.getByLabel('快速添加字段').fill('account, secret, region');
  await designer.getByRole('button', { name: '添加', exact: true }).click();
  for (const field of ['account', 'secret'])
    await designer.getByLabel(`${field}在列表显示`, { exact: true }).uncheck();
  const created = response(page, '/data-types', 'POST');
  await designer
    .getByRole('button', { name: '创建数据模型', exact: true })
    .click();
  const typeId: string = (await (await created).json()).data.id;
  const activated = response(page, `/data-types/${typeId}/status`, 'PUT');
  await page
    .getByRole('button', { name: '启用并开始接收', exact: true })
    .click();
  expect((await activated).status()).toBe(200);
  // Three records, submitted as a member through the model's own route.
  for (const account of ['c1', 'c2', 'c3']) {
    const sent = await page.request.post('/api/v1/open/create', {
      headers: { Authorization: `Bearer ${access}` },
      data: {
        model: 'browser_claims',
        data: { account, secret: fixture.secret, region: 'test' },
      },
    });
    expect(sent.status()).toBe(201);
  }

  phase('claim-first');
  await page.getByRole('link', { name: '领取中心', exact: true }).click();
  await page
    .locator('label')
    .filter({ hasText: '数据模型' })
    .locator('select')
    .selectOption({ label: '领取验收（browser_claims）' });
  await page.getByRole('spinbutton').fill('2');
  await page
    .getByLabel('领取顺序', { exact: true })
    .selectOption({ label: '先进先出' });
  await page.getByRole('button', { name: '领取 2 条', exact: true }).click();
  await expect(page.getByText(/已领取 2 条/)).toBeVisible();
  const first = page.getByLabel('领取数据1', { exact: true });
  const second = page.getByLabel('领取数据2', { exact: true });
  await expect(first).toContainText('c1');
  await expect(second).toContainText('c2');
  await expect(first).toContainText(fixture.secret);

  phase('claim-report');
  await page.getByRole('button', { name: '标记已成功' }).first().click();
  await expect(page.getByText('已标记为“已成功”。')).toBeVisible();
  await page.getByRole('button', { name: '放回未使用' }).first().click();
  await expect(
    page.getByText('已放回“未使用”，可以被再次领取。'),
  ).toBeVisible();

  phase('claim-second');
  await page.getByRole('spinbutton').fill('1');
  await page.getByRole('button', { name: '领取 1 条', exact: true }).click();
  await expect(page.getByText(/已领取 1 条/)).toBeVisible();
  // The released record is the oldest unused one, so first-in-first-out returns it.
  await expect(page.getByLabel('领取数据1', { exact: true })).toContainText(
    'c2',
  );

  phase('claim-list');
  await page.getByRole('link', { name: '数据列表', exact: true }).click();
  await expect(page.getByText(/^共 \d+ 条$/).first()).toBeVisible();
  await page
    .getByRole('combobox', { name: '数据模型', exact: true })
    .selectOption({ value: typeId });
  await expect(
    page.getByText('共 3 条', { exact: true }).first(),
  ).toBeVisible();
  const state = (seq: string, label: string) =>
    expect(
      page
        .getByRole('row')
        .filter({ has: page.getByRole('cell', { name: seq, exact: true }) })
        .filter({ hasText: label }),
    ).toHaveCount(1);
  await state('1', '已成功');
  await state('2', '已使用');
  await state('3', '未使用');

  phase('claim-logout');
  const out = response(page, '/auth/logout', 'POST');
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  expect((await out).status()).toBe(200);
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
});
