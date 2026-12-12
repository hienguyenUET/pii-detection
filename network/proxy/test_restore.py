"""Trả lại giá trị gốc trong phản hồi (restore.py): JSON, SSE ba định dạng, placeholder bị cắt ở mọi vị trí, lỗi."""
import json
import unittest

from proxy import restore

TABLE = {"[PERSON_NAME_1]": "Nguyễn Chí Hiển", "[EMAIL_1]": "an@x.com", "[CUSTOMER_NAME_2]": '山田 "太郎"\\'}


def run(restorer: restore.Restore, chunks) -> bytes:
    out = []
    for chunk in chunks:
        out += restorer(chunk)
    out += restorer(b"")
    assert all(isinstance(c, bytes) and c for c in out), out  # không bao giờ trả chunk rỗng
    return b"".join(out)


def sse(*events) -> bytes:
    return b"".join(f"event: {name}\ndata: {json.dumps(obj, ensure_ascii=False)}\n\n".encode()
                    for name, obj in events)


def parse(raw: bytes) -> list[dict]:
    out = []
    for block in raw.decode().split("\n\n"):
        data = [line[5:].strip() for line in block.split("\n") if line.startswith("data:")]
        if data and data[0] != "[DONE]":
            out.append(json.loads("\n".join(data)))
    return out


def anthropic(texts, kind="text_delta", field="text") -> bytes:
    events = [("message_start", {"type": "message_start", "message": {"content": []}}),
              ("content_block_start", {"type": "content_block_start", "index": 0,
                                       "content_block": {"type": "text", "text": ""}})]
    events += [("content_block_delta", {"type": "content_block_delta", "index": 0,
                                        "delta": {"type": kind, field: t}}) for t in texts]
    events += [("content_block_stop", {"type": "content_block_stop", "index": 0}),
               ("message_stop", {"type": "message_stop"})]
    return sse(*events)


def joined(raw: bytes, field="text") -> str:
    return "".join(e["delta"][field] for e in parse(raw) if e.get("type") == "content_block_delta")


class MappingTest(unittest.TestCase):
    def test_text_and_fragment(self):
        m = restore.Mapping(TABLE)
        self.assertEqual(m.text("Chào [PERSON_NAME_1], mail [EMAIL_1] [ADDRESS_9]"),
                         "Chào Nguyễn Chí Hiển, mail an@x.com [ADDRESS_9]")
        self.assertEqual(m.unknown, 1)
        self.assertEqual(dict(m.restored), {"PERSON_NAME": 1, "EMAIL": 1})
        fragment = '{"to": "[CUSTOMER_NAME_2]"}'
        self.assertEqual(json.loads(m.fragment(fragment)), {"to": TABLE["[CUSTOMER_NAME_2]"]})

    def test_only_exact_form(self):
        """Chưa quyết định dạng model viết khác (backlog): chỉ đổi đúng dạng proxy sinh ra."""
        m = restore.Mapping(TABLE)
        for text in ("[person_name_1]", "PERSON_NAME_1", "[PERSON NAME 1]", "[ PERSON_NAME_1 ]"):
            self.assertEqual(m.text(text), text)

    def test_valid_table(self):
        self.assertEqual(restore.valid_table(TABLE), TABLE)
        for bad in ([], {"PERSON_1": "x"}, {"[A_1]": ""}, {"[A_1]": 1}, {"[a_1]": "x"}):
            self.assertIsNone(restore.valid_table(bad), bad)

    def test_skip_signed_blocks(self):
        m = restore.Mapping(TABLE)
        obj = {"content": [{"type": "thinking", "thinking": "[EMAIL_1]", "signature": "s"},
                           {"type": "text", "text": "[EMAIL_1]"}], "encrypted_content": "[EMAIL_1]"}
        new, changed = m.walk(obj)
        self.assertTrue(changed)
        self.assertEqual(new["content"][0]["thinking"], "[EMAIL_1]")
        self.assertEqual(new["content"][1]["text"], "an@x.com")
        self.assertEqual(new["encrypted_content"], "[EMAIL_1]")


