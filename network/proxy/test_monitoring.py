"""Test dữ liệu cho Traces / Monitoring (traces.py: cột mới, bảng metrics, luồng, nâng cấp DB) và blocked_by qua
dạng JSON inspector <-> proxy (inspection.py). traces.db tạm, không đụng log thật.

Chạy từ network/: uv run python -m unittest proxy.test_monitoring
"""
import json
import sqlite3
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest.mock import patch

from proxy import inspection, traces

MARK = "SECRET-BODY-MARK"
NOW = datetime(2026, 12, 11, 10, 30, tzinfo=timezone.utc)

SPANS = [
    {"name": "proxy", "depth": 0, "start_ms": 0, "duration_ms": 120, "status": "ok", "attributes": {"rule": "mask"}},
    {"name": "policy", "depth": 1, "start_ms": 1, "duration_ms": 2, "status": "ok", "attributes": {}},
    {"name": "mask", "depth": 1, "start_ms": 3, "duration_ms": 20, "status": "ok",
     "attributes": {"ner": {"model": "gliner", "texts": 2, "cached": 1}}},
    {"name": "prepare", "depth": 2, "start_ms": 3, "duration_ms": 1, "status": "ok", "attributes": {}},
    {"name": "dictionary", "depth": 2, "start_ms": 4, "duration_ms": 1, "status": "ok", "attributes": {"hits": 1}},
    {"name": "ner", "depth": 2, "start_ms": 5, "duration_ms": 15, "status": "ok", "attributes": {}},
    {"name": "images", "depth": 1, "start_ms": 23, "duration_ms": 50, "status": "ok",
     "attributes": {"models": {"ocr": "pp-ocr"}, "calls": {"ocr": 1}, "masked": 1}},
    {"name": "ocr", "depth": 2, "start_ms": 23, "duration_ms": 30, "status": "ok", "attributes": {}},
    {"name": "regex", "depth": 2, "start_ms": 53, "duration_ms": 1, "status": "ok", "attributes": {"source": "image"}},
]


def finding(label, method, rule, fields, count=1, **extra):
    return {"label": label, "method": method, "rule": rule, "action": "masked", "placeholder": f"[{label}_1]",
            "count": count, "fields": dict.fromkeys(fields), **extra}


TEXT_EMAIL = finding("EMAIL", "regex", "email", ["messages[0].content"], 2)
OCR_PHONE = finding("PHONE", "regex", "phone", ["messages[0].content[1]#ocr"])
NER_NAME = finding("PERSON_NAME", "ner", "gliner", ["messages[0].content"], score=0.9)
RULE_NAME = finding("PERSON_NAME", "regex", "name_vn", ["messages[0].content"])


def trace(rid, action="forwarded", masked=0, findings=(), version=3, blocked_by="", app="claude-code",
          addr="10.1.2.3", ts=NOW, spans=SPANS, duration=120.0):
    return {"entry": {"ts": ts.isoformat(timespec="seconds"), "request_id": rid, "method": "POST",
                      "path": "api.example/v1/messages", "provider": "anthropic", "source": "network",
                      "department": "default", "model": "m1", "action": action,
                      "status": 200 if action == "forwarded" else 403, "endpoint": "ep1", "policy_version": version,
                      "blocked_by": blocked_by, "client_app": app, "client_addr": addr, "reason": "lý do"},
            "duration_ms": duration, "spans": list(spans), "findings": [dict(f) for f in findings],
            "blocked_labels": None, "policy": {"version": version},
            "request": {"headers": [["user-agent", "claude-cli/1"]], "body": MARK},
            "response": None, "usage": {"input": 10, "output": 5, "cache_read": None, "cache_write": None}}


