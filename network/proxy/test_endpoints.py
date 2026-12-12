"""Bảng endpoint (endpoints.py): kiểm tra cấu hình và khớp request."""
import copy
import json
import unittest
from types import SimpleNamespace
from unittest.mock import patch

from proxy import pipeline
from proxy.endpoints import parse_endpoints
from proxy.parsers import error_body, error_style, text_fields
from proxy.rules_loader import RULES_DIR

BASE = {
    "hosts": [{"host": "api.anthropic.com"}, {"host": "*.example.com", "unknown": "pass"}],
    "endpoints": [
        {"id": "msg", "host": "api.anthropic.com", "method": "POST", "path": "/v1/messages", "action": "mask",
         "parser": "anthropic_messages"},
        {"id": "off", "host": "api.anthropic.com", "method": "POST", "path": "/v1/.*", "action": "pass",
         "enabled": False},
        {"id": "any", "host": "api.anthropic.com", "method": "*", "path": "/v1/.*", "action": "block"},
        {"id": "web", "host": "app.example.com", "method": "POST", "path": "/api/send", "action": "pass"},
    ],
}


def config(**changes):
    data = copy.deepcopy(BASE)
    data.update(changes)
    return data


class EndpointsTest(unittest.TestCase):
    def test_shipped_file_is_valid(self):
        parsed = parse_endpoints(json.loads((RULES_DIR / "endpoints.json").read_text(encoding="utf-8")))
        self.assertTrue(parsed.host("api.anthropic.com"))
        self.assertEqual(parsed.match("api.anthropic.com", "POST", "/v1/messages").action, "mask")

    def test_first_enabled_match_wins_and_query_is_ignored(self):
        parsed = parse_endpoints(BASE)
        self.assertEqual(parsed.match("API.anthropic.com", "post", "/v1/messages?beta=true").id, "msg")
        self.assertEqual(parsed.match("api.anthropic.com", "GET", "/v1/messages").id, "any")  # "off" bị tắt
        self.assertIsNone(parsed.match("api.anthropic.com", "POST", "/v1"))  # path phải khớp toàn bộ
        self.assertIsNone(parsed.match("example.com", "POST", "/api/send"))

    def test_hosts_and_wildcards(self):
        parsed = parse_endpoints(BASE)
        self.assertEqual(parsed.host("app.example.com").host, "*.example.com")
        self.assertEqual(parsed.host("api.anthropic.com").host, "api.anthropic.com")
        # "unknown": "pass" cũ được đọc rồi bỏ qua; host không ghi action thì cho qua.
        self.assertEqual(parsed.host("app.example.com")[1:3], ("pass", None))
        self.assertIsNone(parsed.host("example.com"))  # *.example.com không gồm chính example.com
        self.assertIsNone(parsed.host("evil-anthropic.com"))

    def test_sub_endpoint_wins_over_host_action(self):
        # Host (endpoint cha) chặn, sub-endpoint cho qua: request khớp sub-endpoint vẫn được cho qua.
        parsed = parse_endpoints(config(
            hosts=[{"host": "blocked.example", "action": "block"},
                   {"host": "masked.example", "action": "mask", "parser": "anthropic_messages"},
                   {"host": "open.example"}],
            endpoints=[{"id": "ok", "host": "blocked.example", "method": "POST", "path": "/allowed/.*",
                        "action": "pass"},
                       {"id": "no", "host": "open.example", "path": "/secret", "action": "block"}]))
        self.assertEqual(parsed.match("blocked.example", "POST", "/allowed/x").id, "ok")
        host_rule = parsed.match("blocked.example", "GET", "/other")
        self.assertEqual((host_rule.action, host_rule.sub, host_rule.id), ("block", False, "blocked.example"))
        self.assertEqual(parsed.match("blocked.example", "GET", "/allowed/x").action, "block")  # sai method
        masked = parsed.match("masked.example", "POST", "/v1/messages")
        self.assertEqual((masked.action, masked.parser, masked.sub), ("mask", "anthropic_messages", False))
        self.assertIsNone(parsed.match("open.example", "POST", "/v1/x"))  # host cho qua (mặc định)
        self.assertEqual(parsed.match("open.example", "GET", "/secret").id, "no")

    def test_mask_needs_no_parser(self):
        parsed = parse_endpoints(config(hosts=[{"host": "web.example", "action": "mask"}],
                                        endpoints=[{"id": "x", "host": "web.example", "path": "/", "action": "mask"}]))
        self.assertEqual((parsed.match("web.example", "POST", "/").parser,
                          parsed.match("web.example", "POST", "/other").action), (None, "mask"))

    def test_restore_only_for_mask(self):
        parsed = parse_endpoints(config(
            hosts=[{"host": "web.example", "action": "mask", "restore": True}, {"host": "p.example", "restore": True}],
            endpoints=[{"id": "x", "host": "web.example", "path": "/x", "action": "mask", "restore": True},
                       {"id": "y", "host": "web.example", "path": "/y", "action": "pass", "restore": True},
                       {"id": "z", "host": "web.example", "path": "/z", "action": "mask"}]))
        self.assertEqual([parsed.match("web.example", "POST", path).restore for path in ("/x", "/z", "/other")],
                         [True, False, True])  # /other: theo host
        self.assertFalse(parsed.match("web.example", "POST", "/y").restore)  # pass: giữ khoá, không có tác dụng
        self.assertFalse(parsed.host("p.example").restore)
        with self.assertRaises(ValueError):
            parse_endpoints(config(hosts=[{"host": "a.com", "action": "mask", "restore": "yes"}]))

    def test_invalid_configs_are_rejected(self):
        bad = [
            config(hosts=[{"host": "bad host"}]),
            config(hosts=[{"host": "a.com"}, {"host": "A.com"}]),
            config(hosts=[{"host": "a.com", "unknown": "maybe"}]),
            config(hosts=[{"host": "a.com", "action": "pass", "parser": "anthropic_messages"}]),
            config(hosts=[{"host": "a.com", "action": "maybe"}]),
            config(endpoints=[{"id": "x", "host": "other.com", "path": "/", "action": "pass"}]),
            config(endpoints=[{"id": "x", "host": "api.anthropic.com", "path": "(", "action": "pass"}]),
            config(endpoints=[{"id": "x", "host": "api.anthropic.com", "path": "/", "action": "mask",
                               "parser": "không_có"}]),
            config(endpoints=[{"id": "x", "host": "api.anthropic.com", "path": "/", "action": "pass",
                               "parser": "anthropic_messages"}]),
            config(endpoints=[{"id": "x", "host": "api.anthropic.com", "path": "/", "action": "pass"},
                              {"id": "x", "host": "api.anthropic.com", "path": "/", "action": "pass"}]),
            config(endpoints=[{"id": "x", "host": "api.anthropic.com", "path": "/", "action": "pass",
                               "method": "TRACE"}]),
            config(endpoints=[{"id": "x", "host": "api.anthropic.com", "path": "/", "action": "pass", "lạ": 1}]),
            config(extra=[]),
        ]
        for data in bad:
            with self.subTest(data=data), self.assertRaises(ValueError):
                parse_endpoints(data)