class JsonTest(unittest.TestCase):
    def test_whole_body(self):
        body = json.dumps({"content": [{"type": "text", "text": "Gửi [EMAIL_1] cho [PERSON_NAME_1]"}]}).encode()
        r = restore.Restore(TABLE, "application/json", 1 << 20)
        out = json.loads(run(r, [body[:7], body[7:20], body[20:]]))
        self.assertEqual(out["content"][0]["text"], "Gửi an@x.com cho Nguyễn Chí Hiển")
        self.assertEqual(r.summary()["restored"], {"EMAIL": 1, "PERSON_NAME": 1})

    def test_unchanged_body_is_byte_identical(self):
        body = b'{ "a" : "kh\\u00f4ng c\\u00f3 g\\u00ec" }'
        self.assertEqual(run(restore.Restore(TABLE, "application/json", 1 << 20), [body]), body)

    def test_too_large_passes_through(self):
        body = json.dumps({"text": "[EMAIL_1]" * 50}).encode()
        r = restore.Restore(TABLE, "application/json", 100)
        self.assertEqual(run(r, [body[:60], body[60:]]), body)
        self.assertEqual(r.skipped, "size")

    def test_broken_json_passes_through(self):
        r = restore.Restore(TABLE, "application/json", 1 << 20)
        self.assertEqual(run(r, [b'{"text": "[EMAIL_1]"']), b'{"text": "[EMAIL_1]"')
        self.assertEqual(r.error, "JSONDecodeError")

    def test_other_content_type_untouched(self):
        r = restore.Restore(TABLE, "text/plain", 1 << 20)
        self.assertEqual(run(r, [b"[EMAIL_1]"]), b"[EMAIL_1]")
        self.assertEqual(r.skipped, "content_type")


