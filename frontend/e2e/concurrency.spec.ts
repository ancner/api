import { readFileSync } from 'node:fs';
import { test, expect, type Page, type Route } from '@playwright/test';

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
    const queued: Route[] = [];
    let ready!: () => void;
    let release!: () => void;
    const arrived = new Promise<void>((resolve) => {
      ready = resolve;
    });
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    let identical = true;
    const hold = async (route: Route) => {
      const headers = await route.request().allHeaders();
      identical &&= Boolean(
        current &&
        headers.cookie
          ?.split(';')
          .some((item) => item.trim() === `${current.name}=${current.value}`),
      );
      queued.push(route);
      if (queued.length === 2) ready();
      await gate;
      await route.continue();
    };
    phase('tabs-race');
    const path = '**/api/v1/auth/refresh';
    await page.route(path, hold);
    await second.route(path, hold);
    statuses.length = 0;
    const navigations = Promise.all([page.reload(), second.reload()]);
    try {
      await arrived;
      expect(queued.length).toBe(2);
      expect(identical).toBe(true);
    } finally {
      release();
    }
    await navigations;
    await expect.poll(() => statuses.length).toBe(2);
    expect([...statuses].sort()).toEqual([200, 401]);
    await page.unroute(path, hold);
    await second.unroute(path, hold);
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
    expect(statuses.filter((value) => value === 200).length).toBe(1);
    expect(statuses.filter((value) => value === 401).length).toBe(3);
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
    expect(statuses.filter((value) => value === 200).length).toBe(1);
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
      await page.getByRole('button', { name: '退出登录', exact: true }).click();
      await expect(
        page.getByRole('button', { name: '登录', exact: true }),
      ).toBeEnabled();
    } finally {
      proceed();
    }
    await recoveringNavigation;
    await expect(
      second.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await second.unroute('**/api/v1/auth/refresh', holdRecovery);
    expect(statuses.filter((value) => value === 200).length).toBe(1);
    expect(statuses.filter((value) => value === 401).length).toBe(4);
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
