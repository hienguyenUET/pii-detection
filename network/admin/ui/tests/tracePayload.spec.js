import { test, expect } from '@playwright/test';

test.beforeEach(async ({ page }) => {
  await page.goto('/#traces');
  await page.getByLabel('Tên đăng nhập').fill('admin');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
});

test('Request và Response có nội dung dễ đọc, JSON/thô và placeholder liên kết', async ({ page }, testInfo) => {
  const errors = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.route(/\/api\/traces\/[a-f0-9]+$/, async route => {
    const response = await route.fetch();
    const trace = await response.json();
    const body = JSON.parse(trace.request.body);
    body.system = 'System prompt đã che';
    body.max_tokens = 1024;
    body.tools = [{ name: 'lookup', description: 'Tìm bản ghi', input_schema: { type: 'object' } }];
    body.messages.push({ role: 'assistant', content: [{ type: 'tool_use', name: 'lookup', input: { id: 1 } }] });
    await route.fulfill({ json: { ...trace, request: { ...trace.request, body: JSON.stringify(body) } } });
  });
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const drawer = page.getByRole('dialog');
  await drawer.getByRole('tab', { name: 'Request', exact: true }).click();
  const request = drawer.getByRole('region', { name: 'Request', exact: true });
  await expect(request.getByText('System prompt đã che', { exact: true })).toBeVisible();
  await expect(request.locator('.turn-text').filter({ hasText: '<img src=x' })).toBeVisible();
  await expect(request.locator('img')).toHaveCount(0);
  await request.locator('.turn-text mark').first().click();
  await expect(drawer.locator('.entity').first()).toHaveAttribute('open', '');
  await request.getByText('Parameters', { exact: true }).click();
  await expect(request).toContainText('max_tokens');
  await request.getByText('Tools · 1', { exact: true }).click();
  await expect(request.locator('.tool')).toContainText('lookup');
  await page.screenshot({ path: testInfo.outputPath('request.png'), animations: 'disabled' });
  for (const mode of ['JSON', 'Thô']) {
    await request.getByRole('button', { name: mode, exact: true }).click();
    await expect(request.locator('pre').first()).toContainText('messages');
  }
  await drawer.getByRole('tab', { name: 'Phản hồi', exact: true }).click();
  const response = drawer.getByRole('region', { name: 'Response', exact: true });
  await expect(response.locator('.turn-text')).toHaveText('Xin chào');
  await response.getByRole('button', { name: 'JSON', exact: true }).click();
  await expect(response.locator('pre')).toContainText('content');
  await response.getByRole('button', { name: 'Mặc định', exact: true }).click();
  await page.screenshot({ path: testInfo.outputPath('response.png'), animations: 'disabled' });
  await drawer.getByRole('tab', { name: 'Hội thoại', exact: true }).click();
  await expect(drawer.locator('.drawer-body')).toContainText('Xin chào');
  expect(errors).toEqual([]);
});

test('SSE hiển thị tool call, cảnh báo cắt và không tràn trên mobile', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 390, height: 844 });
  await page.route(/\/api\/traces\/[a-f0-9]+$/, async route => {
    const response = await route.fetch();
    const trace = await response.json();
    const body = [
      { type: 'content_block_delta', delta: { type: 'text_delta', text: 'Trả lời <img src=x onerror=alert(1)>' } },
      { type: 'content_block_start', index: 1, content_block: { type: 'tool_use', name: 'lookup', input: {} } },
      { type: 'content_block_delta', index: 1, delta: { type: 'input_json_delta', partial_json: '{"id":1}' } }
    ].map(data => `data: ${JSON.stringify(data)}\n\n`).join('');
    await route.fulfill({ json: { ...trace, response: { ...trace.response, content_type: 'text/event-stream', body, truncated: true } } });
  });
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const drawer = page.getByRole('dialog');
  await drawer.getByRole('tab', { name: 'Phản hồi', exact: true }).click();
  const response = drawer.getByRole('region', { name: 'Response', exact: true });
  await expect(response).toContainText('Body dài, chỉ lưu phần đầu.');
  await expect(response.locator('.tool-call')).toContainText('lookup');
  await expect(response.locator('img')).toHaveCount(0);
  await response.getByText('SSE Events · 3', { exact: true }).click();
  await expect(response.locator('.events > details')).toHaveCount(3);
  await response.getByRole('button', { name: 'Thô', exact: true }).click();
  await expect(response.locator('pre')).toContainText('data:');
  await response.getByRole('button', { name: 'Mặc định', exact: true }).click();
  expect(await drawer.evaluate(node => node.scrollWidth === node.clientWidth)).toBe(true);
  expect(await response.evaluate(node => [...node.querySelectorAll('button')].every(button => button.getBoundingClientRect().right <= node.getBoundingClientRect().right))).toBe(true);
  expect(await response.locator('.body-modes .button-label').evaluateAll(labels => labels.every(label => label.scrollWidth <= label.clientWidth))).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('response-mobile.png'), animations: 'disabled' });
  await drawer.getByRole('tab', { name: 'Request', exact: true }).click();
  await expect(drawer.locator('.turn-text')).toBeVisible();
  expect(await drawer.evaluate(node => node.scrollWidth === node.clientWidth)).toBe(true);
});
