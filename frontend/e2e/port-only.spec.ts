import { readFileSync } from 'node:fs';
import { test, expect, type Page } from '@playwright/test';
import { openAccount } from './account';

const base = 'http://api.test:8080';
const credentials: { username: string; password: string; setup_code: string } =
  JSON.parse(readFileSync('/credentials/appliance.json', 'utf8'));
const account = (page: Page) =>
  page.getByRole('heading', { name: '个人资料', exact: true });
const landing = (page: Page) =>
  page.getByRole('heading', { name: '概览', exact: true });
async function login(page: Page, recovering = false) {
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await page.getByLabel('账号', { exact: true }).fill(credentials.username);
  await page.getByLabel('密码', { exact: true }).fill(credentials.password);
  await page.getByRole('button', { name: '登录', exact: true }).click();
  // Explicit recovery waits the approved 10 seconds before superseding an
  // unknown operation. Other logins retain the original assertion deadline.
  await expect(landing(page)).toBeVisible(
    recovering ? { timeout: 15_000 } : {},
  );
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
  await openAccount(page);
  await page.getByLabel('当前密码', { exact: true }).fill(credentials.password);
  await page.getByRole('button', { name: '验证密码', exact: true }).click();
  await expect(page.getByText('密码验证完成，可以继续操作。')).toBeVisible();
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

test('B27-HTTP storage whitelist invalid binding and unavailable storage refuse fallback', async ({
  page,
  context,
}) => {
  test.setTimeout(120_000);
  test
    .info()
    .annotations.push({ type: 'phase', description: 'http-shared-storage' });
  await page.goto(base + '/login');
  await login(page);
  await openAccount(page);
  expect(
    await page.evaluate(async () => {
      const db = await new Promise<IDBDatabase>((resolve) => {
        const request = indexedDB.open('api-platform-http-auth-v1', 1);
        request.onsuccess = () => resolve(request.result);
      });
      return await new Promise<boolean>((resolve, reject) => {
        const tx = db.transaction('auth', 'readwrite');
        const store = tx.objectStore('auth');
        const request = store.get('current');
        let valid = false;
        request.onsuccess = () => {
          const record = request.result as Record<string, unknown>;
          const keys = [
            'version',
            'installation_id',
            'origin',
            'generation',
            'revision',
            'phase',
            'refresh_token',
            'csrf_token',
            'refresh_expires_at',
          ];
          valid =
            record.phase === 'ready' &&
            Object.keys(record).every((key) => keys.includes(key)) &&
            new TextEncoder().encode(JSON.stringify(record)).length <= 4096;
          store.put(
            {
              ...record,
              installation_id: '00000000-0000-4000-8000-000000000000',
            },
            'current',
          );
        };
        tx.oncomplete = () => {
          db.close();
          resolve(valid);
        };
        tx.onerror = () => {
          db.close();
          reject(new Error('fixed storage probe failed'));
        };
      });
    }),
  ).toBe(true);
  let attempts = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/auth/refresh')) attempts += 1;
  });
  await page.reload();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(attempts).toBe(0);
  await login(page);
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  const blocked = await context.newPage();
  await blocked.addInitScript(() => {
    Object.defineProperty(indexedDB, 'open', {
      value: () => {
        throw new Error('synthetic blocked storage');
      },
    });
  });
  let secretCalls = 0;
  blocked.on('request', (request) => {
    if (request.url().includes('/api/v1/auth/')) secretCalls += 1;
  });
  await blocked.goto(base + '/login');
  await expect(
    blocked.getByText('浏览器登录存储不可用，请检查浏览器设置后重新登录。'),
  ).toBeVisible();
  expect(secretCalls).toBe(0);
  await blocked.close();
});

test('B26-HTTP consumed response loss cannot be replayed by another page', async ({
  page,
  context,
}) => {
  test.setTimeout(120_000);
  const progress = {
    type: 'phase',
    description: 'http-shared-interruption',
  };
  test.info().annotations.push(progress);
  await page.goto(base + '/login');
  await login(page);
  await openAccount(page);
  let consumed = false;
  await page.route('**/api/v1/auth/refresh', async (route) => {
    const response = await route.fetch();
    expect(response.status()).toBe(200);
    consumed = true;
    await route.abort('failed');
  });
  await page.reload();
  await expect.poll(() => consumed).toBe(true);
  progress.description = 'http-shared-consumed';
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
  progress.description = 'http-shared-recovery-login';
  await login(fresh, true);
  progress.description = 'http-shared-recovery-logout';
  await fresh.getByRole('button', { name: '退出登录', exact: true }).click();
  await fresh.close();
});