class Base(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.db = Path(tmp.name) / "traces.db"

    def record(self, *items):
        for item in items:
            traces.record(item, self.db)

    def metrics(self):
        with sqlite3.connect(self.db) as con:
            con.row_factory = sqlite3.Row
            return con.execute("SELECT * FROM metrics").fetchall()


class ServiceTest(unittest.TestCase):
    def test_service_of_a_finding(self):
        self.assertEqual(traces.service_of(TEXT_EMAIL), "regex")
        self.assertEqual(traces.service_of(RULE_NAME), "names")
        self.assertEqual(traces.service_of(NER_NAME), "ner")
        self.assertEqual(traces.service_of(OCR_PHONE), "ocr")
        both = finding("EMAIL", "regex", "email", ["messages[0].content", "messages[1].content[0]#vlm"])
        self.assertEqual(traces.service_of(both), "regex")  # có trong chữ của body: theo lớp detector
        self.assertEqual(traces.services_of([both, OCR_PHONE]), {"regex", "vlm", "ocr"})

    def test_result_of(self):
        self.assertEqual([traces.result_of(a, m) for a, m in (("forwarded", 0), ("forwarded", 2), ("rejected", 0),
                                                               ("cancelled", 0), ("upstream_error", 1))],
                         ["passed", "filtered", "blocked", "failed", "failed"])

    def test_old_traces_get_a_guessed_blocked_by(self):
        self.assertEqual(traces.guess_blocked_by("rejected", ",CREDIT_CARD,", ""), "label")
        self.assertEqual(traces.guess_blocked_by("rejected", "", "Endpoint POST /x trên h chưa được cấu hình"),
                         "endpoint")
        self.assertEqual(traces.guess_blocked_by("rejected", "", "Không kiểm tra được dữ liệu"), "inspector_error")
        self.assertEqual(traces.guess_blocked_by("forwarded", "", ""), "")


class RecordTest(Base):
    def test_new_columns_and_one_metric_row_per_key(self):
        self.record(trace("a00000000001", masked=4, findings=[TEXT_EMAIL, OCR_PHONE, NER_NAME]),
                    trace("a00000000002", masked=4, findings=[TEXT_EMAIL]))
        rows = traces.search({}, self.db)["traces"]
        self.assertEqual(rows[-1]["services"], ["ner", "ocr", "regex"])
        self.assertEqual((rows[0]["client_app"], rows[0]["client_addr"], rows[0]["policy_version"]),
                         ("claude-code", "10.1.2.3", 3))
        self.assertEqual(rows[0]["result"], "filtered")
        metrics = self.metrics()
        self.assertEqual(len(metrics), 1)  # cùng giờ, version, endpoint, kết quả, ứng dụng, model
        self.assertEqual((metrics[0]["requests"], metrics[0]["masked"], metrics[0]["hour"]),
                         (2, 6, "2026-12-11T10:00:00+00:00"))  # masked đếm từ findings: 4 + 2
        data = json.loads(metrics[0]["data"])
        self.assertEqual(data["services"], {"regex": 4, "ocr": 1, "ner": 1})
        self.assertEqual(data["latency"]["total"]["n"], 2)

    def test_metrics_have_no_body_placeholder_or_address(self):
        self.record(trace("a00000000001", masked=1, findings=[TEXT_EMAIL]))
        raw = json.dumps([dict(r) for r in self.metrics()], ensure_ascii=False)
        for secret in (MARK, "[EMAIL_1]", "10.1.2.3", "lý do"):
            self.assertNotIn(secret, raw)

    def test_metrics_outlive_the_trace_limit(self):
        with patch.object(traces, "KEEP", 1):
            self.record(*(trace(f"a0000000000{i}") for i in range(3)))
        with sqlite3.connect(self.db) as con:
            self.assertEqual(con.execute("SELECT COUNT(*) FROM traces").fetchone()[0], 1)
        self.assertEqual(sum(r["requests"] for r in self.metrics()), 3)

    def test_filters_by_result_service_app_version_and_blocked_by(self):
        self.record(trace("a00000000001", masked=1, findings=[OCR_PHONE]),
                    trace("a00000000002", "rejected", findings=[TEXT_EMAIL], version=4, blocked_by="label",
                          app="codex"),
                    trace("a00000000003"))
        ids = lambda **params: [r["id"] for r in traces.search(params, self.db)["traces"]]  # noqa: E731
        self.assertEqual(ids(result="blocked"), ["a00000000002"])
        self.assertEqual(ids(result="filtered"), ["a00000000001"])
        self.assertEqual(ids(result="passed"), ["a00000000003"])
        self.assertEqual(ids(service="ocr"), ["a00000000001"])
        self.assertEqual(ids(app="codex", version="4", blocked_by="label"), ["a00000000002"])
        self.assertEqual(ids(client="10.1.2.3", result="passed"), ["a00000000003"])
        self.assertEqual(ids(q="10.1.2.3", result="passed"), ["a00000000003"])
        self.assertEqual(ids(q="10.1.2.3"), ids())  # admin tìm được theo IP
        self.assertEqual(traces.search({"q": "10.1.2.3"}, self.db, full=False)["traces"], [])  # viewer: không tìm IP
        facets = traces.search({}, self.db)["facets"]
        self.assertEqual((facets["versions"], facets["apps"]), ([4, 3], ["claude-code", "codex"]))
        with self.assertRaises(ValueError):
            traces.search({"result": "x"}, self.db)


class FlowTest(Base):
    def flow(self, item):
        self.record(item)
        return traces.get(item["entry"]["request_id"], self.db)["flow"]

    def states(self, flow):
        return {n["id"]: n["state"] for n in flow["nodes"] if n["state"] != "skip"}

    def test_filtered_request_runs_the_text_layers_images_and_provider(self):
        flow = self.flow(trace("a00000000001", masked=4, findings=[TEXT_EMAIL, OCR_PHONE]))
        self.assertEqual(self.states(flow), {"client": "ok", "proxy": "ok", "inspector": "ok", "endpoint": "ok",
                                             "dictionary": "ok", "ner": "ok", "ocr": "ok", "image_detect": "ok",
                                             "provider": "ok", "result": "ok"})
        ocr = next(n for n in flow["nodes"] if n["id"] == "ocr")
        self.assertEqual((ocr["ms"], ocr["hits"]), (30, 1))
        self.assertIsNone(flow["blocked_at"])

    def test_blocked_node_follows_blocked_by(self):
        card = finding("CREDIT_CARD", "regex", "card", ["messages[0].content[1]#vlm"], blocked=True)
        cases = [(trace("a00000000001", "rejected", findings=[card], blocked_by="label"), "vlm"),
                 (trace("a00000000002", "rejected", blocked_by="endpoint", spans=SPANS[:2]), "endpoint"),
                 (trace("a00000000003", "rejected", blocked_by="ner_error", spans=SPANS[:3]), "ner"),
                 (trace("a00000000004", "rejected", blocked_by="inspector_error", spans=SPANS[:1]), "inspector"),
                 (trace("a00000000005", "rejected", blocked_by="format", spans=SPANS[:1]), "proxy")]
        for item, node in cases:
            with self.subTest(node=node):
                flow = self.flow(item)
                self.assertEqual(flow["blocked_at"], node)
                self.assertEqual(self.states(flow)[node], "error")
                self.assertNotIn("provider", self.states(flow))

    def test_findings_in_detail_carry_their_service(self):
        self.record(trace("a00000000001", masked=2, findings=[RULE_NAME, OCR_PHONE]))
        found = traces.get("a00000000001", self.db)["findings"]
        self.assertEqual([(f["service"], f["sources"]) for f in found], [("names", ["text"]), ("ocr", ["ocr"])])


class MonitoringTest(Base):
    def setUp(self):
        super().setUp()
        self.record(trace("a00000000001", masked=4, findings=[TEXT_EMAIL, OCR_PHONE], duration=100),
                    trace("a00000000002", masked=1, findings=[NER_NAME], duration=300),
                    trace("a00000000003", "rejected", findings=[TEXT_EMAIL], version=4, blocked_by="label",
                          duration=50, ts=NOW - timedelta(hours=3)),
                    trace("a00000000004", ts=NOW - timedelta(days=10)))

    def test_overview_counts_results_services_latency_and_flow(self):
        data = traces.monitoring({"range": "7d"}, self.db, now=NOW)
        overview = data["overview"]
        self.assertEqual(overview["results"], {"passed": 0, "filtered": 2, "blocked": 1, "failed": 0})
        self.assertEqual(overview["blocked_by"], {"label": 1})
        self.assertEqual(overview["services"]["ocr"], 1)
        self.assertEqual(overview["latency"]["total"]["min"], 50)
        self.assertEqual(overview["latency"]["total"]["max"], 300)
        self.assertEqual(overview["edges"]["rule:mask|by:label"], 1)
        self.assertEqual((overview["nodes"]["node:ocr"], overview["nodes"]["blocked:regex"]), (3, 1))  # cả 3 request có span OCR
        self.assertEqual(overview["models"]["ner"], {"gliner": 3})
        self.assertEqual(sum(b["filtered"] for b in data["timeline"]["buckets"]), 2)
        self.assertIn(data["timeline"]["bucket_seconds"], traces.BUCKETS)
        self.assertEqual(max(b["p95_total"] or 0 for b in data["timeline"]["buckets"]), 300)
        self.assertEqual([(v["version"], v["requests"]) for v in data["versions"]], [(4, 1), (3, 2)])
        everything = traces.monitoring({"range": "all"}, self.db, now=NOW)
        self.assertEqual(everything["overview"]["totals"]["requests"], 4)

    def test_filter_by_version_keeps_the_version_table_whole(self):
        data = traces.monitoring({"range": "7d", "version": "4"}, self.db, now=NOW)
        self.assertEqual(data["overview"]["totals"]["requests"], 1)
        self.assertEqual(len(data["versions"]), 2)
        self.assertEqual(data["facets"]["versions"], [4, 3])

    def test_compare_versions(self):
        data = traces.compare([3, 4], {"range": "7d"}, self.db, now=NOW)
        self.assertEqual([(v["version"], v["totals"]["requests"]) for v in data["versions"]], [(3, 2), (4, 1)])
        with self.assertRaises(ValueError):
            traces.compare([1, 2, 3, 4, 5], {}, self.db, now=NOW)

    def test_percentile_stays_within_seen_values(self):
        hist = [0] * len(traces.LATENCY_BOUNDS)
        hist[traces.bucket_of(120)] = 3
        self.assertEqual(traces.percentile(hist, .5, 120, 120), 120)
        self.assertIsNone(traces.percentile([0] * 3, .5))


class MigrationTest(Base):
    V4_COLUMNS = ("id, ts, method, path, provider, source, action, status, reason, duration_ms, endpoint, masked, "
                  "allowed, blocked, methods, labels, detail")

    def test_v4_database_is_upgraded_and_metrics_are_filled(self):
        con = sqlite3.connect(self.db)
        con.execute("""CREATE TABLE traces (seq INTEGER PRIMARY KEY AUTOINCREMENT, id TEXT NOT NULL UNIQUE,
            ts TEXT NOT NULL, method TEXT, path TEXT, provider TEXT, source TEXT, username TEXT, device_id TEXT,
            user TEXT, department TEXT, model TEXT, conversation_id TEXT, action TEXT, status INTEGER, reason TEXT,
            duration_ms REAL, endpoint TEXT, masked INTEGER NOT NULL DEFAULT 0, allowed INTEGER NOT NULL DEFAULT 0,
            blocked TEXT NOT NULL DEFAULT '', methods TEXT NOT NULL DEFAULT '', labels TEXT NOT NULL DEFAULT '',
            preview TEXT NOT NULL DEFAULT '', input_tokens INTEGER, output_tokens INTEGER, cache_read_tokens INTEGER,
            cache_write_tokens INTEGER, detections TEXT NOT NULL DEFAULT '{}', detail TEXT NOT NULL)""")
        detail = {"spans": SPANS, "findings": [TEXT_EMAIL], "policy": {"version": 2},
                  "request": {"headers": [["User-Agent", "codex_cli_rs/0.5"]], "body": MARK}}
        con.execute(f"INSERT INTO traces ({self.V4_COLUMNS}) VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                    ("b00000000001", NOW.isoformat(), "POST", "h/v1/messages", "anthropic", "network", "rejected",
                     403, "Endpoint POST /v1/x trên h chưa được cấu hình", 10.0, "ep1", 0, 0, "", "", "",
                     json.dumps(detail)))
        con.execute("PRAGMA user_version = 4")
        con.commit()
        con.close()
        traces.connect(self.db).close()  # proxy mở DB: nâng cấp
        row = traces.search({}, self.db)["traces"][0]
        self.assertEqual((row["policy_version"], row["blocked_by"], row["client_app"], row["client_addr"]),
                         (2, "endpoint", "codex", ""))
        self.assertEqual(row["services"], ["regex"])
        self.assertEqual([(m["policy_version"], m["result"], m["requests"]) for m in self.metrics()],
                         [(2, "blocked", 1)])
        traces.connect(self.db).close()  # mở lại: không cộng metrics lần nữa
        self.assertEqual(sum(m["requests"] for m in self.metrics()), 1)


