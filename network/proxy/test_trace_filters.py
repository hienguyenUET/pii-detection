"""Bộ lọc, sắp xếp, tìm nội dung và facets của traces.activity (docs/design/2026-12-12-trace-filters-capture.md).
Chỉ dùng traces.db tạm."""
import json
import sqlite3
import tempfile
import unittest
from pathlib import Path

from proxy import traces


def trace(request_id: str, minute: int, **entry) -> dict:
    findings = entry.pop("findings", [])
    usage = entry.pop("usage", {"input": None, "output": None, "cache_read": None, "cache_write": None})
    duration = entry.pop("duration_ms", 10.0)
    body = entry.pop("body", "{}")
    base = {"ts": f"2026-12-10T08:{minute:02d}:00+00:00", "request_id": request_id, "method": "POST",
            "path": "api.anthropic.com/v1/messages", "model": "claude-a", "action": "forwarded", "status": 200,
            "endpoint": "messages", "policy_version": 1, "client_app": "claude-code", "client_addr": "10.0.0.1"}
    return {"entry": {**base, **entry}, "duration_ms": duration, "spans": [], "findings": findings,
            "blocked_labels": None, "policy": {"version": 1}, "unscanned_files": 0, "preview": f"hỏi {request_id}",
            "request": {"method": "POST", "headers": [], "body": body, "body_truncated": False, "body_note": None},
            "response": None, "usage": usage}


def usage(total_in: int, total_out: int) -> dict:
    return {"input": total_in, "output": total_out, "cache_read": None, "cache_write": None}


EMAIL = [{"label": "EMAIL", "method": "regex", "rule": "email", "action": "masked", "placeholder": "[EMAIL_1]",
          "count": 1, "fields": ["messages[0].content"]}]


class ActivityFilterTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "traces.db"
        rows = [
            trace("a" * 12, 1, duration_ms=50.0, usage=usage(100, 20), findings=EMAIL,
                  body='{"messages": [{"content": "gửi [EMAIL_1] mã-đơn-XYZ"}]}', conversation_id="conv-1"),
            trace("b" * 12, 2, duration_ms=900.0, usage=usage(10, 5), model="gpt-b", client_app="codex",
                  path="api.openai.com/v1/chat/completions", capture="reverse"),
            trace("c" * 12, 3, duration_ms=300.0, action="rejected", status=403, blocked_by="endpoint",
                  path="api.anthropic.com/v1/messages/count_tokens", method="post"),
            trace("d" * 12, 4, duration_ms=5.0, status=502, action="upstream_error", method="GET",
                  path="chatgpt.com/backend-api/me"),
        ]
        for row in rows:
            traces.record(row, self.db)
        traces.record_hosts([{"kind": "http", "host": "plain.example", "port": 80, "method": "GET",
                              "path": "/v1/items/{id}", "client_addr": "10.0.0.2", "client_app": "curl", "count": 3,
                              "first_seen": "2026-12-10T08:00:00+00:00", "last_seen": "2026-12-10T08:05:00+00:00"}],
                            self.db,
                            [{"ts": "2026-12-10T08:06:00+00:00", "host": "plain.example", "port": 80, "method": "GET",
                              "path": "/v1/items/{id}", "client_addr": "10.0.0.2", "client_app": "curl"}])

    def keys(self, full=True, **params):
        return [r["key"] for r in traces.activity({"range": "all", **params}, self.db, full=full)["rows"]]

    def test_host_method_path_app_filters(self):
        self.assertEqual(self.keys(host="api.anthropic.com"), ["c" * 12, "a" * 12])
        self.assertEqual(self.keys(host="API.openai.com,chatgpt.com"), ["d" * 12, "b" * 12])
        self.assertEqual(self.keys(host="plain.example"), [])  # traffic không giải mã không vào Traces
        self.assertEqual(self.keys(path="/v1/messages"), ["c" * 12, "a" * 12])  # tiền tố
        self.assertEqual(self.keys(path="/v1/messages", path_match="exact"), ["a" * 12])
        self.assertEqual(self.keys(method="get"), ["d" * 12])
        self.assertEqual(self.keys(app="codex"), ["b" * 12])
        self.assertEqual(len(self.keys(app="codex,claude-code")), 4)

    def test_trace_only_filters(self):
        self.assertEqual(self.keys(model="gpt-b"), ["b" * 12])
        self.assertEqual(self.keys(status="5xx"), ["d" * 12])
        self.assertEqual(self.keys(status="403,200"), ["c" * 12, "b" * 12, "a" * 12])
        self.assertEqual(self.keys(min_ms="300"), ["c" * 12, "b" * 12])
        self.assertEqual(self.keys(min_tokens="50"), ["a" * 12])
        self.assertEqual(self.keys(label="EMAIL"), ["a" * 12])
        self.assertEqual(self.keys(service="regex"), ["a" * 12])
        self.assertEqual(self.keys(blocked_by="endpoint"), ["c" * 12])
        self.assertEqual(self.keys(capture="reverse"), ["b" * 12])
        self.assertEqual(self.keys(capture="forward"), ["d" * 12, "c" * 12, "a" * 12])
        self.assertEqual(self.keys(conversation="conv-1"), ["a" * 12])
        row = traces.activity({"range": "all", "model": "gpt-b"}, self.db)["rows"][0]
        self.assertEqual((row["model"], row["capture"]), ("gpt-b", "reverse"))

    def test_sort_by_duration_and_tokens_pages_with_cursor(self):
        self.assertEqual(self.keys(sort="duration"), ["b" * 12, "c" * 12, "a" * 12, "d" * 12])
        self.assertEqual(self.keys(sort="tokens")[:2], ["a" * 12, "b" * 12])  # không có usage xếp cuối
        seen, cursor = [], None
        while True:
            page = traces.activity({"range": "all", "sort": "duration", "limit": 1,
                                    **({"cursor": cursor} if cursor else {})}, self.db)
            seen += [r["key"] for r in page["rows"]]
            if not (cursor := page["next"]):
                break
        self.assertEqual(seen, ["b" * 12, "c" * 12, "a" * 12, "d" * 12])
        time_cursor = traces.activity({"range": "all", "limit": 1}, self.db)["next"]
        with self.assertRaises(ValueError):  # cursor của cách sắp khác
            traces.activity({"range": "all", "sort": "duration", "cursor": time_cursor}, self.db)

    def test_content_search_is_admin_only(self):
        self.assertEqual(self.keys(q="XYZ"), [])
        self.assertEqual(self.keys(q="XYZ", content="1"), ["a" * 12])
        with self.assertRaises(ValueError):
            traces.activity({"range": "all", "q": "XYZ", "content": "1"}, self.db, full=False)

    def test_bad_params_raise(self):
        for params in ({"status": "abc"}, {"service": "x"}, {"capture": "side"}, {"min_ms": "-1"},
                       {"min_tokens": "nan"}, {"path": "v1"}, {"path_match": "regex"}, {"sort": "name"},
                       {"method": "GE T"}, {"host": ",".join(f"h{i}" for i in range(21))}, {"content": "yes"},
                       {"blocked_by": "nope"}):
            with self.assertRaises(ValueError, msg=params):
                traces.activity({"range": "all", **params}, self.db)

    def test_values_are_parameters_not_sql(self):
        self.assertEqual(self.keys(host="x' OR '1'='1"), [])
        self.assertEqual(self.keys(label="%"), [])  # ký tự LIKE được escape
        self.assertEqual(self.keys(path="/%"), [])

    def test_facets_have_counts_and_no_addresses(self):
        facets = traces.activity_facets({"range": "all"}, self.db)
        self.assertNotIn("plain.example", dict(map(tuple, facets["host"])))  # chỉ từ trace
        self.assertEqual(dict(map(tuple, facets["host"]))["api.anthropic.com"], 2)
        self.assertEqual(dict(map(tuple, facets["model"])), {"claude-a": 3, "gpt-b": 1})
        self.assertEqual(dict(map(tuple, facets["capture"])), {"forward": 3, "reverse": 1})
        self.assertIn(["EMAIL", 1], facets["label"])
        dump = json.dumps(facets)
        self.assertNotIn("10.0.0", dump)
        self.assertNotIn("XYZ", dump)
        empty = traces.activity_facets({"range": "all"}, self.db.parent / "khong-co.db")
        self.assertEqual(empty["host"], [])
        self.assertFalse((self.db.parent / "khong-co.db").exists())

    def test_seen_list_and_clear_include_per_request_rows(self):
        seen = traces.hosts(self.db)
        self.assertEqual([(r["host"], r["count"]) for r in seen], [("plain.example", 4)])
        self.assertTrue(all("client_addr" not in r for r in traces.hosts(self.db, full=False)))
        self.assertEqual(traces.clear_hosts(self.db), 2)
        with sqlite3.connect(self.db) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM http_seen").fetchone()[0], 0)

    def test_old_database_gets_capture_column(self):
        old = self.db.parent / "old.db"
        with sqlite3.connect(old) as con:
            con.execute(traces.SCHEMA.replace("    capture     TEXT NOT NULL DEFAULT '',   -- forward / reverse "
                                              "('' = trace trước VERSION 7, là forward)\n", ""))
            con.execute("PRAGMA user_version = 6")
        traces.connect(old).close()
        with sqlite3.connect(old) as con:
            columns = {row[1] for row in con.execute("PRAGMA table_info(traces)")}
            tables = {row[0] for row in con.execute("SELECT name FROM sqlite_master WHERE type = 'table'")}
        self.assertIn("capture", columns)
        self.assertIn("http_seen", tables)


if __name__ == "__main__":
    unittest.main()
