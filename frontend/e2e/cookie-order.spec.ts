import { readFileSync } from 'node:fs';
import {
  test,
  expect,
  request as apiRequests,
  type Page,
} from '@playwright/test';
const barrier = () => {
  let release = () => {};
  const promise = new Promise<void>((resolve) => {
    release = resolve;
  });
  return { promise, release };
};
const login = async (page: Page, username: string, password: string) => {
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await page.getByLabel('账号', { exact: true }).fill(username);
  await page.getByLabel('密码', { exact: true }).fill(password);
  await page.getByRole('button', { name: '登录', exact: true }).click();
};
test('B13-COOKIE late real rejection settles before cross-account login and reload', async ({
  page,
  context,
  browser,
}) => {
  test.setTimeout(150_000);
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const username = 'browser_cookie_switch';
  const password = 'Q7!xM2#vR9@pL4$nS8';
  const access = (bearer: string) =>
    page.evaluate(
      async (authorization) =>
        (
          await fetch('/api/v1/me', {
            headers: { Authorization: authorization },
          })
        ).status,
      bearer,
    );
  const cookie = async () =>
    (await context.cookies()).find((value) => value.name.includes('refresh'));
  phase('cookie-window');
  await page.waitForTimeout(61_000);
  phase('cookie-login');
  await page.goto('/login');
  const oldProfile = page.waitForResponse(
    (r) => r.url().endsWith('/api/v1/me') && r.status() === 200,
  );
  await login(page, admin.username, admin.password);
  const old = (await oldProfile).request().headers().authorization ?? '';
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  phase('cookie-create');
  await page.getByRole('link', { name: '用户管理', exact: true }).click();
  await page.getByRole('button', { name: '创建用户', exact: true }).click();
  await page.getByLabel('新账号', { exact: true }).fill(username);
  await page
    .getByLabel('显示名称', { exact: true })
    .fill('Browser cookie switch');
  await page.getByLabel('角色', { exact: true }).selectOption('user');
  const created = page.waitForResponse(
    (r) => r.url().endsWith('/api/v1/users') && r.request().method() === 'POST',
  );
  await page.getByRole('button', { name: '确认创建', exact: true }).click();
  const response = await created;
  expect(response.status()).toBe(201);
  const userId: string = (await response.json()).data.id;
  const field = page.getByLabel('临时密码', { exact: true });
  await expect(field).toHaveAttribute('type', 'password');
  const temporary = await field.inputValue();
  await page
    .getByRole('button', { name: '完成并清除交付信息', exact: true })
    .click();
  await expect(field).toHaveCount(0);
  const preparation = await browser.newContext({
    baseURL: 'https://api.test:8443',
    ignoreHTTPSErrors: false,
  });
  try {
    phase('cookie-prepare');
    const setup = await preparation.newPage();
    await setup.goto('/login');
    await login(setup, username, temporary);
    await expect(
      setup.getByRole('heading', { name: '设置你的新密码', exact: true }),
    ).toBeVisible();
    await setup.getByLabel('临时密码', { exact: true }).fill(temporary);
    await setup.getByLabel('新密码', { exact: true }).fill(password);
    await setup.getByLabel('确认新密码', { exact: true }).fill(password);
    const changed = setup.waitForResponse(
      (r) =>
        r.url().endsWith('/api/v1/me/password') &&
        r.request().method() === 'PUT',
    );
    await setup
      .getByRole('button', { name: '保存新密码', exact: true })
      .click();
    expect((await changed).status()).toBe(200);
    await expect(
      setup.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
  } finally {
    await preparation.close();
  }
  const oldCookie = await cookie();
  expect(Boolean(oldCookie)).toBe(true);
  const second = await context.newPage();
  const isolated = await apiRequests.newContext({ ignoreHTTPSErrors: false });
  const captured = barrier(),
    fetchResponse = barrier(),
    fetched = barrier(),
    deliver = barrier();
  let headers: Record<string, string> = {},
    attempts = 0,
    status = 0,
    authRequests = 0;
  page.on('request', (r) => {
    if (r.url().includes('/api/v1/auth/')) authRequests += 1;
  });
  try {
    await second.route(
      '**/api/v1/auth/refresh',
      async (route) => {
        attempts += 1;
        const original = route.request();
        headers = await original.allHeaders();
        captured.release();
        await fetchResponse.promise;
        // Separate jar preserves real Set-Cookie headers until the browser receives the response.
        const result = await isolated.post(original.url(), {
          headers,
          data: original.postData() ?? undefined,
          maxRetries: 0,
          maxRedirects: 0,
        });
        status = result.status();
        fetched.release();
        await deliver.promise;
        await route.fulfill({ response: result });
        await result.dispose();
      },
      { times: 1 },
    );
    phase('cookie-old-request');
    await second.goto('/account');
    await captured.promise;
    expect(
      Boolean(
        oldCookie &&
        headers.cookie
          ?.split(';')
          .some(
            (item) => item.trim() === `${oldCookie.name}=${oldCookie.value}`,
          ),
      ),
    ).toBe(true);
    // External client revokes the old session without applying its Cookie deletion to this browser.
    const revoked = await isolated.post(
      'https://api.test:8443/api/v1/auth/logout',
      { headers, data: {}, maxRetries: 0, maxRedirects: 0 },
    );
    expect(revoked.status()).toBe(200);
    await revoked.dispose();
    expect(await access(old)).toBe(401);
    fetchResponse.release();
    await fetched.promise;
    expect(status).toBe(401);
    await page.getByRole('button', { name: '更新权限', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    phase('cookie-new-login');
    const before = authRequests;
    const freshProfile = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/me') && r.status() === 200,
    );
    await login(page, username, password);
    await expect(
      page.getByRole('button', { name: '正在登录…', exact: true }),
    ).toBeDisabled();
    expect(authRequests).toBe(before);
    phase('cookie-late-delivery');
    deliver.release();
    await expect(
      second.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    const freshResponse = await freshProfile;
    expect((await freshResponse.json()).data.id).toBe(userId);
    const fresh = freshResponse.request().headers().authorization ?? '';
    await expect(page.getByText('普通用户', { exact: true })).toBeVisible();
    await expect(
      page.getByRole('link', { name: '安全审计', exact: true }),
    ).toHaveCount(0);
    expect(await access(fresh)).toBe(200);
    expect(await access(old)).toBe(401);
    expect(attempts).toBe(1);
    const freshCookie = await cookie();
    expect(
      Boolean(
        freshCookie && oldCookie && freshCookie.value !== oldCookie.value,
      ),
    ).toBe(true);
    phase('cookie-lost-resume');
    const resumedProfile = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/me') && r.status() === 200,
    );
    await page.reload();
    const resumedResponse = await resumedProfile;
    expect((await resumedResponse.json()).data.id).toBe(userId);
    const resumed = resumedResponse.request().headers().authorization ?? '';
    await expect(page.getByText('普通用户', { exact: true })).toBeVisible();
    expect(await access(resumed)).toBe(200);
    expect(Boolean(await cookie())).toBe(true);
    for (const target of [page, second])
      expect(
        await target.evaluate(
          () => localStorage.length + sessionStorage.length,
        ),
      ).toBe(0);
    phase('cookie-cleanup');
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(await access(fresh)).toBe(401);
    expect(await access(resumed)).toBe(401);
    expect(Boolean(await cookie())).toBe(false);
  } finally {
    fetchResponse.release();
    deliver.release();
    await second.close();
    await isolated.dispose();
  }
});
test('B13-CAPABILITY unavailable coordination refuses authentication without HTTP', async ({
  page,
  context,
}) => {
  await context.addInitScript(() =>
    Object.defineProperty(navigator, 'locks', { value: undefined }),
  );
  let requests = 0;
  page.on('request', (r) => {
    if (r.url().includes('/api/v1/auth/')) requests += 1;
  });
  await page.goto('/login');
  await expect(page.getByRole('alert')).toHaveText(
    '当前浏览器无法安全完成登录，请使用受支持的浏览器。',
  );
  await login(page, 'unavailable.fixture', 'unavailable-password-fixture');
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(await page.getByLabel('密码', { exact: true }).inputValue()).toBe('');
  expect(requests).toBe(0);
});
test('B13-WAIT native lock wait expires without authentication or stealing', async ({
  page,
  context,
}) => {
  const holder = await context.newPage();
  await holder.goto('/login');
  await expect(
    holder.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await holder.evaluate(() => {
    const state = window as unknown as { release: () => void; held: boolean };
    state.held = false;
    void navigator.locks.request(
      'api.auth.cookie.v1',
      () =>
        new Promise<void>((resolve) => {
          state.release = resolve;
          state.held = true;
        }),
    );
  });
  await expect
    .poll(() =>
      holder.evaluate(() => (window as unknown as { held: boolean }).held),
    )
    .toBe(true);
  let requests = 0;
  page.on('request', (r) => {
    if (r.url().includes('/api/v1/auth/')) requests += 1;
  });
  try {
    await page.goto('/login');
    await expect(page.getByRole('alert')).toHaveText(
      '其他页面的登录操作尚未结束，请稍后再试。',
      { timeout: 15_000 },
    );
    await login(page, 'waiting.fixture', 'waiting-password-fixture');
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled({ timeout: 15_000 });
    await expect(page.getByRole('alert')).toHaveText(
      '其他页面的登录操作尚未结束，请稍后再试。',
    );
    expect(await page.getByLabel('密码', { exact: true }).inputValue()).toBe(
      '',
    );
    expect(requests).toBe(0);
    expect(
      await holder.evaluate(
        () => (window as unknown as { held: boolean }).held,
      ),
    ).toBe(true);
  } finally {
    await holder.evaluate(() =>
      (window as unknown as { release: () => void }).release(),
    );
    await holder.close();
  }
});
