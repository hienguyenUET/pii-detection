import { test, expect } from '@playwright/test';

// Chi tiết trace là Drawer phủ từ phải (role dialog, aria-label "Chi tiết trace") trên mọi màn hình.
const panel = (page) => page.getByRole('dialog', { name: 'Chi tiết trace', exact: true });

const codeText = region => region.locator('.lc').evaluateAll(lines => lines.map(line => line.textContent).join('\n'));

test.beforeEach(async ({ page }) => {
  await page.goto('/#traces');
  await page.getByLabel('Tên đăng nhập').fill('admin');
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
});

test('Tóm tắt, Request và Response: nội dung đọc được, JSON có số dòng, placeholder đi–về', async ({ page }, testInfo) => {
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
  const drawer = panel(page);
  const chat = drawer.getByRole('region', { name: 'Chi tiết span', exact: true });
  await expect(chat.getByRole('tab', { name: 'Request', exact: true })).toHaveAttribute('aria-selected', 'true');
  const format = chat.getByRole('region', { name: 'Body' }).getByRole('group', { name: 'Cách xem Body' });
  await expect(format.getByRole('button')).toHaveText(['Plain', 'JSON', 'Pretty']);
  await expect(format.getByRole('button', { name: 'Pretty' })).toHaveAttribute('aria-pressed', 'true');
  await expect(chat.getByRole('region', { name: 'Response', exact: true })).toHaveCount(0);
  await expect(chat.getByRole('rowheader', { name: 'authorization' })).toBeVisible();
  await expect(chat.getByRole('cell', { name: 'Bearer ***' })).toBeVisible();
  await expect(chat.getByRole('tab', { name: 'Chat', exact: true })).toHaveCount(0);  // tab Chat đã bỏ
  await chat.getByRole('tab', { name: 'Tóm tắt', exact: true }).click();  // hội thoại xem trong Tóm tắt
  await expect(chat.getByRole('region', { name: 'Inputs', exact: true })).toContainText('System prompt đã che');
  await expect(chat.locator('.turn-text').filter({ hasText: '<img src=x' })).toBeVisible();
  await expect(chat).toContainText('Assistant dùng');
  await expect(chat).toContainText('ƒ lookup');
  await expect(drawer.locator('img')).toHaveCount(0);
  // Placeholder đi: Tóm tắt -> Che dữ liệu, mở đúng phát hiện.
  await chat.locator('.turn-text mark').first().click();
  const masking = drawer.getByRole('region', { name: 'Che dữ liệu', exact: true });
  await expect(masking.locator('.entity').first()).toHaveAttribute('open', '');
  // Placeholder về: Che dữ liệu -> cuộn tới chỗ trong Request.
  await masking.locator('.entity mark').first().click();
  await expect(chat.locator('mark.ph.pulse').first()).toBeVisible();
  await expect(chat.getByRole('tab', { name: 'Request' })).toHaveAttribute('aria-selected', 'true');
  const request = chat.getByRole('region', { name: 'Request', exact: true });
  await request.getByText('Parameters', { exact: true }).click();
  await expect(request).toContainText('max_tokens');
  await request.getByText('Tools · 1', { exact: true }).click();
  await expect(request.locator('.tool')).toContainText('lookup');
  const response = chat.getByRole('region', { name: 'Response', exact: true });
  const openTab = name => chat.getByRole('tab', { name, exact: true }).click();
  await openTab('Response');
  await expect(request).toHaveCount(0);
  await expect(response).toContainText('Xin chào');
  await expect(response).toContainText('HTTP/1.1 200 OK');
  await expect(response.getByRole('cell')).toHaveText('application/json');
  await format.getByRole('button', { name: 'JSON' }).click();
  expect(JSON.parse(await codeText(response))).toEqual({ content: [{ type: 'text', text: 'Xin chào' }] });
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write']);
  const copyMessage = async name => {
    await chat.getByRole('button', { name: `Sao chép ${name}`, exact: true }).click();
    return page.evaluate(() => navigator.clipboard.readText());
  };
  expect(JSON.parse(await copyMessage('Response'))).toMatchObject({
    status_line: 'HTTP/1.1 200 OK', headers: [['content-type', 'application/json']],
    body: { content: [{ type: 'text', text: 'Xin chào' }] }
  });
  await page.screenshot({ path: testInfo.outputPath('payload.png'), animations: 'disabled' });
  await openTab('Request');
  await expect(request.locator('pre')).toContainText('messages');
  await expect(request.locator('.ln').first()).toHaveText('1');
  await expect(request.locator('.jt-key').first()).toBeVisible();
  expect(JSON.parse(await copyMessage('Request'))).toMatchObject({
    method: 'POST', url: 'https://api.anthropic.com/v1/messages',
    headers: [['authorization', 'Bearer ***']], body: { max_tokens: 1024 }
  });
  await request.locator('mark').first().click();
  await masking.locator('.entity mark').first().click();
  await expect(format.getByRole('button', { name: 'JSON' })).toHaveAttribute('aria-pressed', 'true');
  await format.getByRole('button', { name: 'Plain' }).click();
  expect(await copyMessage('Request')).toContain('POST https://api.anthropic.com/v1/messages\nauthorization: Bearer ***\n\n{');
  expect(await codeText(request)).toContain('"max_tokens":1024');
  await openTab('Response');
  expect(await codeText(response)).toBe('{"content":[{"type":"text","text":"Xin chào"}]}');
  expect(await copyMessage('Response')).toBe('HTTP/1.1 200 OK\ncontent-type: application/json\n\n{"content":[{"type":"text","text":"Xin chào"}]}');
  await format.getByRole('button', { name: 'Pretty' }).click();
  await expect(response.locator('.turn')).toBeVisible();
  expect(errors).toEqual([]);
});

