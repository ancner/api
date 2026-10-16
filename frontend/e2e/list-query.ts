import { expect, type Page } from '@playwright/test';

export async function verifyStatisticOverview(
  page: Page,
  kind: 'records' | 'publications' | 'claims',
  counts: Record<string, number>,
) {
  const panel = page.getByRole('region', { name: '数据统计概览' });
  await expect(panel.getByText('尚未查询统计。')).toBeVisible();
  // Fixtures may submit after mount; explicitly refresh the draft window.
  await panel
    .getByRole('button', { name: '填入最近7天（截至现在）', exact: true })
    .click();
  await expect(panel.getByText('尚未查询统计。')).toBeVisible();
  const start = await panel
    .getByLabel('统计开始时间（含时区）', { exact: true })
    .inputValue();
  const end = await panel
    .getByLabel('统计结束时间（含时区）', { exact: true })
    .inputValue();
  expect(Date.parse(end) - Date.parse(start)).toBe(7 * 86400000);
  const received = page.waitForResponse(
    (item) =>
      new URL(item.url()).pathname === `/api/v1/data-statistics/${kind}` &&
      item.request().method() === 'GET',
  );
  await panel.getByRole('button', { name: '查询统计', exact: true }).click();
  const response = await received;
  expect(response.status()).toBe(200);
  expect(response.headers()['cache-control']).toContain('no-store');
  const value = (await response.json()).data;
  expect(value.counts).toEqual(counts);
  expect(Date.parse(value.created_from)).toBe(Date.parse(start));
  expect(Date.parse(value.created_to)).toBe(Date.parse(end));
  await expect(panel.getByLabel('统计结果', { exact: true })).toBeVisible();
  await expect(
    panel.getByText('已应用统计类型：未指定（限当前授权范围）', {
      exact: true,
    }),
  ).toBeVisible();
  expect((await panel.locator('dd').allTextContents()).sort()).toEqual(
    Object.values(counts).map(String).sort(),
  );
}

export async function verifyListFilters(
  page: Page,
  options: {
    path: string;
    input: string;
    query: string;
    reset: string;
    typeId: string;
    count: number;
    unit: string;
  },
) {
  const summary = page.getByRole('complementary', { name: '当前查询条件' });
  await expect(summary.getByText('已应用筛选：无附加条件。')).toBeVisible();
  await expect(summary.getByRole('status')).toContainText(
    `当前筛选匹配${options.count}项${options.unit}`,
  );
  await page.getByLabel(options.input, { exact: true }).fill(options.typeId);
  await expect(summary.getByText('已应用筛选：无附加条件。')).toBeVisible();
  const received = (filtered: boolean) =>
    page.waitForResponse((item) => {
      const url = new URL(item.url());
      return (
        url.pathname === `/api/v1${options.path}` &&
        item.request().method() === 'GET' &&
        url.searchParams.get('type_id') ===
          (filtered ? options.typeId : null) &&
        url.searchParams.get('page') === '1'
      );
    });
  const applied = received(true);
  await page.getByRole('button', { name: options.query, exact: true }).click();
  expect((await applied).status()).toBe(200);
  await expect(
    summary.getByText(`已应用类型编号：${options.typeId}`, { exact: true }),
  ).toBeVisible();
  await expect(summary.getByRole('status')).toContainText(
    `当前筛选匹配${options.count}项${options.unit}`,
  );
  const reset = received(false);
  await page.getByRole('button', { name: options.reset, exact: true }).click();
  expect((await reset).status()).toBe(200);
  await expect(page.getByLabel(options.input, { exact: true })).toHaveValue('');
  await expect(summary.getByText('已应用筛选：无附加条件。')).toBeVisible();
  await expect(summary.getByRole('status')).toContainText(
    `当前筛选匹配${options.count}项${options.unit}`,
  );
}
