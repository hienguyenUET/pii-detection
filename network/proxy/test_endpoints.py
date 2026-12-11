"""Bảng endpoint (endpoints.py): kiểm tra cấu hình và khớp request."""
import copy
import json
import unittest

from proxy.endpoints import parse_endpoints
from proxy.parsers import error_body, fields_for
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
        self.assertEqual(parsed.host("app.example.com").unknown, "pass")
        self.assertEqual(parsed.host("api.anthropic.com").unknown, "block")  # mặc định
        self.assertIsNone(parsed.host("example.com"))  # *.example.com không gồm chính example.com
        self.assertIsNone(parsed.host("evil-anthropic.com"))

    def test_invalid_configs_are_rejected(self):
        bad = [
            config(hosts=[{"host": "bad host"}]),
            config(hosts=[{"host": "a.com"}, {"host": "A.com"}]),
            config(hosts=[{"host": "a.com", "unknown": "maybe"}]),
            config(endpoints=[{"id": "x", "host": "other.com", "path": "/", "action": "pass"}]),
            config(endpoints=[{"id": "x", "host": "api.anthropic.com", "path": "(", "action": "pass"}]),
            config(endpoints=[{"id": "x", "host": "api.anthropic.com", "path": "/", "action": "mask"}]),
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
    def test_fields_by_path(self):
        self.assertEqual(fields_for("anthropic_messages", "/v1/messages", {}), ("system", "messages"))
        self.assertEqual(fields_for("openai_api", "/v1/chat/completions", {}), ("messages",))
        self.assertEqual(fields_for("openai_api", "/backend-api/codex/responses", {}),
                         ("instructions", "input", "prompt"))
        with self.assertRaises(ValueError):
            fields_for("openai_api", "/v1/embeddings", {})
        with self.assertRaises(ValueError):
            fields_for("không_có", "/", {})

    def test_error_styles(self):
        self.assertEqual(error_body("anthropic", "permission_error", "x")["error"]["type"], "permission_error")
        self.assertIsNone(error_body("openai", "permission_error", "x")["error"]["code"])
        self.assertEqual(error_body("plain", "k", "m"), {"error": {"type": "k", "message": "m"}})


if __name__ == "__main__":
    unittest.main()