test('SSE hiển thị tool call và event, cảnh báo cắt', async ({ page }, testInfo) => {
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
  const drawer = panel(page);
  const chat = drawer.getByRole('region', { name: 'Chi tiết span', exact: true });
  await chat.getByRole('tab', { name: 'Response', exact: true }).click();
  const response = chat.getByRole('region', { name: 'Response', exact: true });
  await expect(response).toContainText('Body dài, chỉ lưu phần đầu.');
  await expect(response.locator('.tool-call')).toContainText('lookup');
  await expect(response.locator('img')).toHaveCount(0);
  await chat.getByRole('button', { name: 'JSON', exact: true }).click();
  await expect(response).toContainText('"event": "content_block_delta"');
  await chat.getByRole('button', { name: 'Plain', exact: true }).click();
  await expect(response).toContainText('data: {');
  await expect(chat.locator('img')).toHaveCount(0);
  await chat.getByRole('tab', { name: 'Events', exact: true }).click();
  await expect(chat.locator('.event-item')).toHaveCount(3);
  await expect(chat.locator('img')).toHaveCount(0);
  await page.screenshot({ path: testInfo.outputPath('events-mobile.png'), animations: 'disabled' });
  expect(await drawer.evaluate(node => node.scrollWidth <= node.clientWidth + 1)).toBe(true);
});

test('body bị cắt giữ dạng chuỗi trong JSON, header trùng tên và bố cục hẹp', async ({ page }, testInfo) => {
  await page.route(/\/api\/traces\/[a-f0-9]+$/, async route => {
    const trace = await (await route.fetch()).json();
    trace.request.body = '{"partial":';
    trace.request.body_truncated = true;
    trace.response.headers = [['x-log', 'first'], ['x-log', 'last'], ['x-long', 'a'.repeat(500)]];
    await route.fulfill({ json: trace });
  });
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const drawer = panel(page);
  const headers = drawer.getByRole('region', { name: 'Headers' });
  const body = drawer.getByRole('region', { name: 'Body' });
  await headers.getByRole('button').click();
  await expect(headers.getByRole('table')).toHaveCount(0);
  await body.getByRole('button', { name: 'JSON', exact: true }).click();
  await expect(headers.getByRole('button')).toHaveAttribute('aria-expanded', 'false');
  await expect(body).toContainText('Body dài');
  await expect(body).toContainText('Body được giữ dưới dạng chuỗi');
  expect(JSON.parse(await codeText(body))).toBe('{"partial":');
  await drawer.getByRole('tab', { name: 'Response' }).click();
  await expect(headers.getByRole('rowheader', { name: 'x-log' })).toHaveCount(2);
  await expect(headers.getByRole('cell')).toHaveText(['first', 'last', 'a'.repeat(500)]);
  await body.getByRole('button', { name: 'Body', exact: true }).click();
  await expect(body.locator('pre')).toHaveCount(0);
  await expect(headers.getByRole('table')).toBeVisible();
  await body.getByRole('button', { name: 'Body', exact: true }).click();
  await page.setViewportSize({ width: 390, height: 844 });
  await expect(drawer.locator('.td-spans')).toBeInViewport();
  expect((await body.boundingBox()).y).toBeGreaterThan((await headers.boundingBox()).y);
  expect(await drawer.locator('.io-section').evaluateAll(nodes => nodes.every(el => el.scrollWidth <= el.clientWidth + 1))).toBe(true);
  await page.screenshot({ path: testInfo.outputPath('exchange-mobile.png'), animations: 'disabled' });
});

