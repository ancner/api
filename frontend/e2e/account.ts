import { expect, type Page } from '@playwright/test';

/**
 * After sign-in the application lands on the overview page (left-sidebar layout).
 * Older flows start from the account page, which is reached through the sidebar,
 * so the navigation itself is exercised rather than bypassed with a reload.
 */
export async function openAccount(page: Page) {
  await expect(
    page.getByRole('heading', { name: '概览', exact: true }),
  ).toBeVisible();
  await page
    .getByRole('navigation', { name: '账号导航', exact: true })
    .getByRole('link', { name: '个人资料', exact: true })
    .click();
  await expect(
    page.getByRole('heading', { name: '个人资料', exact: true }),
  ).toBeVisible();
}