class WireTest(unittest.TestCase):
    def wire(self, **changes):
        decision = inspection.Decision("block", status=403, kind="permission_error", reason="x", blocked_by="label")
        decision.ctx = {"request_id": "abc"}
        return {**inspection.to_wire(decision), **changes}

    def test_blocked_by_goes_over_the_wire(self):
        self.assertEqual(inspection.from_wire(self.wire(), "abc", 0.0, True).blocked_by, "label")
        self.assertEqual(inspection.from_wire(self.wire(blocked_by=None), "abc", 0.0, True).blocked_by,
                         "proxy_error")  # inspector cũ không gửi: vẫn chặn
        with self.assertRaises(ValueError):
            inspection.from_wire(self.wire(blocked_by="đoán"), "abc", 0.0, True)

    def test_blocked_by_lists_match(self):
        self.assertEqual(inspection.BLOCKED_BY, traces.BLOCKED_BY)

    def test_client_app_from_user_agent(self):
        cases = {"claude-cli/2.0.1 (external, cli)": "claude-code", "codex_cli_rs/0.40": "codex",
                 "Mozilla/5.0 (Macintosh) Safari/605": "browser", "curl/8.4": "curl", "Lạ/1": "other", "": ""}
        for agent, app in cases.items():
            with self.subTest(agent=agent):
                self.assertEqual(inspection.client_app(agent), app)


if __name__ == "__main__":
    unittest.main()
