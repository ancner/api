import { readFileSync } from 'node:fs';
import {
  test,
  expect,
  type Page,
  type Route,
  request as apiRequests,
} from '@playwright/test';

test('B13-TABS sequential rotation same-credential race and explicit recovery', async ({
  page,
  context,
}) => {
  test.setTimeout(120_000);
  const phase = (value: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description: value });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const login = async () => {
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await page.getByLabel('账号', { exact: true }).fill(admin.username);
    await page.getByLabel('密码', { exact: true }).fill(admin.password);
    const profile = page.waitForResponse(
      (response) =>
        response.url().endsWith('/api/v1/me') && response.status() === 200,
    );
    await page.getByRole('button', { name: '登录', exact: true }).click();
    const result = await profile;
    await expect(
      page.getByRole('heading', { name: '个人资料', exact: true }),
    ).toBeVisible();
    return result.request().headers().authorization ?? '';
  };
  const refreshCookie = async () =>
    (await context.cookies()).find((cookie) => cookie.name.includes('refresh'));
  const statuses: number[] = [];
  const watch = (target: Page) =>
    target.on('response', (response) => {
      if (response.url().endsWith('/api/v1/auth/refresh'))
        statuses.push(response.status());
    });
  phase('tabs-login');
  watch(page);
  let logoutRequests = 0;
  page.on('request', (request) => {
    if (request.url().endsWith('/auth/logout')) logoutRequests += 1;
  });
  await page.goto('/login');
  const firstBearer = await login();
  statuses.length = 0;
  const original = await refreshCookie();
  expect(Boolean(original)).toBe(true);
  const second = await context.newPage();
  watch(second);
  try {
    phase('tabs-sequential');
    await second.goto('/account');
    await expect(
      second.getByRole('heading', { name: '个人资料', exact: true }),
    ).toBeVisible();
    const rotated = await refreshCookie();
    expect(
      Boolean(rotated && original && rotated.value !== original.value),
    ).toBe(true);
    await page.reload();
    await expect(
      page.getByRole('heading', { name: '个人资料', exact: true }),
    ).toBeVisible();
    const current = await refreshCookie();
    expect(Boolean(current && rotated && current.value !== rotated.value)).toBe(
      true,
    );
    expect(statuses).toEqual([200, 200]);
    phase('tabs-race');
    const isolated = await Promise.all([
      apiRequests.newContext({ ignoreHTTPSErrors: false }),
      apiRequests.newContext({ ignoreHTTPSErrors: false }),
    ]);
    try {
      expect(Boolean(current)).toBe(true);
      const headers = {
        Cookie: `${current!.name}=${current!.value}`,
        Origin: new URL(page.url()).origin,
      };
      const bootstrap = await isolated[0]!.post(
        'https://api.test:8443/api/v1/auth/context',
        {
          headers: { ...headers, 'X-CSRF-Bootstrap': '1' },
          data: {},
          maxRetries: 0,
          maxRedirects: 0,
        },
      );
      expect(bootstrap.status()).toBe(200);
      const csrf: string = (await bootstrap.json()).data.csrf_token;
      await bootstrap.dispose();
      const responses = await Promise.all(
        isolated.map((client) =>
          client.post('https://api.test:8443/api/v1/auth/refresh', {
            headers: { ...headers, 'X-CSRF-Token': csrf },
            data: {},
            maxRetries: 0,
            maxRedirects: 0,
          }),
        ),
      );
      expect(responses.map((response) => response.status()).sort()).toEqual([
        200, 401,
      ]);
      await Promise.all(responses.map((response) => response.dispose()));
    } finally {
      await Promise.all(isolated.map((client) => client.dispose()));
    }
    // Independent clients still test strict replay; app Cookie actions now cooperate.
    statuses.length = 0;
    phase('tabs-invalidated');
    expect(
      await page.evaluate(
        async (bearer) =>
          (await fetch('/api/v1/me', { headers: { Authorization: bearer } }))
            .status,
        firstBearer,
      ),
    ).toBe(401);
    // The winning response may arrive after the rejection's Cookie deletion.
    // A fresh bootstrap must reject any remaining rotated Cookie, never resurrect the session.
    await page.goto('/account');
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await second.goto('/account');
    await expect(
      second.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(statuses.filter((value) => value === 200).length).toBe(0);
    expect(statuses.filter((value) => value === 401).length).toBe(2);
    expect(Boolean(await refreshCookie())).toBe(false);
    for (const target of [page, second]) {
      await expect(
        target.getByRole('link', { name: '用户管理', exact: true }),
      ).toHaveCount(0);
      expect(
        await target.evaluate(
          () => localStorage.length + sessionStorage.length,
        ),
      ).toBe(0);
    }
    phase('tabs-recovery');
    const recovered = await login();
    expect(Boolean(recovered && recovered !== firstBearer)).toBe(true);
    expect(
      await page.evaluate(
        async (bearer) =>
          (await fetch('/api/v1/me', { headers: { Authorization: bearer } }))
            .status,
        recovered,
      ),
    ).toBe(200);
    // Explicit recovery must not cause a silent refresh retry in the other label.
    await expect(
      second.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(statuses.filter((value) => value === 200).length).toBe(0);
    phase('tabs-logout-refresh-race');
    let captured!: () => void;
    let proceed!: () => void;
    const capturedRequest = new Promise<void>((resolve) => {
      captured = resolve;
    });
    const permissionToProceed = new Promise<void>((resolve) => {
      proceed = resolve;
    });
    const recoveringCookie = await refreshCookie();
    let sameCookie = false;
    const holdRecovery = async (route: Route) => {
      const headers = await route.request().allHeaders();
      sameCookie = Boolean(
        recoveringCookie &&
        headers.cookie
          ?.split(';')
          .some(
            (item) =>
              item.trim() ===
              `${recoveringCookie.name}=${recoveringCookie.value}`,
          ),
      );
      captured();
      await permissionToProceed;
      await route.continue();
    };
    await second.route('**/api/v1/auth/refresh', holdRecovery);
    const recoveringNavigation = second.goto('/account');
    try {
      await capturedRequest;
      expect(sameCookie).toBe(true);
      const previous = logoutRequests;
      await page.getByRole('button', { name: '退出登录', exact: true }).click();
      await expect(
        page.getByRole('button', { name: '正在结束上次登录…', exact: true }),
      ).toBeDisabled();
      expect(logoutRequests).toBe(previous);
    } finally {
      proceed();
    }
    await recoveringNavigation;
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await second.unroute('**/api/v1/auth/refresh', holdRecovery);
    await second.goto('/account');
    await expect(
      second.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(statuses.filter((value) => value === 200).length).toBe(1);
    expect(statuses.filter((value) => value === 401).length).toBe(3);
    expect(Boolean(await refreshCookie())).toBe(false);
    phase('tabs-new-login-after-race');
    const nextBearer = await login();
    expect(
      await page.evaluate(
        async ({ old, current }) => {
          const check = async (bearer: string) =>
            (
              await fetch('/api/v1/me', {
                headers: { Authorization: bearer },
              })
            ).status;
          return [await check(old), await check(current)];
        },
        { old: recovered, current: nextBearer },
      ),
    ).toEqual([401, 200]);
    await expect(
      second.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(Boolean(await refreshCookie())).toBe(false);
  } finally {
    await second.close();
  }
});
