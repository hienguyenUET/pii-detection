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

const dialog = (page) => page.getByRole('dialog', { name: 'Chi tiết trace', exact: true });

test('Flow và Graph thay nhau trong cùng khung, giữ bước đã chọn và cột chi tiết', async ({ page }, testInfo) => {
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const drawer = dialog(page);
  const spans = drawer.getByRole('region', { name: 'Spans', exact: true });
  const center = drawer.getByRole('region', { name: 'Chi tiết span', exact: true });
  const flow = spans.getByRole('list', { name: 'Flow', exact: true });
  const flowButton = spans.getByRole('button', { name: 'Flow', exact: true });
  await expect(flowButton).toHaveAttribute('aria-pressed', 'true');
  const graph = spans.getByRole('button', { name: 'Graph', exact: true });
  await expect(graph).toHaveAttribute('aria-pressed', 'false');
  await expect(spans.locator('.span-name')).toHaveText(['proxy', 'inspect', 'mask', 'dictionary', 'regex', 'upstream']);
  const positions = () => spans.locator('.span-row').evaluateAll(nodes => nodes.map(node => node.getBoundingClientRect().toJSON()));
  const vertical = await positions();
  expect(vertical.every((box, i) => !i || box.top >= vertical[i - 1].bottom)).toBe(true);
  expect(vertical[2].left).toBeGreaterThan(vertical[0].left);
  expect(vertical[3].left).toBeGreaterThan(vertical[2].left);
  expect(vertical[4].left).toBe(vertical[3].left);
  await expect(spans.locator('.span-row[aria-pressed="true"]')).toContainText('proxy');  // mặc định: span gốc
  // Không có tab Chat (proxy bắt mọi traffic, không chỉ hội thoại): span nào cũng cùng các tab.
  await expect(center.getByRole('tab')).toHaveText(['Request', 'Response', 'Attributes', 'Events', 'Che dữ liệu', 'Tóm tắt']);
  await spans.getByRole('button', { name: /^dictionary/ }).click();
  await expect(center.getByRole('tab')).toHaveText(['Request', 'Response', 'Attributes', 'Events', 'Che dữ liệu', 'Tóm tắt']);
  await expect(center.getByRole('tab', { name: 'Attributes', exact: true })).toHaveAttribute('aria-selected', 'true');
  await expect(spans.locator('.span-ms').first()).toHaveText('13 ms');
  await expect(center).toContainText('hits');
  await expect(center).toContainText('<img src=x onerror=alert(1)>');
  await expect(center.locator('img')).toHaveCount(0);
  await expect(spans.locator('.span-row[aria-pressed="true"]')).toContainText('dictionary');
  await expect(spans.locator('.span-list > li > ol > li > button .span-name')).toHaveText(['inspect', 'mask', 'upstream']);
  await expect(spans.locator('li:has(> button .span-name:text-is("mask")) > ol .span-name')).toHaveText(['dictionary', 'regex']);
  await spans.screenshot({ path: testInfo.outputPath('flow.png'), animations: 'disabled' });
  const detailBefore = await center.boundingBox();
  const treeBefore = await flow.boundingBox();
  await graph.click();
  await expect(graph).toHaveAttribute('aria-pressed', 'true');
  const canvas = spans.getByRole('region', { name: 'Sơ đồ bước xử lý' });
  expect(await center.boundingBox()).toEqual(detailBefore);
  const area = await canvas.boundingBox();
  await expect(flow).toHaveCount(0);
  await expect(flowButton).toHaveAttribute('aria-pressed', 'false');
  expect(area).toEqual(treeBefore);
  expect((await graph.boundingBox()).y).toBe((await flowButton.boundingBox()).y);
  expect(area.x + area.width).toBeLessThanOrEqual(detailBefore.x);
  await expect(canvas.locator('.graph-node[aria-pressed="true"]')).toHaveText('dictionary');
  const [proxy, inspect, mask, dictionary, regex, upstream] = await canvas.locator('.graph-node').evaluateAll(nodes => nodes.map(n => n.getBoundingClientRect().toJSON()));
  expect(mask.top).toBeGreaterThan(proxy.bottom);
  expect(inspect.top).toBe(mask.top);
  expect(upstream.top).toBe(mask.top);
  expect(dictionary.top).toBeGreaterThan(mask.bottom);
  expect(dictionary.top).toBe(regex.top);
  expect(dictionary.right).toBeLessThan(regex.left);
  await expect(center).toContainText('hits');
  await graph.hover();
  await drawer.screenshot({ path: testInfo.outputPath('graph.png'), animations: 'disabled' });
  await canvas.getByRole('button', { name: 'regex', exact: true }).click();
  await expect(canvas.locator('[aria-pressed="true"]')).toContainText('regex');
  await canvas.getByRole('button', { name: 'Phóng to' }).click();
  expect((await canvas.locator('.graph-node').first().boundingBox()).width).toBeGreaterThan(proxy.width);
  await canvas.getByRole('button', { name: 'Vừa khung' }).click();
  expect((await canvas.locator('.graph-node').first().boundingBox()).width).toBeCloseTo(proxy.width);
  await flowButton.click();
  await expect(flowButton).toHaveAttribute('aria-pressed', 'true');
  await expect(canvas).toHaveCount(0);
  expect(await center.boundingBox()).toEqual(detailBefore);
  await expect(spans.locator('.span-row[aria-pressed="true"]')).toContainText('regex');
  await expect(center).toContainText('Span · regex');
});