test('bị chặn, pass, không có body và body có <script> phân biệt đúng và chỉ hiện chữ', async ({ page }) => {
  const drawer = panel(page);
  // Trace bị chặn (dữ liệu thật): body chứa <script>, đánh dấu chưa gửi provider.
  await page.locator('#tab-traces tbody tr.r-row-blocked').click();
  const chat = drawer.getByRole('region', { name: 'Chi tiết span', exact: true });
  await expect(drawer.getByRole('region', { name: 'Chi tiết span', exact: true })).toContainText('Body chưa gửi provider');
  await expect(drawer.locator('script')).toHaveCount(0);
  await expect(chat.locator('.turn-text').filter({ hasText: '<script>alert(1)</script>' })).toBeVisible();
  await chat.getByRole('tab', { name: 'Response' }).click();
  await expect(chat.getByRole('region', { name: 'Response', exact: true })).toContainText('Proxy đã chặn, không gửi provider.');
  await drawer.getByRole('tab', { name: 'Che dữ liệu' }).click();
  await expect(drawer.getByRole('region', { name: 'Che dữ liệu', exact: true })).toContainText('Chặn, không gửi provider');

  // Endpoint pass (dữ liệu thật): không lưu body, không quét, không có phản hồi.
  await drawer.getByRole('button', { name: 'Đóng', exact: true }).click();  // panel phủ danh sách: đóng trước
  await expect(drawer).toHaveCount(0);
  await page.locator('#tab-traces tbody tr.r-row-passed', { hasText: '000000000004' }).click();
  await expect(chat).toContainText('Không lưu body (pass: không quét, không lưu body).');
  await chat.getByRole('tab', { name: 'Response' }).click();
  await expect(chat.getByRole('region', { name: 'Response', exact: true })).toContainText('Không lưu body phản hồi');
  await drawer.getByRole('tab', { name: 'Che dữ liệu' }).click();
  await expect(drawer.getByRole('region', { name: 'Che dữ liệu', exact: true })).toContainText('Không quét');
});

test('mũi tên lên / xuống đổi trace theo thứ tự danh sách, k / j cũng vậy, Esc đóng và trả focus', async ({ page }) => {
  const drawer = panel(page);
  const row = page.locator('#tab-traces tbody tr.r-row-filtered').first();
  await row.click();
  const id = drawer.locator('.td-meta code');
  await expect(id).toHaveText('000000000001');
  await drawer.getByRole('button', { name: 'Sau', exact: true }).click();  // dòng kế tiếp: trace bị chặn
  await expect(id).toHaveText('000000000002');
  await page.keyboard.press('k');  // lên một dòng
  await expect(id).toHaveText('000000000001');
  await page.keyboard.press('j');
  await expect(id).toHaveText('000000000002');
  await expect(drawer.getByRole('button', { name: 'Trước', exact: true })).toBeEnabled();
  await page.keyboard.press('Escape');
  await expect(drawer).toHaveCount(0);
  await expect(page.locator('#tab-traces tbody tr[data-rowkey="trace:000000000002"]')).toBeFocused();
});

test('hội thoại có tool và kết quả dài vẫn cuộn tới lượt cuối', async ({ page }, testInfo) => {
  await page.setViewportSize({ width: 1656, height: 886 });
  await page.route(/\/api\/traces\/[a-f0-9]+$/, async route => {
    const trace = await (await route.fetch()).json();
    trace.request.body = JSON.stringify({ messages: [
      { role: 'user', content: 'Kiểm tra trạng thái đơn hàng của [CUSTOMER_NAME_1] giúp tôi.' },
      { role: 'assistant', content: [{ type: 'tool_use', name: 'lookup_order', input: { order_id: 1042, locale: 'vi' } }] },
      { role: 'tool', tool_call_id: 'lookup_order', content: 'Đơn hàng đang được giao.' }
    ] });
    trace.response.body = JSON.stringify({ content: [{ type: 'text', text: 'Đơn hàng 1042 đang được giao.' }] });
    await route.fulfill({ json: trace });
  });
  await page.locator('#tab-traces tbody tr.r-row-filtered').first().click();
  const drawer = panel(page);
  const turns = drawer.locator('.turn');
  await expect(turns.locator('.turn-role')).toHaveText(['User', 'Assistant', 'Tool']);
  await page.screenshot({ path: testInfo.outputPath('trace-flow.png'), animations: 'disabled' });
  await page.setViewportSize({ width: 390, height: 680 });
  await turns.nth(2).scrollIntoViewIfNeeded();
  await expect(turns.nth(2)).toBeInViewport();
  expect(await turns.evaluateAll(nodes => nodes.every(node => node.scrollHeight <= node.clientHeight + 1))).toBe(true);
  await drawer.getByRole('tab', { name: 'Response' }).click();
  await expect(turns.locator('.turn-role')).toHaveText(['Assistant']);
});
