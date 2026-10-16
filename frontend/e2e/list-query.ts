import { expect, type Page } from '@playwright/test';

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
