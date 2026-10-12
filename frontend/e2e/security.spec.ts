import { readFileSync } from 'node:fs';
import { test, expect, request } from '@playwright/test';

test('B05-HEADERS HTTPS cookies no-store and denied CSRF persistence', async ({
  page,
  context,
}) => {
  const phase = (value: string) => {
    test.info().annotations.length = 0;
    test.info().annotations.push({ type: 'phase', description: value });
  };
  const admin: { username: string; password: string } = JSON.parse(
    readFileSync('/credentials/admin.json', 'utf8'),
  );
  phase('prelogin-cookie');
  const bootstrap = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/auth/context') &&
      response.status() === 200,
  );
  await page.goto('/login');
  const initialized = await bootstrap;
  const initializedHeaders = await initialized.allHeaders();
  expect(initialized.headers()['cache-control']).toBe('no-store');
  const preloginCsrf: string = (await initialized.json()).data.csrf_token;
  const before = (await context.cookies()).find((cookie) =>
    cookie.name.includes('prelogin'),
  );
  const safeCookie = (cookie: typeof before) =>
    Boolean(
      cookie &&
      cookie.name.startsWith('__Host-') &&
      cookie.secure &&
      cookie.httpOnly &&
      cookie.sameSite === 'Strict' &&
      cookie.path === '/' &&
      cookie.domain === 'api.test' &&
      cookie.expires > Date.now() / 1000,
    );
  expect(safeCookie(before)).toBe(true);
  expect(
    Boolean(initializedHeaders['set-cookie']) &&
      !initializedHeaders['set-cookie']?.toLowerCase().includes('domain='),
  ).toBe(true);
  expect(await page.evaluate(() => document.cookie.includes('prelogin'))).toBe(
    false,
  );
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  await page.getByLabel('账号', { exact: true }).fill(admin.username);
  await page.getByLabel('密码', { exact: true }).fill(admin.password);
  const login = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/auth/login') &&
      response.status() === 200,
  );
  const profile = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/me') && response.status() === 200,
  );
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const loggedIn = await login;
  const loginHeaders = await loggedIn.allHeaders();
  const me = await profile;
  const csrf: string = (await loggedIn.json()).data.csrf_token;
  const authorization = me.request().headers().authorization ?? '';
  expect(authorization.startsWith('Bearer ')).toBe(true);
  expect(loggedIn.headers()['cache-control']).toBe('no-store');
  expect(me.headers()['cache-control']).toBe('no-store');
  expect(
    Boolean(loginHeaders['set-cookie']) &&
      !loginHeaders['set-cookie']?.toLowerCase().includes('domain='),
  ).toBe(true);
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  phase('refresh-cookie');
  const refresh = (await context.cookies()).find((cookie) =>
    cookie.name.includes('refresh'),
  );
  expect(safeCookie(refresh)).toBe(true);
  expect(
    (await context.cookies()).some((cookie) =>
      cookie.name.includes('prelogin'),
    ),
  ).toBe(false);
  expect(await page.evaluate(() => document.cookie.includes('refresh'))).toBe(
    false,
  );
  // API clients can control Origin; browser fetch retains its genuine same-origin header.
  const client = await request.newContext({
    baseURL: 'https://api.test:8443',
    ignoreHTTPSErrors: false,
  });
  try {
    for (const origin of ['missing', 'wrong'] as const) {
      phase(`origin-${origin}`);
      const headers: Record<string, string> = {
        'X-CSRF-Token': csrf,
        Cookie: `${refresh!.name}=${refresh!.value}`,
      };
      if (origin === 'wrong') headers.Origin = 'https://untrusted.invalid';
      const response = await client.post('/api/v1/auth/refresh', {
        headers,
        data: {},
        maxRedirects: 0,
        maxRetries: 0,
      });
      const body = await response.json();
      expect({
        status: response.status(),
        code: body.code,
        error: body.data.error_code,
        cache: response.headers()['cache-control'],
        cors: 'access-control-allow-origin' in response.headers(),
      }).toEqual({
        status: 403,
        code: 403,
        error: 'AUTH_CSRF_INVALID',
        cache: 'no-store',
        cors: false,
      });
    }
  } finally {
    await client.dispose();
  }
  const rejected = async (supplied?: string) =>
    page.evaluate(async (secret) => {
      const headers: Record<string, string> = {
        'Content-Type': 'application/json',
      };
      if (secret !== undefined) headers['X-CSRF-Token'] = secret;
      const response = await fetch('/api/v1/auth/refresh', {
        method: 'POST',
        headers,
        body: '{}',
      });
      const body = await response.json();
      return {
        status: response.status,
        code: body.code,
        error: body.data.error_code,
        cache: response.headers.get('cache-control'),
        cors: response.headers.has('access-control-allow-origin'),
      };
    }, supplied);
  phase('cross-site');
  const foreign = await context.newPage();
  const network = await context.newCDPSession(foreign);
  await network.send('Network.enable');
  type Evidence = {
    target?: boolean;
    method?: string;
    origin?: string;
    cookie?: boolean;
    status?: number;
    cors?: boolean;
  };
  const records = new Map<string, Evidence>();
  const record = (id: string) => {
    let value = records.get(id);
    if (!value) {
      value = {};
      records.set(id, value);
    }
    return value;
  };
  network.on('Network.requestWillBeSent', (event) => {
    if (event.request.url === 'https://api.test:8443/api/v1/auth/refresh') {
      Object.assign(record(event.requestId), {
        target: true,
        method: event.request.method,
      });
    }
  });
  network.on('Network.requestWillBeSentExtraInfo', (event) => {
    // Keep only non-secret evidence; never retain or emit raw headers.
    const headers = event.headers;
    Object.assign(record(event.requestId), {
      cookie: Object.keys(headers).some(
        (key) => key.toLowerCase() === 'cookie',
      ),
      origin: Object.entries(headers).find(
        ([key]) => key.toLowerCase() === 'origin',
      )?.[1],
    });
  });
  network.on('Network.responseReceivedExtraInfo', (event) => {
    Object.assign(record(event.requestId), {
      status: event.statusCode,
      cors: Object.keys(event.headers).some(
        (key) => key.toLowerCase() === 'access-control-allow-origin',
      ),
    });
  });
  try {
    await foreign.goto('https://other.test:8443/');
    const blocked = await foreign.evaluate(async () => {
      try {
        await fetch('https://api.test:8443/api/v1/auth/refresh', {
          method: 'POST',
          credentials: 'include',
          headers: { 'Content-Type': 'text/plain' },
          body: '{}',
        });
        return false;
      } catch {
        return true;
      }
    });
    expect(blocked).toBe(true);
    await expect
      .poll(() =>
        [...records.values()].some(
          (item) =>
            item.target && item.method === 'POST' && item.status === 403,
        ),
      )
      .toBe(true);
    const sent = [...records.values()].find(
      (item) => item.target && item.method === 'POST' && item.status === 403,
    );
    expect(sent?.origin).toBe('https://other.test:8443');
    expect(sent?.cookie).toBe(false);
    expect(sent?.cors).toBe(false);
    phase('cross-preflight');
    const preflightBlocked = await foreign.evaluate(async (secret) => {
      try {
        await fetch('https://api.test:8443/api/v1/auth/refresh', {
          method: 'POST',
          credentials: 'include',
          headers: {
            'Content-Type': 'application/json',
            'X-CSRF-Token': secret,
          },
          body: '{}',
        });
        return false;
      } catch {
        return true;
      }
    }, csrf);
    expect(preflightBlocked).toBe(true);
    await expect
      .poll(() =>
        [...records.values()].some(
          (item) =>
            item.target && item.method === 'OPTIONS' && item.status === 405,
        ),
      )
      .toBe(true);
    const preflight = [...records.values()].find(
      (item) => item.target && item.method === 'OPTIONS' && item.status === 405,
    );
    expect(preflight?.origin).toBe('https://other.test:8443');
    expect(preflight?.cookie).toBe(false);
    expect(preflight?.cors).toBe(false);
    expect(
      [...records.values()].filter(
        (item) =>
          item.target && item.method === 'POST' && item.status !== undefined,
      ).length,
    ).toBe(1);
  } finally {
    await network.detach();
    await foreign.close();
  }
  phase('csrf-denial');
  for (const secret of [undefined, 'invalid-csrf', preloginCsrf])
    expect(await rejected(secret)).toEqual({
      status: 403,
      code: 403,
      error: 'AUTH_CSRF_INVALID',
      cache: 'no-store',
      cors: false,
    });
  const reauth = await page.evaluate(
    async ({ authorization, password }) => {
      const response = await fetch('/api/v1/auth/reauthenticate', {
        method: 'POST',
        headers: {
          Authorization: authorization,
          'Content-Type': 'application/json',
          'X-CSRF-Token': 'invalid-csrf',
        },
        body: JSON.stringify({ password }),
      });
      const body = await response.json();
      return {
        status: response.status,
        error: body.data.error_code,
        cache: response.headers.get('cache-control'),
      };
    },
    { authorization, password: admin.password },
  );
  expect(reauth).toEqual({
    status: 403,
    error: 'AUTH_CSRF_INVALID',
    cache: 'no-store',
  });
  phase('cookie-only-denial');
  const cookieOnly = await page.evaluate(async () => {
    const response = await fetch('/api/v1/users', { credentials: 'include' });
    const body = await response.json();
    return {
      status: response.status,
      error: body.data.error_code,
      cache: response.headers.get('cache-control'),
    };
  });
  expect(cookieOnly).toEqual({
    status: 401,
    error: 'AUTH_INVALID',
    cache: 'no-store',
  });
  const sessions = await page.evaluate(async (bearer) => {
    type Row = { id: string; is_current: boolean };
    const items: Row[] = [];
    let total = 0;
    // Bound traversal to the fixture's expected capacity; never assume that
    // the newest/current session is on the default first page.
    for (let number = 1; number <= 5; number += 1) {
      const path =
        number === 1
          ? '/api/v1/me/sessions'
          : `/api/v1/me/sessions?page=${number}&page_size=20`;
      const response = await fetch(path, {
        headers: { Authorization: bearer },
      });
      const body = await response.json();
      const data = body.data;
      if (
        response.status !== 200 ||
        data.page !== number ||
        data.page_size !== 20 ||
        data.total > 100
      )
        throw new Error('Session pagination contract failed');
      if (number === 1) total = data.total;
      if (
        data.total !== total ||
        data.items.length !== Math.min(20, total - items.length)
      )
        throw new Error('Session pagination count failed');
      items.push(...data.items);
      if (items.length === total) break;
    }
    if (
      items.length !== total ||
      new Set(items.map((item) => item.id)).size !== total
    )
      throw new Error('Session collection incomplete');
    return items.filter((item) => item.is_current).map((item) => item.id);
  }, authorization);
  expect(sessions.length).toBe(1);
  phase('current-session-denial');
  const deniedRevoke = await page.evaluate(
    async ({ bearer, id }) => {
      const response = await fetch(`/api/v1/me/sessions/${id}`, {
        method: 'DELETE',
        headers: { Authorization: bearer, 'X-CSRF-Token': 'invalid-csrf' },
      });
      const body = await response.json();
      return {
        status: response.status,
        error: body.data.error_code,
        cache: response.headers.get('cache-control'),
      };
    },
    { bearer: authorization, id: sessions[0] },
  );
  expect(deniedRevoke).toEqual({
    status: 403,
    error: 'AUTH_CSRF_INVALID',
    cache: 'no-store',
  });
  const after = (await context.cookies()).find((cookie) =>
    cookie.name.includes('refresh'),
  );
  expect(Boolean(after && refresh && after.value === refresh.value)).toBe(true);
  expect(
    await page.evaluate(
      async (bearer) =>
        (await fetch('/api/v1/me', { headers: { Authorization: bearer } }))
          .status,
      authorization,
    ),
  ).toBe(200);
  phase('security-logout');
  const logout = page.waitForResponse(
    (response) =>
      response.url().endsWith('/api/v1/auth/logout') &&
      response.status() === 200,
  );
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  expect((await logout).headers()['cache-control']).toBe('no-store');
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeEnabled();
  expect(
    (await context.cookies()).some((cookie) => cookie.name.includes('refresh')),
  ).toBe(false);
  expect(
    await page.evaluate(() => localStorage.length + sessionStorage.length),
  ).toBe(0);
});
