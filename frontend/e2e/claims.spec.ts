import { readFileSync } from 'node:fs';
import { randomUUID } from 'node:crypto';
import { test, expect, type Page } from '@playwright/test';
import { claimMetrics } from './claim-metrics';
import { verifyListFilters, verifyStatisticOverview } from './list-query';
import { verifyTypeSelection } from './type-selection';

type Member = { id: string; username: string; password: string };
const credentials = () => ({
  root: JSON.parse(readFileSync('/credentials/admin.json', 'utf8')) as Member,
  members: JSON.parse(
    readFileSync('/credentials/claims-members.json', 'utf8'),
  ) as Record<'user' | 'api_user', Member>,
  secret: (
    JSON.parse(readFileSync('/credentials/data.json', 'utf8')) as {
      secret: string;
    }
  ).secret,
});
function phase(description: string) {
  test.info().annotations.splice(0);
  test.info().annotations.push({ type: 'phase', description });
}
function response(page: Page, path: string, method: string) {
  return page.waitForResponse(
    (item) =>
      new URL(item.url()).pathname === `/api/v1${path}` &&
      item.request().method() === method,
  );
}
async function login(page: Page, member: Member) {
  await page.goto('/login');
  await page.getByLabel('账号', { exact: true }).fill(member.username);
  await page.getByLabel('密码', { exact: true }).fill(member.password);
  const received = response(page, '/auth/login', 'POST');
  await page.getByRole('button', { name: '登录', exact: true }).click();
  const result = await received;
  expect(result.status()).toBe(200);
  const token: string = (await result.json()).data.access_token;
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
  return token;
}
async function reauth(page: Page, member: Member) {
  await page.goto('/account');
  await page.getByLabel('当前密码', { exact: true }).fill(member.password);
  await page.getByRole('button', { name: '验证密码', exact: true }).click();
  await expect(
    page.getByText('密码验证完成，可以继续操作。', { exact: true }),
  ).toBeVisible();
}
async function http(
  page: Page,
  access: string,
  path: string,
  method = 'GET',
  body?: unknown,
) {
  return page.evaluate(
    async ({ access, path, method, body }) => {
      const start = performance.now();
      const reply = await fetch(`/api/v1${path}`, {
        method,
        signal: AbortSignal.timeout(15_000),
        headers: {
          Authorization: `Bearer ${access}`,
          ...(body === undefined ? {} : { 'Content-Type': 'application/json' }),
        },
        ...(body === undefined ? {} : { body: JSON.stringify(body) }),
      });
      return {
        status: reply.status,
        body: await reply.json(),
        ms: performance.now() - start,
      };
    },
    { access, path, method, body },
  );
}
async function logout(page: Page) {
  const received = response(page, '/auth/logout', 'POST');
  await page.getByRole('button', { name: '退出登录', exact: true }).click();
  const result = await received;
  expect(result.status()).toBe(200);
  await result.finished();
  await expect(
    page.getByRole('button', { name: '登录', exact: true }),
  ).toBeVisible();
}
async function clearSecrets(page: Page, secrets: string[]) {
  expect(
    await page.evaluate((values) => {
      const fields = Array.from(
        document.querySelectorAll<HTMLInputElement | HTMLTextAreaElement>(
          'input,textarea',
        ),
      );
      return (
        localStorage.length + sessionStorage.length === 0 &&
        values.every(
          (value) =>
            !document.body.textContent?.includes(value) &&
            fields.every((field) => !field.value.includes(value)),
        )
      );
    }, secrets),
  ).toBe(true);
}
async function createType(page: Page, access: string, code: string) {
  const created = await http(page, access, '/data-types', 'POST', {
    code,
    name: code,
    definition: {
      mode: 'fields',
      scope: 'owner',
      pointers: ['/account'],
      projections: [],
    },
  });
  expect(created.status).toBe(201);
  const id: string = created.body.data.id;
  expect(
    (
      await http(page, access, `/data-types/${id}/status`, 'PUT', {
        expected_revision: 1,
        status: 'active',
      })
    ).status,
  ).toBe(200);
  return id;
}
async function submit(
  page: Page,
  access: string,
  typeId: string,
  account: string,
  secret: string,
) {
  const result = await http(page, access, '/data-records', 'POST', {
    type_id: typeId,
    submission_id: randomUUID(),
    payload: { account, secret },
  });
  expect(result.status).toBe(201);
  return result.body.data.id as string;
}

