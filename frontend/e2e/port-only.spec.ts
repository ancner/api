import { readFileSync } from 'node:fs';
import { test, expect, type Page } from '@playwright/test';

const base = 'http://api.test:8080';
const credentials: { username: string; password: string; setup_code: string } =
  JSON.parse(readFileSync('/credentials/appliance.json', 'utf8'));
const account = (page: Page) =>
  page.getByRole('heading', { name: '个人资料', exact: true });
async function login(page: Page) {
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await page.getByLabel('账号', { exact: true }).fill(credentials.username);
  await page.getByLabel('密码', { exact: true }).fill(credentials.password);
  await page.getByRole('button', { name: '登录', exact: true }).click();
  await expect(account(page)).toBeVisible();
}

test('B25-HTTP shared refresh new pages logout and HTTPS separation', async ({
  page,
  context,
}) => {
  test.setTimeout(120_000);
  test
    .info()
    .annotations.push({ type: 'phase', description: 'http-shared-baseline' });
  await page.goto(base);
  expect(await page.evaluate(() => !isSecureContext && !navigator.locks)).toBe(
    true,
  );
  if (process.env.AUTO_PHASE !== 'restart') {
    await page.getByLabel('一次性设置码').fill(credentials.setup_code);
    await page.getByLabel('管理员账号').fill(credentials.username);
    await page.getByLabel('显示名称').fill('HTTP 自动部署验收');
    await page.getByLabel('管理员密码').fill(credentials.password);
    await page.getByLabel('确认密码').fill(credentials.password);
    await page.getByRole('button', { name: '创建超级管理员' }).click();
  }
  let logins = 0;
  let access = '';
  const refreshes = new Set<string>();
  let reused = false;
  let cookieResponse = false;
  context.on('request', (request) => {
    if (!request.url().startsWith(base + '/api/')) return;
    const headers = request.headers();
    if (headers.authorization) access = headers.authorization;
    if (request.url().endsWith('/auth/login')) logins += 1;
    if (request.url().endsWith('/auth/refresh') && headers['x-refresh-token']) {
      const key = headers['x-refresh-token'];
      if (refreshes.has(key)) reused = true;
      refreshes.add(key);
    }
  });
  context.on('response', (response) => {
    if (response.url().startsWith(base + '/api/v1/auth/')) {
      if (response.headers()['set-cookie']) cookieResponse = true;
    }
  });
  await login(page);
  async function currentSession() {
    const response = await context.request.get(base + '/api/v1/me/sessions', {
      headers: { Authorization: access },
    });
    expect(response.status()).toBe(200);
    const body: { data: { items: { id: string; is_current: boolean }[] } } =
      await response.json();
    return body.data.items.find((item) => item.is_current)?.id;
  }
  const sid = await currentSession();
  expect(Boolean(sid)).toBe(true);
  await page.reload();
  await expect(account(page)).toBeVisible();
  const a = await context.newPage();
  const b = await context.newPage();
  // Disable notifications: database serialization and polling must suffice.
  await b.addInitScript(() => {
    Object.defineProperty(globalThis, 'BroadcastChannel', { value: undefined });
  });
  await Promise.all([a.goto(base + '/account'), b.goto(base + '/account')]);
  await expect(account(a)).toBeVisible();
  await expect(account(b)).toBeVisible();
  expect(await currentSession()).toBe(sid);
  expect(logins).toBe(1);
  expect(reused).toBe(false);
  expect(cookieResponse).toBe(false);
  expect(
    await page.evaluate(async () => {
      const dbs = await indexedDB.databases();
      return (
        dbs.filter((db) => db.name === 'api-platform-http-auth-v1').length ===
          1 &&
        localStorage.length === 0 &&
        sessionStorage.length === 0
      );
    }),
  ).toBe(true);
  await a.getByRole('button', { name: '退出登录', exact: true }).click();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
  await expect(
    b.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
  await b.reload();
  await expect(
    b.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
  const secure = await context.newPage();
  await secure.goto('https://api.test:8443/login');
  await login(secure);
  expect(
    (await context.cookies()).some(
      (cookie) =>
        cookie.name.includes('refresh') && cookie.secure && cookie.httpOnly,
    ),
  ).toBe(true);
  expect(
    await secure.evaluate(async () =>
      (await indexedDB.databases()).every(
        (db) => db.name !== 'api-platform-http-auth-v1',
      ),
    ),
  ).toBe(true);
  await secure.getByRole('button', { name: '退出登录', exact: true }).click();
  await Promise.all([a.close(), b.close(), secure.close()]);
});

test('B26-HTTP consumed response loss cannot be replayed by another page', async ({
  page,
  context,
}) => {
  test.setTimeout(120_000);
  test.info().annotations.push({
    type: 'phase',
    description: 'http-shared-interruption',
  });
  await page.goto(base + '/login');
  await login(page);
  let consumed = false;
  await page.route('**/api/v1/auth/refresh', async (route) => {
    const response = await route.fetch();
    expect(response.status()).toBe(200);
    consumed = true;
    await route.abort('failed');
  });
  await page.reload();
  await expect.poll(() => consumed).toBe(true);
  await page.close();
  const fresh = await context.newPage();
  let attempts = 0;
  fresh.on('request', (request) => {
    if (request.url().endsWith('/auth/refresh')) attempts += 1;
  });
  await fresh.goto(base + '/account');
  await expect(
    fresh.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled({ timeout: 20_000 });
  expect(attempts).toBe(0);
  await login(fresh);
  await fresh.getByRole('button', { name: '退出登录', exact: true }).click();
  await fresh.close();
});
