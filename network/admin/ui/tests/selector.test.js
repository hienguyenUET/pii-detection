// Bản JS của rule theo khoá / parser (src/selector.js) chạy đúng các ca kiểm thử chung với Python (proxy/test_keys.py).
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { test } from 'node:test';
import { keyHits, keyMatcher, normKey, parseSelector, selectPrompts } from '../src/selector.js';

const CASES = JSON.parse(readFileSync(new URL('../../../proxy/testdata/selector_cases.json', import.meta.url), 'utf-8'));
const META = CASES.meta;

test('chuẩn hoá tên khoá như Python', () => {
  for (const [raw, expected] of CASES.normalize) assert.equal(normKey(raw), expected, raw);
});

test('rule theo khoá: giá trị bị thay như inspector', () => {
  for (const item of CASES.keys.filter(c => c.hits)) {
    const hits = Object.fromEntries(Object.entries(keyHits(item.rules, item.body, META)).map(([path, hit]) => [path, hit.label]));
    assert.deepEqual(hits, item.hits, item.name);
  }
});

test('rule theo khoá: khoá sai / trùng bị báo lỗi', () => {
  for (const item of CASES.keys.filter(c => 'error' in c)) {
    const actions = item.rules.some(rule => rule.action && !['mask', 'block'].includes(rule.action));
    // action sai do form chặn (chỉ có Mask / Block), không thuộc keyMatcher.
    if (actions) continue;
    assert.ok(keyMatcher(item.rules, META).errors.length > 0, item.name);
  }
  assert.deepEqual(keyMatcher([{ rule: 'a', label: 'X', keys: ['customer.name', 'employee_id'] }], META).errors, []);
});

test('parser prompt: phần prompt gộp như inspector', () => {
  for (const item of CASES.parsers) {
    if (item.selector !== undefined) { assert.throws(() => parseSelector(item.selector), undefined, item.name); continue; }
    const { prompts, used } = selectPrompts(item.parsers, item.body);
    assert.deepEqual(prompts, item.prompts, item.name);
    assert.deepEqual(used, item.used, item.name);
  }
});
