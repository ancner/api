import { readFileSync } from 'node:fs';
import { test, expect, request as apiRequests } from '@playwright/test';

test('B13-COOKIE diagnose late rejected refresh cookie deletion and explicit recovery', async ({
  page,
  context,
}) => {
  test.setTimeout(150_000);
  const phase = (description: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  const barrier = () => {
    let release = () => {};
    const promise = new Promise<void>((resolve) => {
      release = resolve;
    });
    return { promise, release };
  };
  const login = async () => {
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    await page.getByLabel('账号', { exact: true }).fill(admin.username);
    await page.getByLabel('密码', { exact: true }).fill(admin.password);
    const profile = page.waitForResponse(
      (r) => r.url().endsWith('/api/v1/me') && r.status() === 200,
    );
    await page.getByRole('button', { name: '登录', exact: true }).click();
    const bearer = (await profile).request().headers().authorization ?? '';
    await expect(
      page.getByRole('heading', { name: '个人资料', exact: true }),
    ).toBeVisible();
    return bearer;
  };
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
  const old = await login();
  const oldCookie = await cookie();
  expect(Boolean(oldCookie)).toBe(true);
  const second = await context.newPage();
  const isolated = await apiRequests.newContext({ ignoreHTTPSErrors: false });
  const captured = barrier();
  const fetchResponse = barrier();
  const fetched = barrier();
  const deliver = barrier();
  let attempts = 0;
  let sameCookie = false;
  let status = 0;
  try {
    await second.route(
      '**/api/v1/auth/refresh',
      async (route) => {
        attempts += 1;
        const original = route.request();
        const headers = await original.allHeaders();
        sameCookie = Boolean(
          oldCookie &&
          headers.cookie
            ?.split(';')
            .some(
              (item) => item.trim() === `${oldCookie.name}=${oldCookie.value}`,
            ),
        );
        captured.release();
        await fetchResponse.promise;
        // A separate jar keeps the real Set-Cookie headers out of the browser until delivery.
        const response = await isolated.post(original.url(), {
          headers,
          data: original.postData() ?? undefined,
          maxRetries: 0,
          maxRedirects: 0,
        });
        status = response.status();
        fetched.release();
        await deliver.promise;
        await route.fulfill({ response });
        await response.dispose();
      },
      { times: 1 },
    );
    phase('cookie-old-request');
    await second.goto('/account');
    await captured.promise;
    expect(sameCookie).toBe(true);
    await page.getByRole('button', { name: '退出登录', exact: true }).click();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(await access(old)).toBe(401);
    fetchResponse.release();
    await fetched.promise;
    expect(status).toBe(401);
    phase('cookie-new-login');
    const fresh = await login();
    const freshCookie = await cookie();
    expect(Boolean(freshCookie)).toBe(true);
    const orphan = await page.evaluate(async (authorization) => {
      for (let number = 1; number <= 5; number += 1) {
        const response = await fetch(
          `/api/v1/me/sessions?page=${number}&page_size=20`,
          { headers: { Authorization: authorization } },
        );
        if (response.status !== 200) return '';
        const data = (await response.json()).data;
        const current = data.items.find(
          (item: { is_current: boolean }) => item.is_current,
        );
        if (current) return current.id as string;
        if (number * 20 >= data.total) break;
      }
      return '';
    }, fresh);
    expect(Boolean(orphan)).toBe(true);
    expect(await access(fresh)).toBe(200);
    phase('cookie-late-delivery');
    const rejected = second.waitForResponse(
      (r) => r.url().endsWith('/auth/refresh') && r.status() === 401,
    );
    deliver.release();
    await rejected;
    await expect(
      second.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(attempts).toBe(1);
    // Diagnostic assertion: this is a reproduced defect, not acceptance of the behavior.
    expect(Boolean(await cookie())).toBe(false);
    await expect(
      page.getByRole('heading', { name: '个人资料', exact: true }),
    ).toBeVisible();
    expect(await access(fresh)).toBe(200);
    expect(await access(old)).toBe(401);
    phase('cookie-lost-resume');
    await page.reload();
    await expect(
      page.getByRole('button', { name: '登录', exact: true }),
    ).toBeEnabled();
    expect(await access(fresh)).toBe(200);
    phase('cookie-explicit-recovery');
    const recovered = await login();
    await page.getByRole('link', { name: '登录会话', exact: true }).click();
    const row = page.getByRole('listitem').filter({ hasText: orphan });
    const pager = page.getByRole('navigation', {
      name: '会话分页',
      exact: true,
    });
    await expect(pager).toBeVisible();
    for (
      let number = 2;
      number <= 5 && (await row.count()) === 0;
      number += 1
    ) {
      const next = pager.getByRole('button', { name: '下一页', exact: true });
      if (await next.isDisabled()) break;
      await next.click();
      await expect(pager.getByText(new RegExp(`^第${number}页`))).toBeVisible();
    }
    await expect(row).toHaveCount(1);
    await row.getByRole('button', { name: '撤销此登录', exact: true }).click();
    await page.getByRole('button', { name: '确认撤销', exact: true }).click();
    await expect(
      row.getByRole('button', { name: '撤销此登录', exact: true }),
    ).toHaveCount(0);
    expect(await access(fresh)).toBe(401);
    expect(await access(recovered)).toBe(200);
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
    expect(await access(recovered)).toBe(401);
    expect(Boolean(await cookie())).toBe(false);
  } finally {
    fetchResponse.release();
    deliver.release();
    await second.close();
    await isolated.dispose();
  }
});
