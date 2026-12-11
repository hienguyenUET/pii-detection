import { test, expect } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.addInitScript(() => {
    window.traceErrors = [];
    document.addEventListener('securitypolicyviolation', event => window.traceErrors.push(event.violatedDirective));
  });
  page.on('pageerror', error => page.evaluate(message => window.traceErrors.push(message), error.message));
  await page.goto('/#traces');
  await page.getByLabel('Tên đăng nhập').fill('admin');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.locator('#tab-traces tbody tr').first()).toBeVisible();
});

test.afterEach(async ({ page }) => {
  expect(await page.evaluate(() => window.traceErrors)).toEqual([]);
});

test('Graph và Step dùng cùng span, giữ lựa chọn và xem thuộc tính an toàn', async ({ page }, testInfo) => {
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const steps = page.getByRole('region', { name: 'Các bước xử lý', exact: true });
  const detail = steps.getByRole('region', { name: 'Chi tiết bước', exact: true });
  await expect(steps.locator('.span-row')).toHaveCount(6);
  await expect(steps.getByRole('button', { name: 'Step', exact: true })).toHaveAttribute('aria-pressed', 'true');
  await steps.getByRole('button', { name: /4\. dictionary/ }).click();
  await expect(detail).toContainText('hits');
  await expect(detail).toContainText('<img src=x onerror=alert(1)>');
  await expect(detail.locator('img')).toHaveCount(0);
  await expect(detail).toContainText('0 ms');
  await steps.getByRole('button', { name: 'Graph', exact: true }).click();
  await expect(steps.locator('.span-node')).toHaveCount(6);
  await expect(steps.locator('.span-graph path')).toHaveCount(5);
  await expect(steps.getByRole('button', { name: /4\. dictionary/ })).toHaveAttribute('aria-pressed', 'true');
  const nodes = steps.locator('.span-node');
  const positions = await nodes.evaluateAll(nodes => nodes.map(node => ({ left: node.offsetLeft, top: node.offsetTop })));
  expect(positions[3].left).toBeGreaterThan(positions[2].left);
  expect(positions[4].left).toBe(positions[3].left);
  expect(positions[5].left).toBe(positions[2].left);
  await nodes.last().focus();
  await page.keyboard.press('Enter');
  await expect(detail.getByRole('heading', { name: '6. upstream', exact: true })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('trace-graph.png'), animations: 'disabled' });
  await steps.getByRole('button', { name: 'Step', exact: true }).click();
  await expect(steps.getByRole('button', { name: /6\. upstream/ })).toHaveAttribute('aria-pressed', 'true');
  await page.screenshot({ path: testInfo.outputPath('trace-step.png'), animations: 'disabled' });
});

test('request bị chặn chỉ hiện bước đã ghi và lý do lỗi', async ({ page }) => {
  await page.locator('#tab-traces tbody tr.r-row-blocked').click();
  const steps = page.getByRole('region', { name: 'Các bước xử lý', exact: true });
  await expect(steps.locator('.span-row')).toHaveCount(2);
  await steps.getByRole('button', { name: /2\. inspect/ }).click();
  await expect(steps.getByRole('region', { name: 'Chi tiết bước' })).toContainText('Endpoint chưa cấu hình');
  await steps.getByRole('button', { name: 'Graph', exact: true }).click();
  await expect(steps.locator('.span-node.error')).toHaveCount(2);
  await expect(steps.getByRole('button', { name: /upstream/ })).toHaveCount(0);
});

test('trace không có span không dựng bước giả', async ({ page }) => {
  await page.route(/\/api\/traces\/[a-f0-9]+$/, async route => {
    const response = await route.fetch();
    await route.fulfill({ json: { ...await response.json(), spans: [] } });
  });
  await page.locator('#tab-traces tbody tr').first().click();
  const steps = page.getByRole('region', { name: 'Các bước xử lý', exact: true });
  await expect(steps).toContainText('Trace này chưa lưu các bước xử lý.');
  await steps.getByRole('button', { name: 'Graph', exact: true }).click();
  await expect(steps.locator('.span-node')).toHaveCount(0);
});

test('Graph cuộn trong khung trên mobile', async ({ page }) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const steps = page.getByRole('region', { name: 'Các bước xử lý', exact: true });
  await steps.getByRole('button', { name: 'Graph', exact: true }).click();
  const scroll = steps.locator('.trace-steps-scroll');
  expect(await scroll.evaluate(node => node.scrollWidth > node.clientWidth)).toBe(true);
  expect(await page.getByRole('dialog').evaluate(node => node.scrollWidth === node.clientWidth)).toBe(true);
  await steps.getByRole('button', { name: /5\. regex/ }).focus();
  await page.keyboard.press('Space');
  await expect(steps.getByRole('region', { name: 'Chi tiết bước' }).getByRole('heading', { name: '5. regex', exact: true })).toBeVisible();
});