class SseTest(unittest.TestCase):
    TEXT = "Chào [PERSON_NAME_1], mail [EMAIL_1] hoặc [ADDRESS_9] [x] [ cuối ["

    def test_anthropic_split_at_every_position(self):
        """Placeholder bị cắt ở mọi vị trí giữa hai delta, và mọi vị trí cắt TCP."""
        want = self.TEXT.replace("[PERSON_NAME_1]", "Nguyễn Chí Hiển").replace("[EMAIL_1]", "an@x.com")
        for cut in range(1, len(self.TEXT)):
            raw = anthropic([self.TEXT[:cut], self.TEXT[cut:]])
            for tcp in (1, 7, len(raw)):
                chunks = [raw[i:i + tcp] for i in range(0, len(raw), tcp)]
                out = run(restore.Restore(TABLE, "text/event-stream", 1 << 20), chunks)
                self.assertEqual(joined(out), want, (cut, tcp))
                # không thêm / bớt sự kiện
                self.assertEqual(len(parse(out)), len(parse(raw)), (cut, tcp))

    def test_token_per_delta(self):
        pieces = ["Gửi ", "[", "EMAIL", "_", "1", "]", " nhé"]
        out = run(restore.Restore(TABLE, "text/event-stream", 1 << 20), [anthropic(pieces)])
        self.assertEqual(joined(out), "Gửi an@x.com nhé")

    def test_tool_arguments_escaped(self):
        args = json.dumps({"to": "[CUSTOMER_NAME_2]", "cc": "[EMAIL_1]"})
        for cut in range(1, len(args)):
            raw = anthropic([args[:cut], args[cut:]], "input_json_delta", "partial_json")
            out = run(restore.Restore(TABLE, "text/event-stream", 1 << 20), [raw])
            self.assertEqual(json.loads(joined(out, "partial_json")),
                             {"to": TABLE["[CUSTOMER_NAME_2]"], "cc": "an@x.com"}, cut)

    def test_ping_between_split_keeps_restoring(self):
        raw = sse(("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "text_delta", "text": "a [EMA"}}),
                  ("ping", {"type": "ping"}),
                  ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "text_delta", "text": "IL_1] b"}}),
                  ("content_block_stop", {"type": "content_block_stop", "index": 0}))
        out = run(restore.Restore(TABLE, "text/event-stream", 1 << 20), [raw])
        self.assertEqual(joined(out), "a an@x.com b")

    def test_thinking_untouched(self):
        raw = sse(("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "thinking_delta", "thinking": "[EMAIL_1]"}}),
                  ("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "signature_delta", "signature": "[EMAIL_1]"}}))
        self.assertEqual(run(restore.Restore(TABLE, "text/event-stream", 1 << 20), [raw]), raw)

    def test_openai_chat(self):
        def chunk(delta, finish=None):
            return {"object": "chat.completion.chunk", "choices": [{"index": 0, "delta": delta,
                                                                    "finish_reason": finish}]}
        text = "Hi [PERSON_NAME_1]"
        args = '{"email":"[EMAIL_1]"}'
        for cut in range(1, len(text)):
            body = b"".join(f"data: {json.dumps(c)}\n\n".encode() for c in (
                chunk({"role": "assistant", "content": ""}), chunk({"content": text[:cut]}),
                chunk({"content": text[cut:]}),
                chunk({"tool_calls": [{"index": 0, "function": {"name": "send", "arguments": args[:5]}}]}),
                chunk({"tool_calls": [{"index": 0, "function": {"arguments": args[5:]}}]}),
                chunk({}, "stop"))) + b"data: [DONE]\n\n"
            out = run(restore.Restore(TABLE, "text/event-stream", 1 << 20), [body])
            events = parse(out)
            content = "".join(e["choices"][0]["delta"].get("content", "") for e in events)
            arguments = "".join(c["function"].get("arguments", "") for e in events
                                for c in e["choices"][0]["delta"].get("tool_calls", ()))
            self.assertEqual(content, "Hi Nguyễn Chí Hiển", cut)
            self.assertEqual(json.loads(arguments), {"email": "an@x.com"})
            self.assertTrue(out.endswith(b"data: [DONE]\n\n"))

    def test_openai_responses(self):
        text = "Mail [EMAIL_1]."
        for cut in range(1, len(text)):
            raw = sse(
                ("response.output_text.delta", {"type": "response.output_text.delta", "item_id": "m1",
                                                "content_index": 0, "delta": text[:cut], "sequence_number": 1}),
                ("response.output_text.delta", {"type": "response.output_text.delta", "item_id": "m1",
                                                "content_index": 0, "delta": text[cut:], "sequence_number": 2}),
                ("response.output_text.done", {"type": "response.output_text.done", "item_id": "m1",
                                               "content_index": 0, "text": text, "sequence_number": 3}),
                ("response.completed", {"type": "response.completed", "sequence_number": 4, "response": {
                    "output": [{"type": "reasoning", "encrypted_content": "[EMAIL_1]"},
                               {"type": "message", "content": [{"type": "output_text", "text": text}]}]}}))
            events = parse(run(restore.Restore(TABLE, "text/event-stream", 1 << 20), [raw]))
            self.assertEqual([e["sequence_number"] for e in events], [1, 2, 3, 4])  # không đổi thứ tự / số sự kiện
            self.assertEqual("".join(e["delta"] for e in events[:2]), "Mail an@x.com.", cut)
            self.assertEqual(events[2]["text"], "Mail an@x.com.")
            output = events[3]["response"]["output"]
            self.assertEqual(output[0]["encrypted_content"], "[EMAIL_1]")
            self.assertEqual(output[1]["content"][0]["text"], "Mail an@x.com.")

    def test_crlf_and_untouched_events(self):
        raw = b'event: x\r\nid: 7\r\ndata: {"type":"x","text":"[EMAIL_1]"}\r\n\r\n: keep-alive\r\n\r\n'
        out = run(restore.Restore(TABLE, "text/event-stream", 1 << 20), [raw])
        self.assertEqual(out, b'event: x\r\nid: 7\r\ndata: {"type":"x","text":"an@x.com"}\r\n\r\n: keep-alive\r\n\r\n')

    def test_stream_ends_while_holding(self):
        raw = sse(("content_block_delta", {"type": "content_block_delta", "index": 0,
                                           "delta": {"type": "text_delta", "text": "hết [EMA"}}))
        out = run(restore.Restore(TABLE, "text/event-stream", 1 << 20), [raw])
        self.assertEqual(joined(out), "hết [EMA")

    def test_error_passes_rest_through(self):
        """Lỗi giữa chừng: phần chưa gửi (kể cả sự kiện đang giữ) đi nguyên văn, luồng không đứt."""
        r = restore.Restore(TABLE, "text/event-stream", 1 << 20)
        held = sse(("content_block_delta", {"type": "content_block_delta", "index": 0,
                                            "delta": {"type": "text_delta", "text": "a [EMA"}}))
        self.assertEqual(r(held), [])
        bad = b"event: x\ndata: \xff\xfe\n\n"
        self.assertEqual(b"".join(r(bad)), held + bad)
        self.assertEqual(r.error, "UnicodeDecodeError")
        self.assertEqual(r(b"tail"), [b"tail"])
        self.assertEqual(r(b""), [])


if __name__ == "__main__":
    unittest.main()