test('B19-CLAIMS explicit publication permanent recovery raw boundaries and exact machine scopes', async ({
  page,
  browser,
}) => {
  test.setTimeout(240_000);
  page.setDefaultTimeout(15_000);
  const { root, members, secret } = credentials();
  const memberContext = await browser.newContext({
    baseURL: 'https://api.test:8443',
    ignoreHTTPSErrors: false,
  });
  const member = await memberContext.newPage();
  member.setDefaultTimeout(15_000);
  try {
    phase('claim-login');
    const access = await login(page, root);
    await reauth(page, root);
    const memberAccess = await login(member, members.user);
    const typeId = await createType(page, access, 'browser_claims');
    const first = await submit(page, access, typeId, 'shared', secret);
    const duplicate = await submit(
      member,
      memberAccess,
      typeId,
      'shared',
      `${secret}-alternate`,
    );
    const second = await submit(page, access, typeId, 'another', secret);
    phase('claim-publication');
    await page.goto(`/publications/${first}`);
    await expect(
      page.getByText('尚无发布记录（首次发布使用版本0）。', { exact: true }),
    ).toBeVisible();
    await expect(
      page.getByRole('button', { name: '确认发布', exact: true }),
    ).toBeDisabled();
    const confirmation = '我已核对当前状态并确认本次发布或撤回的影响';
    async function setStatus(label: string, revision: number) {
      await page.getByLabel(confirmation, { exact: true }).check();
      const received = response(page, `/data-publications/${first}`, 'PUT');
      await page.getByRole('button', { name: label, exact: true }).click();
      const result = await received;
      expect(result.status()).toBe(revision === 1 ? 201 : 200);
      expect((await result.json()).data.revision).toBe(revision);
      await expect(
        page.getByText(
          `${revision === 2 ? '已撤回' : '已发布'} · 版本 ${revision}`,
          { exact: true },
        ),
      ).toBeVisible();
    }
    await setStatus('确认发布', 1);
    expect(
      (
        await http(page, access, `/data-publications/${duplicate}`, 'PUT', {
          expected_revision: 0,
          status: 'published',
        })
      ).status,
    ).toBe(409);
    await setStatus('确认撤回', 2);
    expect(
      (
        await http(page, access, `/data-publications/${duplicate}`, 'PUT', {
          expected_revision: 0,
          status: 'published',
        })
      ).status,
    ).toBe(409);
    await setStatus('确认发布', 3);
    expect(
      (
        await http(page, access, `/data-publications/${first}`, 'PUT', {
          expected_revision: 1,
          status: 'withdrawn',
        })
      ).status,
    ).toBe(409);
    expect(
      (
        await http(page, access, `/data-publications/${second}`, 'PUT', {
          expected_revision: 0,
          status: 'published',
        })
      ).status,
    ).toBe(201);
    phase('publication-list-filters');
    await page.goto('/publications');
    await verifyListFilters(page, {
      path: '/data-publications',
      input: '筛选发布类型编号',
      query: '查询发布记录',
      reset: '重置发布筛选',
      typeId,
      count: 2,
      unit: '发布记录',
    });
    phase('publication-statistics');
    await verifyStatisticOverview(page, 'publications', {
      total: 2,
      published: 2,
      withdrawn: 0,
    });
    await clearSecrets(page, [secret]);

    phase('claim-loss');
    let posted = 0;
    member.on('request', (request) => {
      if (
        new URL(request.url()).pathname === '/api/v1/data-claims' &&
        request.method() === 'POST'
      )
        posted++;
    });
    await member.goto('/claims');
    phase('claim-type-picker');
    await verifyTypeSelection(member, '领取类型编号', typeId);
    expect(posted).toBe(0);
    phase('claim-loss');
    await expect(
      member.getByText('当前条件下没有领取记录。', { exact: true }),
    ).toBeVisible();
    const requestId = await member
      .getByLabel('领取编号（请保留用于核对）', { exact: true })
      .inputValue();
    let allocatedId = '';
    await member.route(
      '**/api/v1/data-claims',
      async (route) => {
        if (route.request().method() !== 'POST') {
          await route.continue();
          return;
        }
        const actual = await route.fetch();
        expect(actual.status()).toBe(201);
        const value = (await actual.json()).data;
        expect(value.outcome).toBe('allocated');
        expect(value.record_id).toBe(first);
        allocatedId = value.id;
        await route.abort('failed');
      },
      { times: 1 },
    );
    // The initial list GET has settled before intercepting the POST.
    await member
      .getByRole('button', { name: '确认领取一条', exact: true })
      .click();
    await expect(
      member.getByRole('button', { name: '核对领取结果', exact: true }),
    ).toBeVisible();
    await expect(
      member.getByLabel('领取类型编号', { exact: true }),
    ).toBeDisabled();
    await member
      .getByRole('button', { name: '核对领取结果', exact: true })
      .click();
    await expect(
      member.getByText('已永久分配一条数据。', { exact: true }),
    ).toBeVisible();
    expect(
      await member
        .getByLabel('领取编号（请保留用于核对）', { exact: true })
        .inputValue(),
    ).toBe(requestId);
    expect(posted).toBe(1);
    expect(
      (
        await http(page, access, `/data-publications/${first}`, 'PUT', {
          expected_revision: 3,
          status: 'withdrawn',
        })
      ).status,
    ).toBe(409);
    expect(
      (await http(page, access, `/data-claims/${allocatedId}`)).status,
    ).toBe(404);
    expect(
      (await http(page, access, `/data-claims/${allocatedId}/payload`)).status,
    ).toBe(404);
    // Existing source owner / super administrator P4 read permission remains intact.
    expect(
      (await http(page, access, `/data-records/${first}/payload`)).status,
    ).toBe(200);

    phase('claim-original');
    await member
      .getByRole('link', { name: '查看本次领取', exact: true })
      .click();
    await member
      .getByRole('button', { name: '查看领取原文', exact: true })
      .click();
    await expect(
      member.getByText('请先验证当前密码，再继续操作。', { exact: true }),
    ).toBeVisible();
    await reauth(member, members.user);
    await member.goto(`/claims/${allocatedId}`);
    await member
      .getByRole('button', { name: '查看领取原文', exact: true })
      .click();
    await expect(member.getByLabel('领取原文', { exact: true })).toBeVisible();
    await member
      .getByRole('button', { name: '隐藏并清除领取原文', exact: true })
      .click();
    await clearSecrets(member, [secret]);
    await member
      .getByRole('button', { name: '查看领取原文', exact: true })
      .click();
    await expect(member.getByLabel('领取原文', { exact: true })).toBeVisible();
    // Actual browser navigation clears displayed plaintext, not just a synthetic DOM event.
    await member.goto('/claims');
    await clearSecrets(member, [secret]);

    phase('claim-list-filters');
    await verifyListFilters(member, {
      path: '/data-claims',
      input: '筛选领取类型编号',
      query: '查询自身领取记录',
      reset: '重置领取筛选',
      typeId,
      count: 1,
      unit: '领取请求',
    });
    phase('claim-statistics');
    await verifyStatisticOverview(member, 'claims', {
      total: 1,
      allocated: 1,
      no_candidate: 0,
    });

    phase('claim-late');
    await member.goto(`/claims/${allocatedId}`);
    let release = () => {};
    let started = () => {};
    let settled = () => {};
    const gate = new Promise<void>((resolve) => {
      release = resolve;
    });
    const fetched = new Promise<void>((resolve) => {
      started = resolve;
    });
    const finished = new Promise<void>((resolve) => {
      settled = resolve;
    });
    const rawPath = `**/api/v1/data-claims/${allocatedId}/payload`;
    await member.route(
      rawPath,
      async (route) => {
        try {
          const actual = await route.fetch();
          expect(actual.status()).toBe(200);
          started();
          await gate;
          // The UI intentionally aborts this delivery; no response error/body may enter logs.
          await route.fulfill({ response: actual }).catch(() => {});
        } finally {
          settled();
        }
      },
      { times: 1 },
    );
    try {
      await member
        .getByRole('button', { name: '查看领取原文', exact: true })
        .click();
      await fetched;
      expect(
        (
          await http(page, access, `/users/${members.user.id}/status`, 'PUT', {
            status: 'disabled',
          })
        ).status,
      ).toBe(200);
      await member
        .getByRole('button', { name: '隐藏并清除领取原文', exact: true })
        .click();
      await expect(
        member.getByRole('button', { name: '更新权限', exact: true }),
      ).toBeEnabled();
      await member
        .getByRole('button', { name: '更新权限', exact: true })
        .click();
      await expect(
        member.getByRole('button', { name: '登录', exact: true }),
      ).toBeVisible();
      release();
      await finished;
      await clearSecrets(member, [secret]);
    } finally {
      release();
      await member.unroute(rawPath);
    }

    phase('claim-scopes');
    await page.goto(`/users/${members.api_user.id}/tokens`);
    await page.getByRole('button', { name: '签发 Token', exact: true }).click();
    await page.getByLabel('Token 名称', { exact: true }).fill('claim-full');
    const labels = [
      '领取一条数据（永久归属自身）',
      '查询自身领取记录与核对结果',
      '读取自身领取原文（敏感内容）',
    ];
    for (const label of labels) {
      await expect(
        page.getByRole('checkbox', { name: label, exact: true }),
      ).not.toBeChecked();
      await page.getByRole('checkbox', { name: label, exact: true }).check();
    }
    const issued = response(
      page,
      `/users/${members.api_user.id}/tokens`,
      'POST',
    );
    await page.getByRole('button', { name: '确认签发', exact: true }).click();
    const issuedResult = await issued;
    expect(issuedResult.status()).toBe(201);
    const full = (await issuedResult.json()).data as {
      id: string;
      token: string;
    };
    await expect(
      page.getByLabel('API Token 原文', { exact: true }),
    ).toBeVisible();
    await page
      .getByRole('button', { name: '完成并清除 Token 原文', exact: true })
      .click();
    await clearSecrets(page, [secret, full.token]);
    async function issue(name: string, scopes: string[]) {
      const result = await http(
        page,
        access,
        `/users/${members.api_user.id}/tokens`,
        'POST',
        { name, scopes, expires_in_days: 1 },
      );
      expect(result.status).toBe(201);
      return result.body.data as { id: string; token: string };
    }
    const allocate = await issue('claim-allocate', ['data.claim']);
    const read = await issue('claim-read', ['data.claim.read']);
    const raw = await issue('claim-raw', ['data.claim.payload.read']);
    const machineRequests = Array.from({ length: 8 }, () => randomUUID());
    const results = await Promise.all(
      machineRequests.map((request_id) =>
        http(page, allocate.token, '/data-claims', 'POST', {
          type_id: typeId,
          request_id,
        }),
      ),
    );
    expect(results.every((v) => v.status === 201)).toBe(true);
    const allocated = results.filter(
      (v) => v.body.data.outcome === 'allocated',
    );
    expect(allocated.length).toBe(1);
    expect(
      results.filter((v) => v.body.data.outcome === 'no_candidate').length,
    ).toBe(7);
    const machineClaim = allocated[0]!.body.data as {
      id: string;
      request_id: string;
      record_id: string;
    };
    expect(machineClaim.record_id).toBe(second);
    const empty = results.find((v) => v.body.data.outcome === 'no_candidate')!
      .body.data;
    const statisticParams = new URLSearchParams({
      created_from: new Date(Date.now() - 7 * 86400000).toISOString(),
      created_to: new Date(Date.now() + 1000).toISOString(),
      type_id: typeId,
    });
    const statisticPath = `/data-statistics/claims?${statisticParams}`;
    expect(
      (await http(page, read.token, statisticPath)).body.data.counts,
    ).toEqual({ total: 8, allocated: 1, no_candidate: 7 });
    expect((await http(page, allocate.token, statisticPath)).status).toBe(403);
    expect((await http(page, raw.token, statisticPath)).status).toBe(403);
    expect(
      (await http(page, access, statisticPath)).body.data.counts.total,
    ).toBe(0);
    expect(
      (await http(page, allocate.token, `/data-claims/${machineClaim.id}`))
        .status,
    ).toBe(403);
    expect(
      (
        await http(
          page,
          allocate.token,
          `/data-claims/${machineClaim.id}/payload`,
        )
      ).status,
    ).toBe(403);
    expect(
      (await http(page, read.token, `/data-claims/${machineClaim.id}`)).status,
    ).toBe(200);
    expect(
      (await http(page, read.token, `/data-claims/${machineClaim.id}/payload`))
        .status,
    ).toBe(403);
    expect(
      (
        await http(page, read.token, '/data-claims', 'POST', {
          type_id: typeId,
          request_id: randomUUID(),
        })
      ).status,
    ).toBe(403);
    expect(
      (await http(page, raw.token, `/data-claims/${machineClaim.id}`)).status,
    ).toBe(403);
    expect(
      (await http(page, raw.token, `/data-claims/${machineClaim.id}/payload`))
        .status,
    ).toBe(200);
    expect(
      (
        await http(page, raw.token, '/data-claims', 'POST', {
          type_id: typeId,
          request_id: randomUUID(),
        })
      ).status,
    ).toBe(403);
    expect(
      (await http(page, full.token, `/data-claims/${empty.id}/payload`)).status,
    ).toBe(404);
    expect(
      (await http(page, full.token, `/data-claims/${allocatedId}`)).status,
    ).toBe(404);
    const replays = await Promise.all(
      Array.from({ length: 8 }, () =>
        http(page, full.token, '/data-claims', 'POST', {
          type_id: typeId,
          request_id: machineClaim.request_id,
        }),
      ),
    );
    expect(
      replays.every(
        (v) => v.status === 200 && v.body.data.id === machineClaim.id,
      ),
    ).toBe(true);
    expect(
      (await http(page, full.token, `/data-claims/${machineClaim.id}/payload`))
        .status,
    ).toBe(200);
    phase('claim-replacement');
    for (const token of [allocate, read, raw, full]) {
      expect(
        (
          await http(
            page,
            access,
            `/users/${members.api_user.id}/tokens/${token.id}`,
            'DELETE',
          )
        ).status,
      ).toBe(200);
      expect(
        (await http(page, token.token, `/data-claims/${machineClaim.id}`))
          .status,
      ).toBe(401);
    }
    const replacement = await issue('claim-replacement', [
      'data.claim.read',
      'data.claim.payload.read',
    ]);
    expect(
      (
        await http(
          page,
          replacement.token,
          `/data-claims?request_id=${machineClaim.request_id}`,
        )
      ).body.data.items[0].id,
    ).toBe(machineClaim.id);
    expect(
      (
        await http(
          page,
          replacement.token,
          `/data-claims/${machineClaim.id}/payload`,
        )
      ).status,
    ).toBe(200);
    expect(
      (
        await http(page, replacement.token, '/data-claims', 'POST', {
          type_id: typeId,
          request_id: randomUUID(),
        })
      ).status,
    ).toBe(403);
    expect(
      (
        await http(
          page,
          access,
          `/users/${members.api_user.id}/tokens/${replacement.id}`,
          'DELETE',
        )
      ).status,
    ).toBe(200);
    await clearSecrets(page, [
      secret,
      full.token,
      allocate.token,
      read.token,
      raw.token,
      replacement.token,
    ]);
    phase('claim-logout');
    await logout(page);
  } finally {
    await memberContext.close();
  }
});

