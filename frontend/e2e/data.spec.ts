import { readFileSync } from 'node:fs';
import { test, expect, request, type Page } from '@playwright/test';
import { openAccount } from './account';

type Credentials = { username: string; password: string };

const record = (account: string, secret: string) => ({
  account,
  secret,
  region: 'test',
});

function phaseOf() {
  return (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
}

/** Wait for the next response of the given API path and method. */
function response(page: Page, path: string, method: string) {
  return page.waitForResponse(
    (item) =>
      new URL(item.url()).pathname === `/api/v1${path}` &&
      item.request().method() === method,
  );
}

async function login(page: Page, admin: Credentials) {
  await page.goto('/login');
  await page.getByLabel('账号', { exact: true }).fill(admin.username);
  await page.getByLabel('密码', { exact: true }).fill(admin.password);
  const reply = response(page, '/auth/login', 'POST');
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const access: string = (await (await reply).json()).data.access_token;
  await openAccount(page);
  await page.getByLabel('当前密码', { exact: true }).fill(admin.password);
  await page.getByRole('button', { name: '验证密码', exact: true }).click();
  await expect(
    page.getByText('密码验证完成，可以继续操作。', { exact: true }),
  ).toBeVisible();
  return access;
}

/** Create and enable a model through the designer; returns its id. */
async function createModel(
  page: Page,
  name: string,
  code: string,
  visible: string[],
) {
  const fields = ['account', 'secret', 'region'];
  await page.getByRole('link', { name: '数据模型', exact: true }).click();
  await page.getByRole('button', { name: '新建数据模型', exact: true }).click();
  const dialog = page.getByRole('dialog', { name: '新建数据模型' });
  await dialog.getByLabel('模型名称', { exact: true }).fill(name);
  await dialog.getByLabel('模型代码').fill(code);
  await dialog.getByLabel('快速添加字段').fill(fields.join(', '));
  await dialog.getByRole('button', { name: '添加', exact: true }).click();
  for (const field of fields) {
    const box = dialog.getByLabel(`${field}在列表显示`, { exact: true });
    if (visible.includes(field)) await box.check();
    else await box.uncheck();
  }
  const created = response(page, '/data-types', 'POST');
  await dialog
    .getByRole('button', { name: '创建数据模型', exact: true })
    .click();
  const result = await created;
  expect(result.status()).toBe(201);
  const typeId: string = (await result.json()).data.id;
  // The detail drawer opens on the new draft; enabling it starts receiving data.
  const activate = response(page, `/data-types/${typeId}/status`, 'PUT');
  await page
    .getByRole('button', { name: '启用并开始接收', exact: true })
    .click();
  expect((await activate).status()).toBe(200);
  await expect(
    page.getByText(`“${name}”已启用，现在可以接收数据。`),
  ).toBeVisible();
  return typeId;
}

test('B17-DATA encrypted receive reject view and logout', async ({ page }) => {
  test.setTimeout(180_000);
  page.setDefaultTimeout(15_000);
  expect(process.getuid?.()).toBe(1000);
  expect(process.version).toBe('v20.20.2');
  expect(page.context().browser()?.version().startsWith('156.')).toBe(true);
  const phase = phaseOf();
  const admin: Credentials = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const fixture: { secret: string } = JSON.parse(
    readFileSync('/credentials/data.json', 'utf8'),
  );

  phase('data-login');
  await login(page, admin);

  phase('data-type');
  // Only "region" is stored in plain text for the list; the secret never is.
  const typeId = await createModel(page, '浏览器数据验收', 'browser_dataset', [
    'region',
  ]);

  phase('data-submit');
  await page.getByRole('link', { name: '数据列表', exact: true }).click();
  await page.getByRole('button', { name: '新增数据', exact: true }).click();
  const form = page.getByRole('dialog', { name: '新增数据' });
  await form
    .getByRole('combobox', { name: '数据模型' })
    .selectOption({ label: '浏览器数据验收（browser_dataset）' });
  async function submit(account: string) {
    const values = record(account, fixture.secret);
    await form
      .getByRole('textbox', { name: 'account文本' })
      .fill(values.account);
    await form.getByRole('textbox', { name: 'secret文本' }).fill(values.secret);
    await form.getByRole('textbox', { name: 'region文本' }).fill(values.region);
    const sent = response(page, '/data-records', 'POST');
    await form.getByRole('button', { name: '提交', exact: true }).click();
    return sent;
  }
  const accepted = await submit('first');
  expect(accepted.status()).toBe(201);
  expect(accepted.headers()['cache-control']).toContain('no-store');
  await expect(
    page.getByText('已保存。本次共添加 1 条，可以继续填写下一条。'),
  ).toBeVisible();

  phase('data-duplicate');
  const duplicate = await submit('first');
  expect(duplicate.status()).toBe(409);
  await expect(page.getByText('重复数据，已拒绝')).toBeVisible();
  const second = await submit('second');
  expect(second.status()).toBe(201);
  await form.getByRole('button', { name: '完成', exact: true }).click();

  phase('data-list');
  await expect(page.getByText(/^共 \d+ 条$/).first()).toBeVisible();
  await page
    .getByRole('combobox', { name: '数据模型', exact: true })
    .selectOption({ value: typeId });
  const rows = page.getByRole('row').filter({ hasText: '未使用' });
  await expect(rows).toHaveCount(2);
  await expect(
    rows.first().getByRole('cell', { name: 'test', exact: true }),
  ).toBeVisible();
  // Hidden fields are neither listed nor kept in the page after submission.
  expect(
    await page.evaluate(
      (secret) =>
        !document.body.textContent?.includes(secret) &&
        localStorage.length + sessionStorage.length === 0,
      fixture.secret,
    ),
  ).toBe(true);

  phase('data-payload');
  await rows.first().click();
  const drawer = page.getByRole('dialog', { name: '数据详情' });
  const payload = page.waitForResponse(
    (item) =>
      /\/api\/v1\/data-records\/[^/]+\/payload$/.test(
        new URL(item.url()).pathname,
      ) && item.request().method() === 'GET',
  );
  await drawer
    .getByRole('button', { name: '查看完整原文', exact: true })
    .click();
  const shown = await payload;
  expect(shown.status()).toBe(200);
  expect(shown.headers()['cache-control']).toContain('no-store');
  await expect(drawer.getByText(fixture.secret, { exact: true })).toBeVisible();
  phase('data-hide');
  await drawer.getByRole('button', { name: '隐藏原文', exact: true }).click();
  await expect(drawer.getByText(fixture.secret, { exact: true })).toHaveCount(
    0,
  );
  expect(
    await page.evaluate(
      (secret) =>
        !document.body.textContent?.includes(secret) &&
        localStorage.length + sessionStorage.length === 0,
      fixture.secret,
    ),
  ).toBe(true);

  phase('data-status');
  const marked = page.waitForResponse(
    (item) =>
      /\/api\/v1\/data-records\/[^/]+\/status$/.test(
        new URL(item.url()).pathname,
      ) && item.request().method() === 'PUT',
  );
  await drawer.getByRole('button', { name: '已使用', exact: true }).click();
  expect((await marked).status()).toBe(200);
  await drawer.getByRole('button', { name: '关闭', exact: true }).click();

  phase('data-logout');
  const out = response(page, '/auth/logout', 'POST');
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  expect((await out).status()).toBe(200);
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
});

test('B18-PUBLIC per-method public access through the real entry', async ({
  page,
}) => {
  test.setTimeout(180_000);
  page.setDefaultTimeout(15_000);
  expect(process.getuid?.()).toBe(1000);
  const phase = phaseOf();
  const admin: Credentials = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const fixture: { secret: string } = JSON.parse(
    readFileSync('/credentials/data.json', 'utf8'),
  );
  const code = 'browser_matrix';
  const body = (account: string) => ({
    model: code,
    data: record(account, fixture.secret),
  });
  // A client without cookies or tokens: whatever it can do is open to anyone.
  const note = (status: number) => {
    test.info().annotations.push({
      type: 'appliance-http-status',
      description: String(status),
    });
  };
  const guest = await request.newContext({ baseURL: 'https://api.test:8443' });
  try {
    phase('matrix-login');
    await login(page, admin);
    phase('matrix-setup');
    await createModel(page, '公开接口验收', code, ['region']);

    phase('matrix-closed');
    // Every method defaults to members only, so a guest is turned away.
    const closed = await guest.post('/api/v1/open/create', { data: body('a') });
    note(closed.status());
    expect([401, 403, 404]).toContain(closed.status());

    phase('matrix-open');
    await page
      .getByRole('row')
      .filter({ hasText: code })
      .getByRole('cell', { name: '公开接口验收', exact: true })
      .click();
    const drawer = page.getByRole('dialog', { name: '公开接口验收' });
    await drawer
      .getByRole('combobox', { name: 'create 权限', exact: true })
      .selectOption({ label: '公开' });
    const saved = page.waitForResponse(
      (item) =>
        /\/api\/v1\/data-types\/[^/]+\/settings$/.test(
          new URL(item.url()).pathname,
        ) && item.request().method() === 'PUT',
    );
    await drawer.getByRole('button', { name: '保存规则', exact: true }).click();
    expect((await saved).status()).toBe(200);

    phase('matrix-guest');
    const created = await guest.post('/api/v1/open/create', {
      data: body('a'),
    });
    note(created.status());
    expect(created.status()).toBe(201);
    expect((await created.json()).id).toBe(1);
    expect(created.headers()['cache-control']).toContain('no-store');
    const again = await guest.post('/api/v1/open/create', { data: body('a') });
    note(again.status());
    expect(again.status()).toBe(409);
    // Only the opened method is public; reading stays closed.
    const listed = await guest.post('/api/v1/open/list', {
      data: { model: code },
    });
    note(listed.status());
    expect([401, 403, 404]).toContain(listed.status());

    phase('matrix-list');
    await drawer.getByRole('button', { name: '关闭', exact: true }).click();
    await page.getByRole('link', { name: '数据列表', exact: true }).click();
    await expect(page.getByText(/^共 \d+ 条$/).first()).toBeVisible();
    await page
      .getByRole('combobox', { name: '数据模型', exact: true })
      .selectOption({ label: '公开接口验收（browser_matrix）' });
    const rows = page.getByRole('row').filter({ hasText: '游客（公开）' });
    await expect(rows).toHaveCount(1);

    phase('matrix-logout');
    const out = response(page, '/auth/logout', 'POST');
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    expect((await out).status()).toBe(200);
  } finally {
    await guest.dispose();
  }
});
