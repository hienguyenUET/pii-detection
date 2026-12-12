"""Parser prompt người dùng (parsers.parse_parsers / select_prompts, selector) và chọn ảnh gửi vision theo prompt.

Thiết kế: docs/design/2026-12-11-configurable-parsers.md. Chạy từ network/: uv run python -m unittest proxy.test_parsers
"""
import json
import unittest
from pathlib import Path

from proxy import endpoints, parsers, pipeline

IMAGE = {"type": "input_image", "image_url": "data:image/png;base64,AAAA"}
SEED = parsers.parse_parsers(parsers.DEFAULT_PARSERS)
BY_PATH = {"/v1/chat/completions": "openai_chat", "/v1/responses": "openai_responses",
           "/backend-api/codex/responses": "openai_responses", "/v1/messages": "anthropic_messages"}


def paths(path, body):
    """Phần prompt theo parser có sẵn gán cho path (như bảng mẫu)."""
    return parsers.select_prompts([SEED[BY_PATH[path]]], body)[0]


def custom(**item):
    return parsers.parse_parsers([{"id": "p", **item}])["p"]


class PromptParserTest(unittest.TestCase):
    def test_seed_matches_rules_file(self):
        data = json.loads((Path(endpoints.__file__).parent / "rules" / "endpoints.json").read_text(encoding="utf-8"))
        self.assertEqual(data["parsers"], parsers.DEFAULT_PARSERS)
        self.assertEqual(parsers.select_prompts([], {"messages": []}), (None, ()))  # không parser: mọi phần

    def test_chat_completions(self):
        body = {"model": "x", "messages": [
            {"role": "system", "content": "Bạn là trợ lý"},
            {"role": "user", "content": "câu hỏi 1"},
            {"role": "assistant", "content": "trả lời", "tool_calls": [
                {"id": "c1", "type": "function", "function": {"name": "f", "arguments": "{}"}}]},
            {"role": "tool", "tool_call_id": "c1", "content": "kết quả tool"},
            {"role": "user", "content": [{"type": "text", "text": "câu hỏi 2"},
                                         {"type": "image_url", "image_url": {"url": "data:image/png;base64,AAAA"}},
                                         {"type": "file", "file": {"file_data": "AAAA"}}]}]}
        self.assertEqual(paths("/v1/chat/completions", body),
                         {"messages[1].content", "messages[4].content[0]", "messages[4].content[1]"})

    def test_responses_codex(self):
        body = {"model": "x", "instructions": "system dài", "input": [
            {"type": "message", "role": "developer",
             "content": [{"type": "input_text", "text": "<permissions instructions>...</permissions instructions>"}]},
            {"type": "message", "role": "user",
             "content": [{"type": "input_text", "text": "# AGENTS.md instructions for /repo\n\n<INSTRUCTIONS>..."}]},
            {"type": "message", "role": "user",
             "content": [{"type": "input_text", "text": "<environment_context>\n  <cwd>/Users/a</cwd>"}]},
            {"type": "message", "role": "user", "content": [{"type": "input_text", "text": "sửa bug này"}, IMAGE]},
            {"type": "reasoning", "summary": [], "encrypted_content": "gAAA"},
            {"type": "function_call", "call_id": "c1", "name": "shell", "arguments": "{\"command\": [\"cat\"]}"},
            {"type": "function_call_output", "call_id": "c1", "output": "nội dung file"},
            {"type": "message", "role": "assistant", "content": [{"type": "output_text", "text": "xong"}]},
            {"role": "user", "content": "tiếp đi"}]}  # message không ghi type
        self.assertEqual(paths("/backend-api/codex/responses", body),
                         {"input[3].content[0]", "input[3].content[1]", "input[8].content"})

    def test_responses_string_input_and_prompt_variables(self):
        body = {"input": "chỉ một câu", "prompt": {"id": "pmpt_1", "variables": {"ten_khach": "Tanaka"}}}
        self.assertEqual(paths("/v1/responses", body), {"input", "prompt.variables.ten_khach"})
        self.assertIsNone(paths("/v1/responses", {"model": "x"}))  # thiếu khoá bắt buộc input: không dùng parser

    def test_unknown_structure_scans_everything(self):
        # Lệch cấu trúc: None = NER / OCR mọi phần (quét rộng hơn, không hẹp hơn).
        cases = [("/v1/chat/completions", {"messages": "chuỗi"}),
                 ("/v1/chat/completions", {"messages": ["chuỗi"]}),
                 ("/v1/chat/completions", {"messages": [{"content": "không có role"}]}),
                 ("/v1/chat/completions", {"messages": [{"role": "user", "content": 5}]}),
                 ("/v1/chat/completions", {"messages": [{"role": "user", "content": [{"text": "không type"}]}]}),
                 ("/v1/responses", {"input": 5}),
                 ("/v1/responses", {"input": [{"type": "message", "content": "không role"}]}),
                 ("/v1/responses", {"input": [["lồng"]]})]
        for path, body in cases:
            with self.subTest(body=body):
                self.assertIsNone(paths(path, body))

    def test_in_prompt(self):
        prompts = frozenset({"input[3].content[0]"})
        self.assertTrue(parsers.in_prompt("input[3].content[0].text", prompts))
        self.assertTrue(parsers.in_prompt("input[3].content[0]", prompts))
        self.assertFalse(parsers.in_prompt("input[3].content[10]", prompts))  # không khớp tiền tố "content[1"
        self.assertFalse(parsers.in_prompt("input[3].content[1]", prompts))
        self.assertTrue(parsers.in_prompt("input[2]", frozenset({"input"})))
        self.assertTrue(parsers.in_prompt("bất kỳ", None))


    def test_anthropic_messages(self):
        body = {"model": "claude", "system": [{"type": "text", "text": "You are Claude Code"}], "messages": [
            {"role": "user", "content": [{"type": "text", "text": "<system-reminder>\nngữ cảnh</system-reminder>"},
                                         {"type": "text", "text": "Dự án phượng hoàng là gì?"},
                                         {"type": "image", "source": {"type": "base64", "data": "AAAA"}}]},
            {"role": "assistant", "content": [{"type": "text", "text": "trả lời"},
                                              {"type": "tool_use", "id": "t1", "name": "Read", "input": {}}]},
            {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t1", "content": "file khách hàng"}]},
            {"role": "user", "content": "câu chuỗi"}]}
        self.assertEqual(paths("/v1/messages", body),
                         {"messages[0].content[1]", "messages[0].content[2]", "messages[3].content"})

    def test_union_of_parsers(self):
        # ChatGPT web: vai trò ở author.role. openai_chat đủ requires nhưng không tìm được prompt -> không dùng;
        # parser web vẫn cho phần của nó (gộp, không bị parser đứng trước che mất).
        web = custom(requires=["messages"], prompts=["messages[].content.parts[]"])
        body = {"messages": [{"author": {"role": "user"}, "content": {"content_type": "text", "parts": ["câu hỏi"]}}]}
        prompts, used = parsers.select_prompts([SEED["openai_chat"], web], body)
        self.assertEqual((prompts, used), ({"messages[0].content.parts[0]"}, ("p",)))
        # Hai parser cùng dùng được: gộp phần prompt của cả hai.
        both = custom(requires=["messages"], prompts=["messages[role=system].content"])
        body = {"messages": [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]}
        prompts, used = parsers.select_prompts([SEED["openai_chat"], both], body)
        self.assertEqual((prompts, used), ({"messages[0].content", "messages[1].content"}, ("openai_chat", "p")))

    def test_selector_syntax(self):
        ok = {"a": ("key",), "a.b": ("key", "key"), "a[]": ("key", "each"), "a.*": ("key", "any"),
              "a[x=1|null][y=z].b": ("key", "each", "key"), "prompt.variables.*": ("key", "key", "any")}
        for text, kinds in ok.items():
            with self.subTest(text=text):
                self.assertEqual(tuple(step.kind for step in parsers.parse_selector(text).steps), kinds)
        step = parsers.parse_selector("a[x=1|null][y=z]").steps[1]
        self.assertEqual(step.filters, (("x", frozenset({"1"}), True), ("y", frozenset({"z"}), False)))
        for text in ["", "a.", ".a", "a[", "a[x]", "a[=1]", "a[x=]", "a[][]", "a[][x=1]", "a b", "a..b", "x" * 301, 5]:
            with self.subTest(text=text), self.assertRaises(ValueError):
                parsers.parse_selector(text)

    def test_validation(self):
        good = {"id": "p", "prompts": ["a"]}
        parsers.parse_parsers([good])
        bad = [[{"prompts": ["a"]}], [{"id": "P!", "prompts": ["a"]}], [good, good], [{"id": "p"}],
               [{**good, "lạ": 1}], [{**good, "skip_prefixes": ["ab"]}], [{**good, "requires": "a"}],
               [{**good, "prompts": ["a"] * 21}], [{**good, "prompts": ["a["]}], "x", [5]]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(ValueError):
                parsers.parse_parsers(data)

    def test_mismatch_and_skip(self):
        p = custom(prompts=["a[k=v]"], skip_prefixes=["<ctx>"])
        self.assertIsNone(p.find({"a": {"k": "v"}}))  # object ở chỗ cần mảng: lệch cấu trúc
        self.assertIsNone(p.find({"a": [{"k": {"x": 1}}]}))  # giá trị khoá lọc là object
        self.assertEqual(p.find({"a": [{"k": "v", "text": "  <ctx> môi trường"}, {"k": "v", "text": "hỏi"}]}), {"a[1]"})
        self.assertEqual(custom(prompts=["a[k=true|3]"]).find({"a": [{"k": True}, {"k": 3}, {"k": "x"}]}), {"a[0]", "a[1]"})
        self.assertIsNone(custom(prompts=["a.b"]).find({"a": ["mảng"]}))  # mảng ở chỗ cần object


class UpgradeTest(unittest.TestCase):
    def test_old_table_gets_seed_parsers_by_path(self):
        old = {"hosts": [{"host": "chatgpt.com", "action": "mask"}], "endpoints": [
            {"id": "codex", "host": "chatgpt.com", "method": "POST", "path": "/backend-api/codex/responses", "action": "mask"},
            {"id": "web", "host": "chatgpt.com", "method": "POST", "path": "/backend-api/f/conversation", "action": "mask"},
            {"id": "chat", "host": "chatgpt.com", "path": "/v1/chat/completions", "action": "pass"}]}
        new = endpoints.upgrade(old)
        self.assertNotIn("parsers", old)  # không sửa bản gốc
        self.assertEqual([p["id"] for p in new["parsers"]], ["openai_chat", "openai_responses", "anthropic_messages"])
        self.assertEqual([e.get("parsers") for e in new["endpoints"]], [["openai_responses"], None, None])
        self.assertNotIn("parsers", new["hosts"][0])  # host không có path: không gán tự động
        parsed = endpoints.parse_endpoints(old)
        self.assertEqual([p.id for p in parsed.match("chatgpt.com", "POST", "/backend-api/codex/responses").parsers],
                         ["openai_responses"])
        self.assertEqual(endpoints.upgrade(new), new)  # đã có parsers: giữ nguyên

    def test_rows_reference_known_parsers(self):
        table = {"hosts": [{"host": "a.example", "action": "mask", "parsers": ["p"]}], "endpoints": [],
                 "parsers": [{"id": "p", "prompts": ["x"]}]}
        parsed = endpoints.parse_endpoints(table)
        self.assertEqual([p.id for p in parsed.match("a.example", "POST", "/any").parsers], ["p"])
        for rows in (["khong_co"], ["p", "p"], "p"):
            with self.subTest(rows=rows), self.assertRaises(ValueError):
                endpoints.parse_endpoints({**table, "hosts": [{"host": "a.example", "parsers": rows}]})
        with self.assertRaises(ValueError):  # xoá parser đang được dùng
            endpoints.parse_endpoints({**table, "parsers": []})


class PromptImagesTest(unittest.TestCase):
    def test_only_prompt_images_go_to_vision(self):
        body = {"input": [{"role": "user", "content": [{"type": "input_text", "text": "xem ảnh"}, IMAGE]},
                          {"type": "function_call_output", "call_id": "c1", "output": [dict(IMAGE)]}]}
        prompts = paths("/v1/responses", body)
        found = pipeline.prompt_images(body, ("input",), prompts)
        self.assertEqual([path for path, _, _ in found], ["input[0].content[1]"])
        # Không parser: mọi ảnh như trước; ảnh ngoài prompt vẫn được unscanned_files đếm (tệp chưa quét).
        self.assertEqual(len(pipeline.prompt_images(body, ("input",), None)), 2)
        self.assertEqual(pipeline.unscanned_files(body["input"]), 2)


if __name__ == "__main__":
    unittest.main()