test('lọc bước theo tên và chọn đúng bước trong danh sách gốc', async ({ page }) => {
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const spans = dialog(page).getByRole('region', { name: 'Spans', exact: true });
  await dialog(page).getByRole('searchbox', { name: 'Lọc span theo tên', exact: true }).fill('up');
  await expect(spans.locator('.span-name')).toHaveText(['proxy', 'upstream']);
  await spans.getByRole('button', { name: /^upstream/ }).click();
  await expect(dialog(page).locator('.td-center-body')).toContainText('Span · upstream');
  await spans.getByRole('button', { name: 'Graph' }).click();
  await dialog(page).getByRole('searchbox').fill('regex');
  await expect(spans.locator('.span-row')).toHaveCount(0);
  await expect(spans.locator('.graph-node')).toHaveText(['proxy', 'mask', 'regex']);
  await dialog(page).getByRole('searchbox').fill('missing');
  await expect(spans).toContainText('Không có bước phù hợp.');
});

test('request bị chặn chỉ hiện bước đã ghi, span lỗi có viền đỏ và lý do lỗi', async ({ page }) => {
  await page.locator('#tab-traces tbody tr.r-row-blocked').click();
  const drawer = dialog(page);
  const spans = drawer.getByRole('region', { name: 'Spans', exact: true });
  await expect(spans.locator('.span-row')).toHaveCount(2);
  await expect(spans.locator('.span-row.error')).toHaveCount(2);
  await spans.getByRole('button', { name: /^inspect/ }).click();
  await drawer.getByRole('region', { name: 'Chi tiết span', exact: true }).getByRole('tab', { name: 'Attributes', exact: true }).click();
  await expect(drawer.getByRole('region', { name: 'Chi tiết span', exact: true })).toContainText('Endpoint chưa cấu hình');
});

test('trace không có span không dựng bước giả', async ({ page }) => {
  await page.route(/\/api\/traces\/[a-f0-9]+$/, async route => {
    const response = await route.fetch();
    await route.fulfill({ json: { ...await response.json(), spans: [] } });
  });
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const spans = dialog(page).getByRole('region', { name: 'Spans', exact: true });
  await expect(spans).toContainText('Trace này chưa lưu các bước xử lý.');
  await expect(spans.locator('.span-row')).toHaveCount(0);
  await expect(spans.getByRole('button')).toHaveCount(0);
});

test('cột Spans cuộn được trên mobile, span bấm bằng bàn phím', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.emulateMedia({ reducedMotion: 'reduce' });
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const drawer = dialog(page);
  const spans = drawer.getByRole('region', { name: 'Spans', exact: true });
  await spans.getByRole('button', { name: /^regex/ }).focus();
  await page.keyboard.press('Enter');
  const before = await drawer.locator('.td-center').boundingBox();
  await spans.getByRole('button', { name: 'Graph' }).click();
  await expect(spans.locator('.graph-node[aria-pressed="true"]')).toBeInViewport({ ratio: 1 });
  await expect(spans.locator('.graph-node[aria-pressed="true"]')).toHaveText('regex');
  expect(await drawer.locator('.td-center').boundingBox()).toEqual(before);
  await page.screenshot({ path: testInfo.outputPath('graph-mobile.png'), animations: 'disabled' });
  expect(await drawer.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
});