class ParsersTest(unittest.TestCase):
    def test_text_fields_skip_request_config(self):
        # Không còn parser: quét mọi khoá top-level trừ cấu hình request và khoá *_id.
        anthropic = {"model": "x", "max_tokens": 1, "system": "s", "messages": [], "tools": [], "metadata": {},
                     "thinking": {}, "stream": True}
        self.assertEqual(text_fields(anthropic), ("system", "messages"))
        responses = {"model": "x", "instructions": "i", "input": [], "prompt_cache_key": "k", "store": False,
                     "include": [], "reasoning": {}, "text": {}}
        self.assertEqual(text_fields(responses), ("instructions", "input"))
        web = {"action": "next", "messages": [], "conversation_id": "c", "parent_message_id": "p",
               "websocketRequestId": "w", "prompt_text": "Nguyễn Văn An"}
        self.assertEqual(text_fields(web), ("action", "messages", "prompt_text"))

    def test_error_styles(self):
        self.assertEqual(error_style("openai_api", "api.anthropic.com"), "openai")  # parser cũ thắng host
        self.assertEqual(error_style(None, "api.anthropic.com"), "anthropic")
        self.assertEqual(error_style(None, "claude.ai"), "anthropic")
        self.assertEqual(error_style(None, "chatgpt.com"), "openai")
        self.assertEqual(error_style(None, "evil-openai.com"), "plain")
        self.assertEqual(error_body("anthropic", "permission_error", "x")["error"]["type"], "permission_error")
        self.assertIsNone(error_body("openai", "permission_error", "x")["error"]["code"])
        self.assertEqual(error_body("plain", "k", "m"), {"error": {"type": "k", "message": "m"}})


class IndependentActionsTest(unittest.TestCase):
    """Hành động của endpoint cha và sub-endpoint độc lập: cha chặn thì sub-endpoint cho qua vẫn qua, và ngược lại."""

    def decide(self, table: dict, host: str, method: str, path: str):
        snapshot = SimpleNamespace(version=1, sha256="ab" * 32, endpoints=parse_endpoints(table),
                                   endpoints_revision=1)
        with patch.object(pipeline, "DETECTOR", SimpleNamespace(snapshot=lambda: snapshot)):
            return pipeline.inspect(host, method, path, {}, b'{"x": "y"}')

    def test_parent_block_child_pass(self):
        table = {"hosts": [{"host": "ai.example", "action": "block"}], "endpoints": [
            {"id": "ok", "host": "ai.example", "method": "POST", "path": "/allowed", "action": "pass"}]}
        child = self.decide(table, "ai.example", "POST", "/allowed")
        self.assertEqual((child.action, child.endpoint, child.rule_action), ("forward", "ok", "pass"))
        parent = self.decide(table, "ai.example", "POST", "/other")
        self.assertEqual((parent.action, parent.blocked_by), ("block", "endpoint"))

    def test_parent_pass_child_block(self):
        table = {"hosts": [{"host": "ai.example"}], "endpoints": [
            {"id": "no", "host": "ai.example", "method": "*", "path": "/secret/.*", "action": "block"}]}
        child = self.decide(table, "ai.example", "GET", "/secret/x")
        self.assertEqual((child.action, child.endpoint, child.blocked_by), ("block", "no", "endpoint"))
        self.assertEqual(self.decide(table, "ai.example", "POST", "/public").action, "forward")


if __name__ == "__main__":
    unittest.main()