test('B20-CAPACITY bounded 32 callers and 64 permanent identities', async ({
  page,
}) => {
  test.setTimeout(240_000);
  page.setDefaultTimeout(15_000);
  const { root, secret } = credentials();
  phase('claim-capacity-setup');
  const access = await login(page, root);
  await reauth(page, root);
  const typeId = await createType(page, access, 'browser_claim_capacity');
  for (let index = 0; index < 64; index++) {
    const id = await submit(page, access, typeId, `capacity-${index}`, secret);
    expect(
      (
        await http(page, access, `/data-publications/${id}`, 'PUT', {
          expected_revision: 0,
          status: 'published',
        })
      ).status,
    ).toBe(201);
  }
  phase('claim-capacity');
  const samples: Record<
    'allocated' | 'no_candidate' | 'replay' | 'conflict',
    number[]
  > = { allocated: [], no_candidate: [], replay: [], conflict: [] };
  const records = new Set<string>();
  let first: { id: string; request_id: string } | undefined;
  const start = performance.now();
  for (let wave = 0; wave < 5 && records.size < 64; wave++) {
    const results = await Promise.all(
      Array.from({ length: 32 }, () =>
        http(page, access, '/data-claims', 'POST', {
          type_id: typeId,
          request_id: randomUUID(),
        }),
      ),
    );
    for (const result of results) {
      expect(result.status).toBe(201);
      const value = result.body.data;
      if (value.outcome === 'allocated') {
        expect(records.has(value.record_id)).toBe(false);
        records.add(value.record_id);
        first ??= value;
        samples.allocated.push(result.ms);
      } else {
        expect(value.outcome).toBe('no_candidate');
        expect(value.record_id).toBeNull();
        samples.no_candidate.push(result.ms);
      }
    }
  }
  expect(records.size).toBe(64);
  const empty = await Promise.all(
    Array.from({ length: 32 }, () =>
      http(page, access, '/data-claims', 'POST', {
        type_id: typeId,
        request_id: randomUUID(),
      }),
    ),
  );
  for (const value of empty) {
    expect(value.status).toBe(201);
    expect(value.body.data.outcome).toBe('no_candidate');
    samples.no_candidate.push(value.ms);
  }
  const replays = await Promise.all(
    Array.from({ length: 8 }, () =>
      http(page, access, '/data-claims', 'POST', {
        type_id: typeId,
        request_id: first!.request_id,
      }),
    ),
  );
  for (const replay of replays) {
    expect(replay.status).toBe(200);
    expect(replay.body.data.id).toBe(first!.id);
    samples.replay.push(replay.ms);
  }
  const conflict = await http(page, access, '/data-claims', 'POST', {
    type_id: randomUUID(),
    request_id: first!.request_id,
  });
  expect(conflict.status).toBe(409);
  samples.conflict.push(conflict.ms);
  const measured = claimMetrics(samples, performance.now() - start);
  const history = await http(
    page,
    access,
    `/data-claims?type_id=${typeId}&page_size=100`,
  );
  expect(history.status).toBe(200);
  expect(history.body.data.total).toBe(measured.new_requests);
  await clearSecrets(page, [secret]);
  phase('claim-capacity-logout');
  await logout(page);
  test.info().annotations.push({
    type: 'claim-measurements',
    description: JSON.stringify(measured),
  });
});
