import { test, expect } from '@playwright/test';
import { action, fakeWrites, press } from './actions.js';

async function login(page, role = 'admin') {
  await page.goto('/#rules');
  await page.getByLabel('Tên đăng nhập').fill(role);
  await page.getByLabel('Mật khẩu').fill('test-password');
  await page.getByRole('button', { name: 'Đăng nhập', exact: true }).click();
  await expect(page.getByRole('heading', { name: 'PII', exact: true })).toBeVisible();
}

// Tab con của PII (Keyword / Regex / Khoá JSON / NER / OCR / Version).
async function sub(page, name) {
  await page.getByRole('tablist', { name: 'PII', exact: true }).getByRole('tab', { name, exact: true }).click();
}

test('PII chia tab con, bảng có STT, Áp dụng là chip', async ({ page }) => {
  await login(page);
  await expect(page).toHaveURL(/#pii\/keyword$/);  // link #rules cũ
  const tabs = page.getByRole('tablist', { name: 'PII', exact: true }).getByRole('tab');
  await expect(tabs).toHaveText(['Keyword', 'Regex', 'Khoá JSON', 'NER / OCR', 'Version']);
  const keywords = page.getByRole('table', { name: 'Rule Keyword', exact: true });
  await expect(keywords.locator('th').first()).toHaveText('STT');
  await expect(page.getByRole('table', { name: 'Rule Regex', exact: true })).toHaveCount(0);  // mỗi tab một loại rule
  await expect(keywords.locator('tbody tr').first().locator('.chip').first()).toHaveText('All');
  await sub(page, 'Regex');
  await expect(keywords).toHaveCount(0);
  await expect(page.getByRole('table', { name: 'Rule Regex', exact: true }).locator('th').first()).toHaveText('STT');
  await expect(page.getByRole('table', { name: 'Rule tên người', exact: true })).toHaveCount(0);  // không còn tab Tên người
  await sub(page, 'NER / OCR');
  // Hai panel: NER và OCR, mỗi panel một ngưỡng.
  await expect(page.getByRole('region', { name: 'Panel NER', exact: true }).getByLabel('Ngưỡng NER', { exact: true })).toBeVisible();
  await expect(page.getByRole('region', { name: 'Panel OCR', exact: true }).getByLabel('Ngưỡng OCR', { exact: true })).toBeVisible();
  await expect(page.getByLabel('Ghi chú version rule')).toHaveCount(0);  // khung ghi chú + Thao tác đã bỏ
  await expect(page.getByRole('button', { name: 'Thao tác bản nháp rule', exact: true })).toHaveCount(0);
  await sub(page, 'Version');
  await expect(page.getByRole('heading', { name: 'Version policy', exact: true })).toBeVisible();
  await expect(page.getByRole('table', { name: 'Version policy', exact: true }).locator('th').first()).toHaveText('STT');
  await expect(page.getByRole('table', { name: 'Lịch sử version', exact: true }).locator('th').first()).toHaveText('STT');
  await expect(page).toHaveURL(/#pii\/versions$/);
  await page.goto('/#versions');  // link #versions cũ
  await expect(page.getByRole('tab', { name: 'Version', exact: true, selected: true })).toBeVisible();
  await page.goto('/#pii/names');  // mở link tab Tên người cũ: về Keyword
  await page.reload();
  await expect(page.getByRole('tab', { name: 'Keyword', exact: true, selected: true })).toBeVisible();
});

test('sửa rule gửi ngay phần của tab đó; ngưỡng NER / OCR có Lưu / Huỷ riêng từng panel', async ({ page }, testInfo) => {
  const errors = [], violations = [], posts = [];
  page.on('pageerror', error => errors.push(error.message));
  await page.addInitScript(() => {
    window.ruleCsp = [];
    document.addEventListener('securitypolicyviolation', e => window.ruleCsp.push(e.violatedDirective));
  });
  // Ghi rule giả trên trình duyệt (server test dùng chung giữa các test chạy song song).
  let saved, revision = 50;
  await page.route('**/api/rules', async route => {
    if (route.request().method() === 'POST') {
      const data = route.request().postDataJSON();
      posts.push(data);
      if (data.section === 'detection') saved.detection = data.value; else saved.rules[data.section] = data.value;
      saved.revision = ++revision;
      return route.fulfill({ json: { revision } });
    }
    if (!saved) saved = await (await route.fetch()).json();
    return route.fulfill({ json: saved });
  });
  await login(page);
  await press(page, 'Thêm keyword');
  const dialog = page.getByRole('dialog');
  await expect(dialog.getByLabel('Tên rule')).toHaveCount(0);
  await expect(dialog.getByLabel('Nhãn')).toHaveCount(0);
  await expect(dialog.getByRole('checkbox', { name: 'Bật rule' })).toHaveCount(0);
  await dialog.getByLabel('Keyword (mỗi dòng một giá trị)').fill('Dự án Sao Mai\nProject Dawn\n');
  await expect(dialog.getByRole('combobox', { name: 'Hành động', exact: true })).toHaveText('Mask');
  await dialog.getByLabel('Mask value').fill('project_name');
  await dialog.getByRole('combobox', { name: 'Áp dụng', exact: true }).click();
  const scope = page.getByRole('listbox');
  await scope.getByRole('option', { name: 'NER', exact: true }).click();
  await expect(scope.getByRole('option', { name: 'All', exact: true }).getByRole('checkbox')).not.toBeChecked();
  await scope.getByRole('option', { name: 'All', exact: true }).click();
  await expect(scope.getByRole('option', { name: 'NER', exact: true }).getByRole('checkbox')).toBeChecked();
  await scope.getByRole('option', { name: 'NER', exact: true }).click();
  await scope.getByRole('option', { name: 'OCR', exact: true }).click();
  await scope.getByRole('option', { name: 'OCR', exact: true }).click();
  await page.screenshot({ path: testInfo.outputPath('rules-scope.png'), animations: 'disabled' });
  await page.keyboard.press('Escape');
  await expect(dialog.getByRole('combobox', { name: 'Áp dụng', exact: true }).locator('.chip')).toHaveText(['OCR', 'VLM']);
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  const keywords = page.getByRole('table', { name: 'Rule Keyword', exact: true });
  await expect(keywords.getByRole('row').filter({ hasText: 'Project Dawn' }).locator('.chip')).toHaveText(['OCR', 'VLM']);
  // Block / cho qua: không có ô mask value, bảng hiện "—"
  await press(page, 'Thêm keyword');
  await dialog.getByLabel('Keyword (mỗi dòng một giá trị)').fill('Mật danh Bắc Đẩu');
  await dialog.getByRole('combobox', { name: 'Hành động', exact: true }).click();
  await page.getByRole('listbox').getByRole('option', { name: 'Block', exact: true }).click();
  await expect(dialog.getByLabel('Mask value')).toHaveCount(0);
  await expect(dialog).toContainText('chặn cả request');
  await page.screenshot({ path: testInfo.outputPath('rules-keyword-block.png'), animations: 'disabled' });
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  const blockRow = keywords.getByRole('row').filter({ hasText: 'Mật danh Bắc Đẩu' });
  await expect(blockRow).toContainText('Block');
  await expect(blockRow).not.toContainText('_n]');
  await expect(page.getByRole('alert')).toContainText('Đã thêm keyword');
  await expect(page.getByRole('button', { name: /^(Huỷ|Lưu) / })).toHaveCount(0);
  await expect(page.locator('#tab-pii').getByText('Chưa lưu', { exact: true })).toHaveCount(0);
  const add = page.getByRole('button', { name: 'Thêm keyword', exact: true });
  const keywordBox = await keywords.boundingBox(), addBox = await add.boundingBox();
  expect(addBox.y + addBox.height).toBeLessThanOrEqual(keywordBox.y);  // nút ở trên bảng, bên phải
  expect(addBox.x + addBox.width).toBeGreaterThan(keywordBox.x + keywordBox.width - 40);
  await sub(page, 'Regex');
  await press(page, 'Thêm regex');
  await dialog.getByLabel('Tên rule').fill('employee_test');
  await dialog.getByLabel('Nhãn').fill('EMPLOYEE_ID');
  await dialog.getByLabel('Regex Python').fill('NV-\\d{4}');
  await dialog.getByRole('checkbox', { name: 'Không phân biệt hoa thường', exact: true }).check();
  await expect(dialog.getByRole('checkbox', { name: 'Bật rule' })).toHaveCount(0);
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('Đã thêm regex');
  await sub(page, 'NER / OCR');
  // Ngưỡng: mỗi panel có Lưu / Huỷ, chỉ bật khi đã sửa; rời ô không gửi; ngoài 0–1 báo lỗi, không gửi.
  const nerPanel = page.getByRole('region', { name: 'Panel NER', exact: true });
  const ocrPanel = page.getByRole('region', { name: 'Panel OCR', exact: true });
  const ner = nerPanel.getByLabel('Ngưỡng NER', { exact: true }), ocr = ocrPanel.getByLabel('Ngưỡng OCR', { exact: true });
  const saveNer = nerPanel.getByRole('button', { name: 'Lưu NER', exact: true });
  const cancelNer = nerPanel.getByRole('button', { name: 'Huỷ NER', exact: true });
  await expect(saveNer).toBeDisabled();
  await expect(cancelNer).toBeDisabled();
  const nerBefore = await ner.inputValue(), ocrBefore = await ocr.inputValue();
  await ner.fill('1.5');
  await ner.blur();
  await expect(saveNer).toBeEnabled();
  await expect(ocrPanel.getByRole('button', { name: 'Lưu OCR', exact: true })).toBeDisabled();  // panel kia không đổi
  expect(posts).toHaveLength(3);
  await saveNer.click();
  await expect(page.getByRole('alert')).toContainText('từ 0 đến 1');
  expect(posts).toHaveLength(3);
  await cancelNer.click();
  await expect(ner).toHaveValue(nerBefore);
  await expect(saveNer).toBeDisabled();
  await ocr.fill('0.4');
  await ner.fill('0.75');
  await page.screenshot({ path: testInfo.outputPath('rules-thresholds.png'), animations: 'disabled' });
  await saveNer.click();
  await expect(page.getByRole('alert')).toContainText('Đã đổi Ngưỡng NER thành 0.75');
  await expect(ner).toHaveValue('0.75');
  await expect(saveNer).toBeDisabled();
  await expect(ocr).toHaveValue('0.4');  // OCR vẫn đang sửa, chưa gửi
  await ocrPanel.getByRole('button', { name: 'Huỷ OCR', exact: true }).click();
  await expect(ocr).toHaveValue(ocrBefore);
  await page.getByRole('navigation', { name: 'Điều hướng chính' }).getByRole('button', { name: 'PII', exact: true }).click();
  await sub(page, 'Keyword');
  await expect(keywords).toContainText('Project Dawn');
  await expect(keywords.getByRole('row').filter({ hasText: 'Project Dawn' })).toContainText('[PROJECT_NAME_n]');
  expect(posts.map(post => post.section)).toEqual(['dictionary', 'dictionary', 'regex', 'detection']);
  // Mỗi lần gửi dùng bản sửa server vừa trả, nên các tab không xung đột nhau.
  expect(posts.slice(1).map(post => post.revision)).toEqual([51, 52, 53]);
  const data = { rules: { dictionary: posts[1].value, regex: posts[2].value }, detection: posts[3].value };
  expect(data.rules.dictionary.terms.at(-2)).toMatchObject({ applies_to: ['ocr', 'vlm'], values: ['Dự án Sao Mai', 'Project Dawn'], label: 'PROJECT_NAME', action: 'mask', enabled: true });
  expect(data.rules.dictionary.terms.at(-2).rule).toMatch(/^keyword_\d+$/);
  expect(data.rules.dictionary.terms.at(-1)).toMatchObject({ values: ['Mật danh Bắc Đẩu'], label: 'KEYWORD', action: 'block' });
  expect(data.rules.dictionary.terms.at(-1).rule).not.toBe(data.rules.dictionary.terms.at(-2).rule);
  expect(data.rules.regex.patterns.at(-1)).toMatchObject({ pattern: 'NV-\\d{4}', ignore_case: true });
  expect(data.detection.ner_min_score).toBe(0.75);
  expect(String(data.detection.ocr_min_score)).toBe(ocrBefore);  // Huỷ OCR: không gửi giá trị đang sửa
  await page.screenshot({ path: testInfo.outputPath('rules-desktop.png'), fullPage: true, animations: 'disabled' });
  await page.setViewportSize({ width: 390, height: 844 });
  await action(page, 'Thao tác Keyword 1', 'Sửa Keyword 1');
  await expect(dialog.getByRole('combobox', { name: 'Áp dụng', exact: true })).toBeVisible();
  await page.screenshot({ path: testInfo.outputPath('rules-mobile-editor.png'), animations: 'disabled' });
  violations.push(...await page.evaluate(() => window.ruleCsp));
  expect(errors).toEqual([]);
  expect(violations).toEqual([]);
});

test('xung đột khi ghi rule thì báo lỗi, đóng popup, tải lại bảng; Huỷ popup không gửi', async ({ page }) => {
  const posts = [];
  await page.route('**/api/rules', async route => {
    if (route.request().method() !== 'POST') return route.fallback();
    posts.push(route.request().postDataJSON());
    return route.fulfill({ status: 409, json: { error: 'Rule vừa được người khác sửa, tải lại.' } });
  });
  await login(page);
  await sub(page, 'Regex');
  const dialog = page.getByRole('dialog');
  await action(page, 'Thao tác Regex 1', 'Sửa Regex 1');
  await dialog.getByLabel('Ghi chú rule', { exact: true }).fill('Không được ghi');
  await dialog.getByRole('button', { name: 'Huỷ', exact: true }).click();
  expect(posts).toHaveLength(0);
  await action(page, 'Thao tác Regex 1', 'Sửa Regex 1');
  await dialog.getByLabel('Ghi chú rule', { exact: true }).fill('Không được ghi');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(page.getByRole('alert')).toContainText('người khác sửa');
  await expect(dialog).toHaveCount(0);
  expect(posts).toHaveLength(1);
  expect(posts[0].section).toBe('regex');
  await expect(page.getByRole('table', { name: 'Rule Regex', exact: true })).not.toContainText('Không được ghi');
});

test('dropdown rule giữ bật tắt, không có đưa lên/xuống và xác nhận xoá', async ({ page }) => {
  const posts = await fakeWrites(page, '**/api/rules');
  await login(page);
  await sub(page, 'Regex');
  const rows = page.getByRole('table', { name: 'Rule Regex', exact: true }).locator('tbody tr');
  const first = await rows.first().locator('td code').first().textContent();
  const count = await rows.count();
  await expect(rows.first().getByRole('button')).toHaveCount(1);
  const chip = rows.first().locator('td:nth-child(5) .badge');
  await expect(chip).toHaveText('Bật');
  await expect(chip).toHaveClass(/\bon\b/);
  const width = (await chip.boundingBox()).width;
  await action(page, 'Thao tác Regex 1', 'Bật tắt Regex 1');
  await expect(chip).toHaveText('Tắt');
  await expect(chip).toHaveClass(/\boff\b/);
  await expect(rows.first().locator('td').first()).toHaveCSS('opacity', '1');
  expect((await chip.boundingBox()).width).toBe(width);
  await action(page, 'Thao tác Regex 1', 'Bật tắt Regex 1');
  await expect(chip).toHaveClass(/\bon\b/);
  await page.getByRole('button', { name: 'Thao tác Regex 1', exact: true }).click();
  await expect(page.getByRole('menuitem', { name: /Đưa/ })).toHaveCount(0);
  await page.keyboard.press('Escape');
  await expect(rows.first()).toContainText(first);
  await expect(chip).toHaveClass(/\bon\b/);
  page.once('dialog', dialog => dialog.dismiss());
  await action(page, 'Thao tác Regex 2', 'Xoá Regex 2');
  await expect(rows).toHaveCount(count);
  page.once('dialog', dialog => dialog.accept());
  await action(page, 'Thao tác Regex 2', 'Xoá Regex 2');
  await expect(rows).toHaveCount(count - 1);
  // Bật / tắt hai lần + xoá đã xác nhận = 3 lần ghi; bỏ xác nhận không gửi.
  expect(posts.map(post => post.section)).toEqual(['regex', 'regex', 'regex']);
  expect(posts[2].value.patterns).toHaveLength(count - 1);
});

test('viewer không tải keyword, chỉ thấy Version và không tạo được version', async ({ page }) => {
  await login(page);
  await sub(page, 'Regex');
  await page.getByRole('button', { name: 'Đăng xuất', exact: true }).click();
  const reads = [];
  page.on('request', request => { if (request.url().endsWith('/api/rules')) reads.push(request); });
  await login(page, 'viewer');
  await expect(page.getByText('Chỉ quản trị viên được xem và sửa rule vì keyword có thể chứa dữ liệu nội bộ.')).toBeVisible();
  await expect(page.getByRole('table', { name: 'Rule Regex', exact: true })).toHaveCount(0);
  await expect(page.getByRole('tablist', { name: 'PII', exact: true }).getByRole('tab')).toHaveText(['Version']);
  await expect(page.getByRole('table', { name: 'Version policy', exact: true })).toBeVisible();
  await expect(page.getByRole('button', { name: 'Tạo version', exact: true })).toHaveCount(0);
  await expect(page.getByRole('button', { name: /Kích hoạt version/ })).toHaveCount(0);
  expect(reads).toEqual([]);
});

// Rule theo khoá JSON (docs/design/2026-12-11-json-key-rules.md): JSON mẫu của ô Thử không bao giờ rời trình duyệt.
function watchRequests(page) {
  const sent = [];
  page.on('request', request => sent.push(`${request.url()} ${request.postData() || ''}`));
  return sent;
}

test('Khoá JSON: tìm theo dạng chuẩn hoá, thêm rule bằng chip, báo lỗi khoá kỹ thuật / trùng', async ({ page }) => {
  const posts = await fakeWrites(page, '**/api/rules');
  await login(page);
  await sub(page, 'Khoá JSON');
  const table = page.getByRole('table', { name: 'Rule Khoá JSON', exact: true });
  await expect(table.locator('tbody tr').first()).toContainText('[NATIONAL_ID_n]');
  await expect(table.locator('tbody tr', { hasText: 'key_secret' })).toContainText('Tắt');  // rule chặn mẫu tắt sẵn
  await page.getByLabel('Tìm khoá hoặc nhãn').fill('SĐT');  // chuẩn hoá: SĐT = sdt
  await expect(table.locator('tbody tr')).toHaveCount(1);
  await expect(table.locator('tbody tr')).toContainText('[PHONE_n]');
  await page.getByLabel('Tìm khoá hoặc nhãn').fill('');
  await press(page, 'Thêm rule');
  const dialog = page.getByRole('dialog');
  await dialog.getByLabel('Nhãn').fill('employee');
  await expect(dialog.getByLabel('Nhãn')).toHaveValue('EMPLOYEE');
  const keyInput = dialog.getByLabel('Khoá', { exact: true });
  await keyInput.fill('name');
  await keyInput.press('Enter');
  await expect(dialog.getByRole('alert')).toContainText('khoá kỹ thuật');
  await dialog.locator('.key-chips .MuiChip-root', { hasText: 'name' }).locator('.MuiChip-deleteIcon').click();
  await keyInput.fill('sdt');
  await keyInput.press('Enter');
  await expect(dialog.getByRole('alert')).toContainText('đã có ở rule key_phone');
  await dialog.locator('.key-chips .MuiChip-root', { hasText: 'sdt' }).locator('.MuiChip-deleteIcon').click();
  await keyInput.fill('ma nhan vien, employee_id');  // dán danh sách: tự tách thành chip
  await expect(dialog.locator('.key-chips .MuiChip-root')).toHaveCount(2);
  await expect(dialog.locator('.key-chips')).toContainText('ma nhan vien → manhanvien');
  await dialog.getByRole('button', { name: 'Áp dụng', exact: true }).click();
  await expect(dialog).toHaveCount(0);
  expect(posts).toHaveLength(1);
  expect(posts[0].section).toBe('keys');
  expect(posts[0].value.rules.at(-1)).toEqual({ rule: expect.stringMatching(/^key_\d+$/), label: 'EMPLOYEE',
    keys: ['ma nhan vien', 'employee_id'], action: 'mask', enabled: true });
});

test('Khoá JSON và Parser: ô Thử tô kết quả, không gửi JSON mẫu lên server', async ({ page }) => {
  const sent = watchRequests(page);
  await login(page);
  await sub(page, 'Khoá JSON');
  const tester = page.locator('.card', { has: page.getByRole('heading', { name: 'Thử với JSON mẫu', exact: true }) });
  await tester.getByRole('button', { name: 'Dùng ví dụ', exact: true }).click();
  await expect(tester.getByRole('status')).toContainText('giá trị sẽ bị thay');
  const tree = tester.getByLabel('Kết quả thử');
  await expect(tree.locator('.jt-hit', { hasText: '"cmnd"' }).first()).toContainText('[NATIONAL_ID_1] · key_national_id');
  await expect(tree.locator('.jt-hit', { hasText: '"soDienThoai"' }).first()).toContainText('[PHONE_1]');
  await expect(tree.locator('.jt-hit', { hasText: '"ghi_chu"' })).toHaveCount(0);
  await tester.getByLabel('JSON mẫu').fill('{"x": {"password": "hunter2"}}');  // rule chặn mẫu đang tắt
  await expect(tester.getByRole('status')).toContainText('Không khoá nào khớp');
  await tester.getByLabel('JSON mẫu').fill('{oops');
  await expect(tester.getByRole('alert')).toContainText('JSON không hợp lệ');
  await page.getByRole('button', { name: 'Endpoint', exact: true }).click();
  const parserCard = page.locator('.card', { has: page.getByRole('heading', { name: 'Thử parser với JSON mẫu', exact: true }) });
  await parserCard.getByRole('button', { name: 'Dùng ví dụ', exact: true }).click();
  await expect(parserCard.getByRole('status')).toContainText('anthropic_messages: dùng được, 1 phần prompt');
  await expect(parserCard.getByRole('status')).toContainText('openai_responses: không dùng được (thiếu khoá bắt buộc input)');
  await parserCard.getByRole('group', { name: 'Parser để thử' }).getByRole('checkbox').first().uncheck();  // openai_chat
  await expect(parserCard.getByRole('status')).toContainText('NER / OCR chỉ chạy trên 1 phần prompt');
  await expect(parserCard.getByLabel('Kết quả thử').locator('.jt-skip')).toContainText('bỏ qua (skip_prefixes)');
  await page.getByRole('button', { name: 'PII', exact: true }).click();  // rời tab rồi quay lại: JSON mẫu đã mất
  await sub(page, 'Khoá JSON');
  await expect(tester.getByLabel('JSON mẫu')).toHaveValue('');
  const leaked = sent.filter(line => line.includes('Trần Thị Bình') || line.includes('hunter2') || line.includes('123456789'));
  expect(leaked).toEqual([]);
});
