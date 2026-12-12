"""Test dữ liệu cho Traces / Monitoring (traces.py: cột mới, bảng metrics, luồng, nâng cấp DB) và blocked_by qua
dạng JSON inspector <-> proxy (inspection.py). traces.db tạm, không đụng log thật.

Chạy từ network/: uv run python -m unittest proxy.test_monitoring
"""
import base64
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
                         ["passed", "filtered", "blocked", "cancelled", "error"])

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
        self.assertEqual(overview["results"], {"passed": 0, "filtered": 2, "blocked": 1, "error": 0, "cancelled": 0})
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
        everything = traces.monitoring({"range": "all"}, self.db, now=NOW)
        self.assertEqual(everything["overview"]["totals"]["requests"], 4)

    def test_monitoring_ignores_obsolete_version_filter(self):
        data = traces.monitoring({"range": "7d", "version": "4"}, self.db, now=NOW)
        self.assertEqual(data["overview"]["totals"]["requests"], 3)
        self.assertNotIn("versions", data)
        self.assertNotIn("versions", data["facets"])

    def test_outcomes_by_source_and_upstream_errors(self):
        sent = trace("e00000000001", app="curl")
        sent["entry"]["status"] = 503
        self.record(sent, trace("e00000000002", "upstream_error", app="curl"),
                    trace("e00000000003", "cancelled", blocked_by="endpoint", app="curl"))
        data = traces.monitoring({}, self.db, now=NOW)
        overview = data["overview"]
        self.assertEqual(overview["results"], {"passed": 1, "filtered": 2, "blocked": 1, "error": 1, "cancelled": 1})
        self.assertEqual(overview["failures"], {"upstream_error": 1, "cancelled": 1})
        self.assertEqual(overview["passed_scanned"], 1)
        self.assertEqual(overview["blocked_by"], {"label": 1})
        self.assertEqual(overview["http"], {"2xx": 2, "5xx": 1})
        self.assertEqual(data["groups"]["endpoint"][0]["results"], overview["results"])
        self.assertEqual(data["groups"]["model"][0]["requests"], 6)
        filtered = traces.monitoring({"app": "curl"}, self.db, now=NOW)
        self.assertEqual(filtered["groups"]["app"][0],
                         {"name": "curl", "requests": 3, "results": {"passed": 1, "error": 1, "cancelled": 1}})
        self.assertEqual(sum(b["error"] + b["cancelled"] for b in data["timeline"]["buckets"]), 2)

    def test_unknown_version_opens_the_same_traces(self):
        self.record(trace("e00000000001", "rejected", blocked_by="inspector_error", version=None,
                          ts=NOW - timedelta(seconds=1)))
        params = {"version": "0", "result": "blocked"}
        self.assertEqual(traces.activity(params, self.db, now=NOW)["total"], 1)
        self.assertEqual(len(traces.search(params, self.db)["traces"]), 1)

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

    def test_v7_failed_metrics_are_split_into_error_and_cancelled(self):
        """Bản 7 gộp lỗi upstream + client huỷ thành failed: nâng cấp tách theo data.failures, tổng không đổi."""
        traces.connect(self.db).close()
        hour = NOW.replace(minute=0, second=0, microsecond=0).isoformat(timespec="seconds")
        with sqlite3.connect(self.db) as con:
            for endpoint, failures, requests in (("ep1", {"upstream_error": 2, "cancelled": 1}, 3),
                                                 ("ep2", {"cancelled": 2}, 2)):
                con.execute("INSERT INTO metrics (hour, policy_version, endpoint, result, blocked_by, client_app, model, "
                            "requests, masked, duration_ms, data) VALUES (?, 1, ?, 'failed', '', 'curl', '', ?, 0, 30, ?)",
                            (hour, endpoint, requests, json.dumps({"failures": failures})))
            con.execute("PRAGMA user_version = 7")
        traces.connect(self.db).close()
        rows = sorted((m["endpoint"], m["result"], m["requests"], json.loads(m["data"])["failures"])
                      for m in self.metrics())
        self.assertEqual(rows, [("ep1", "cancelled", 1, {"cancelled": 1}), ("ep1", "error", 2, {"upstream_error": 2}),
                                ("ep2", "cancelled", 2, {"cancelled": 2})])
        overview = traces.monitoring({}, self.db, now=NOW)["overview"]
        self.assertEqual((overview["results"]["error"], overview["results"]["cancelled"]), (2, 3))
        self.assertEqual(overview["totals"]["duration_ms"], 60)  # cột cộng dồn giữ ở phần nhiều hơn, không nhân đôi

    def test_old_failed_link_still_filters_both(self):
        self.record(trace("e00000000002", "upstream_error"), trace("e00000000003", "cancelled"), trace("e00000000004"))
        ids = lambda result: sorted(r["id"] for r in traces.search({"result": result}, self.db)["traces"])
        self.assertEqual(ids("failed"), ["e00000000002", "e00000000003"])
        self.assertEqual(ids("error"), ["e00000000002"])
        self.assertEqual(ids("cancelled"), ["e00000000003"])


class HostsTest(Base):
    def test_recorder_counts_and_keeps_only_the_newest_rows(self):
        recorder = traces.HostRecorder(self.db, every=3600)
        recorder.add("tunnel", "Example.ORG.", 443, client_addr="10.0.0.2", client_app="browser")
        recorder.add("tunnel", "example.org", 443, client_addr="10.0.0.2", client_app="browser")
        recorder.add("http", "plain.test", 80, "get", "/u/{id}", "10.0.0.2", "curl")
        recorder.add("khac", "x.test", 1)  # loại lạ: bỏ qua
        recorder.flush()
        recorder.add("tunnel", "example.org", 443, client_addr="10.0.0.2", client_app="browser")
        recorder.flush()
        rows = {(r["kind"], r["host"]): r for r in traces.hosts(self.db)}
        self.assertEqual(set(rows), {("tunnel", "example.org"), ("http", "plain.test")})
        self.assertEqual(rows[("tunnel", "example.org")]["count"], 3)
        self.assertEqual((rows[("http", "plain.test")]["method"], rows[("http", "plain.test")]["path"]),
                         ("GET", "/u/{id}"))
        with patch.object(traces, "HOSTS_KEEP", 2):
            for n in range(3):
                at = f"2026-12-11T00:00:0{n}+00:00"
                traces.record_hosts([{"kind": "tunnel", "host": f"h{n}.test", "port": 443, "method": "", "path": "",
                                      "client_addr": "", "client_app": "", "count": 1, "first_seen": at,
                                      "last_seen": f"2099-01-01T00:00:0{n}+00:00"}], self.db)
            self.assertEqual([r["host"] for r in traces.hosts(self.db)], ["h2.test", "h1.test"])
        self.assertEqual(traces.clear_hosts(self.db), 2)
        self.assertEqual(traces.hosts(self.db), [])

    def test_table_has_no_header_body_or_query(self):
        traces.connect(self.db).close()
        with sqlite3.connect(self.db) as con:
            columns = {row[1] for row in con.execute("PRAGMA table_info(hosts_seen)")}
        self.assertEqual(columns, {"kind", "host", "port", "method", "path", "client_addr", "client_app", "count",
                                   "first_seen", "last_seen"})

    def test_disabled_with_trace_keep_zero(self):
        with patch.object(traces, "KEEP", 0):
            recorder = traces.HostRecorder(self.db, every=3600)
            recorder.add("tunnel", "example.org", 443)
            recorder.flush()
        self.assertFalse(self.db.exists())


class RedactHeadersTest(unittest.TestCase):
    def test_secret_names_and_authorization_schemes(self):
        items = [["Authorization", "Bearer abc"], ["Proxy-Authorization", "Basic xyz"],
                 ["Authorization", "Digest xyz"], ["X-Custom-Token", "t1"], ["X-Session-Id", "s1"],
                 ["x-amz-signature", "sig"], ["X-Password-Hint", "p"], ["Cookie", "a=b"], ["x-api-key", "k"],
                 ["Keep-Alive", "timeout=5"], ["Content-Type", "application/json"], ["User-Agent", "claude-cli/2"]]
        before = [list(item) for item in items]
        out = traces.redact_headers(items)
        self.assertEqual(out, [["Authorization", "Bearer ***"], ["Proxy-Authorization", "Basic ***"],
                               ["Authorization", "***"], ["X-Custom-Token", "***"], ["X-Session-Id", "***"],
                               ["x-amz-signature", "***"], ["X-Password-Hint", "***"], ["Cookie", "***"],
                               ["x-api-key", "***"], ["Keep-Alive", "timeout=5"], ["Content-Type", "application/json"],
                               ["User-Agent", "claude-cli/2"]])
        self.assertEqual(items, before)  # đầu vào không bị sửa (header chuyển tiếp đi nguyên văn)


class WireTest(unittest.TestCase):
    def test_inspector_span_stops_before_waiting_for_upstream(self):
        decision = inspection.Decision("forward", record=True, started=10, ctx={"request_id": "abc"})
        decision.trace["spans"] = [{"name": "policy", "start": 10, "end": None, "status": "ok", "attributes": {}}]
        wire = inspection.to_wire(decision)
        with patch.object(inspection.time, "monotonic", return_value=10.025):
            back = inspection.from_wire(wire, "abc", 10, False)
        back.started = 10
        with patch.object(inspection.time, "monotonic", return_value=10.125), \
                patch.object(inspection, "audit", side_effect=lambda entry: entry), patch.object(traces, "record") as record:
            inspection.finish(back, 200)
        spans = record.call_args.args[0]["spans"]
        self.assertEqual(traces.steps_of(spans, 125, "forwarded"),
                         {"total": 125, "policy": 25, "inspect": 25, "upstream": 100})
        spans.append({"name": "upstream", "depth": 1, "start_ms": 25, "duration_ms": 100})
        self.assertEqual(traces.steps_of(spans, 125, "forwarded")["inspect"], 25)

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


def host(kind, name, at, addr="10.1.2.3", app="browser", count=1, port=443, method="", path="", first=None):
    return {"kind": kind, "host": name, "port": port, "method": method, "path": path, "client_addr": addr,
            "client_app": app, "count": count, "first_seen": (first or at).isoformat(timespec="seconds"),
            "last_seen": at.isoformat(timespec="seconds")}


def b64(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).decode()


class ActivityTest(Base):
    """GET /api/activity (traces.activity): chỉ trace (mỗi request một dòng), cursor, quyền viewer. Traffic không giải mã
    (hosts_seen) có trong DB nhưng không bao giờ vào danh sách: nó ở Endpoint › Đã gặp (traces.hosts())."""

    def ago(self, hours):
        return NOW - timedelta(hours=hours)

    def seed(self):
        self.record(trace("a00000000001", masked=2, findings=[TEXT_EMAIL], ts=self.ago(1)),
                    trace("a00000000002", "rejected", findings=[TEXT_EMAIL], blocked_by="label", version=4,
                          ts=self.ago(1), addr="10.1.2.4"),
                    trace("a00000000003", ts=self.ago(30)))  # ngoài 24 giờ
        traces.record_hosts([host("tunnel", "outside.example", self.ago(1), addr="10.1.2.3", count=12,
                                  first=self.ago(200)),
                             host("tunnel", "outside.example", self.ago(2), addr="10.1.2.4", count=3,
                                  first=self.ago(5)),
                             host("http", "plain.test", self.ago(3), app="curl", port=80, method="GET",
                                  path="/u/{id}"),
                             host("refused", "blocked.test", self.ago(4), app="browser", count=2)], self.db)

    def items(self, full=True, **params):
        return traces.activity({k: str(v) for k, v in params.items()}, self.db, now=NOW, full=full)

    def walk(self, limit, full=True, **params):
        out, cursor = [], None
        while True:
            page = self.items(full=full, limit=limit, **({"cursor": cursor} if cursor else {}), **params)
            out += page["rows"]
            cursor = page["next"]
            if cursor is None:
                return out

    @staticmethod
    def keys(rows):
        return [(r["kind"], r["key"]) for r in rows]

    def test_order_and_shapes(self):
        self.seed()
        data = self.items()
        self.assertIsNone(data["next"])
        stamp = self.ago(1).isoformat(timespec="seconds")
        # ts giảm dần, cùng ts thì key giảm dần; dòng gộp của hosts_seen không có trong danh sách.
        self.assertEqual([(r["kind"], r["key"], r["ts"]) for r in data["rows"]],
                         [("trace", "a00000000002", stamp), ("trace", "a00000000001", stamp)])
        blocked = data["rows"][0]
        self.assertEqual((blocked["result"], blocked["blocked_by"], blocked["policy_version"]), ("blocked", "label", 4))
        self.assertEqual((blocked["host"], blocked["path"], blocked["port"], blocked["client_addr"]),
                         ("api.example", "/v1/messages", None, "10.1.2.4"))
        self.assertEqual(self.items(range="all", q="outside")["rows"], [])

    def test_trace_rows_have_preview_for_admin_only_and_tokens(self):
        with_usage = trace("d00000000001", ts=self.ago(1))
        with_usage["preview"] = "Câu hỏi [CUSTOMER_NAME_1]"
        without_usage = trace("d00000000002", ts=self.ago(2))
        without_usage["usage"] = traces.no_usage()
        self.record(with_usage, without_usage)
        admin = {r["key"]: r for r in self.items(range="all")["rows"]}
        viewer = {r["key"]: r for r in self.items(full=False, range="all")["rows"]}
        self.assertEqual(admin["d00000000001"]["preview"], "Câu hỏi [CUSTOMER_NAME_1]")
        self.assertEqual(admin["d00000000001"]["tokens"], 15)  # input 10 + output 5 (trace() ghi usage này)
        self.assertIsNone(admin["d00000000002"]["tokens"])  # không có usage: NULL, không phải 0
        self.assertEqual(viewer["d00000000001"]["tokens"], 15)  # token có cho cả hai role
        self.assertTrue(all("preview" not in row for row in viewer.values()))

    def test_filters(self):
        self.seed()
        self.assertEqual([r["key"] for r in self.items(result="blocked")["rows"]], ["a00000000002"])
        self.assertEqual([r["key"] for r in self.items(result="filtered")["rows"]], ["a00000000001"])
        self.assertEqual([r["key"] for r in self.items(version="4")["rows"]], ["a00000000002"])
        self.assertEqual(self.items(endpoint="ep1", app="codex")["rows"], [])
        self.assertEqual(self.items(q="plain")["rows"], [])  # host chỉ có trong hosts_seen
        self.assertEqual(self.items(host="plain.test")["rows"], [])
        self.assertEqual(len(self.items(app="claude-code")["rows"]), 2)
        self.assertEqual(self.items(q="a00000000003")["rows"], [])  # trace ngoài 24 giờ

    def test_pages_do_not_repeat_and_cover_everything(self):
        self.seed()
        self.record(*(trace(f"b0000000{i:04x}", ts=self.ago(5 + i / 10)) for i in range(30)))
        traces.record_hosts([host("tunnel", f"h{i}.test", self.ago(6 + i / 7), addr=f"10.9.0.{i}") for i in range(10)],
                            self.db)
        everything = self.items(range="all", limit=200)["rows"]
        paged = self.walk(7, range="all")
        self.assertEqual(self.keys(paged), self.keys(everything))
        self.assertEqual(len({(r["kind"], r["key"]) for r in paged}), len(paged))
        stamps = [(r["ts"], r["kind"]) for r in paged]
        self.assertEqual(stamps, sorted(stamps, reverse=True))

    def test_new_rows_between_pages_do_not_repeat_or_skip(self):
        self.seed()
        self.record(trace("a00000000004", ts=self.ago(2)))
        first = self.items(limit=2)  # a2, a1
        self.record(trace("c00000000001", ts=NOW))  # trace mới hơn mọi dòng đã thấy
        rest = self.items(limit=50, cursor=first["next"])["rows"]
        shown = self.keys(first["rows"]) + self.keys(rest)
        self.assertEqual(shown, [("trace", "a00000000002"), ("trace", "a00000000001"), ("trace", "a00000000004")])
        reload = traces.activity({"limit": "3"}, self.db, now=NOW + timedelta(minutes=1))["rows"]  # tải lại sau đó
        self.assertEqual(reload[0]["key"], "c00000000001")  # dòng mới nằm trên trang đầu khi tải lại

    def test_viewer_has_no_addresses(self):
        self.seed()
        dump = json.dumps(self.items(full=False, limit=1), ensure_ascii=False)
        self.assertNotIn("client_addr", dump)
        self.assertNotIn("10.1.2", dump)
        self.assertIn("client_addr", json.dumps(self.items(full=True)))
        cursor = self.items(full=False, limit=1)["next"]
        self.assertIsNotNone(cursor)
        self.assertNotIn("10.1.2", json.dumps(traces.decode_cursor(cursor)))  # cursor của viewer cũng không có IP

    def test_seen_list_merges_addresses_for_viewer(self):
        """Traffic không giải mã ở Endpoint › Đã gặp (traces.hosts): viewer thấy bản gộp các máy, không IP."""
        self.seed()
        merged = [r for r in traces.hosts(self.db, full=False) if r["host"] == "outside.example"]
        self.assertEqual(len(merged), 1)
        self.assertEqual((merged[0]["count"], merged[0]["first_seen"], merged[0]["last_seen"]),
                         (15, self.ago(200).isoformat(timespec="seconds"), self.ago(1).isoformat(timespec="seconds")))
        self.assertNotIn("10.1.2", json.dumps(traces.hosts(self.db, full=False)))
        self.assertEqual(sorted(r["client_addr"] for r in traces.hosts(self.db) if r["host"] == "outside.example"),
                         ["10.1.2.3", "10.1.2.4"])

    def test_window_is_half_open_and_echoed(self):
        self.seed()
        at = self.ago(1).isoformat()
        self.assertEqual(self.items(**{"from": at, "to": at})["rows"], [])  # [từ, đến): đúng biên đến bị loại
        data = self.items(**{"from": self.ago(1.5).isoformat(), "to": at})
        self.assertEqual(data["rows"], [])
        data = self.items(**{"from": at})
        self.assertEqual(data["window"], {"from": at, "to": None})
        self.assertEqual(self.items(range="all")["window"], {"from": None, "to": None})
        data = self.items(range="7d")
        self.assertEqual(data["window"], {"from": (NOW - timedelta(days=7)).isoformat(), "to": NOW.isoformat()})
        self.assertEqual(len(self.items(range="7d", limit=200)["rows"]), 3)  # gồm trace 30 giờ trước
        self.assertEqual(len(self.items(range="90d", limit=200)["rows"]), 3)
        self.assertEqual(len(self.items(limit=200)["rows"]), 2)  # mặc định 24 giờ
        self.assertEqual(self.items(limit=1)["total"], 2)  # total đếm mọi trang
        self.assertEqual(self.items(limit=1, cursor=self.items(limit=1)["next"])["total"], 2)  # không phụ thuộc cursor
        self.assertEqual(self.items(result="blocked")["total"], 1)

    def test_cursor_round_trip_and_bad_cursors(self):
        self.seed()
        cursor = self.items(limit=1)["next"]
        self.assertEqual(traces.decode_cursor(cursor)[1:], ("trace", "a00000000002"))
        bad = ["!!!", b64(b"[]"), traces.encode_cursor({"ts": "x", "kind": "trace", "key": "k"}),
               b64('["2026-12-11T10:00:00+00:00","tunnel","1"]'.encode()),  # cursor cũ của dòng gộp
               b64('["2026-12-11T10:00:00+00:00","lạ","k"]'.encode()), b64(b'{"a":1}'),
               b64(b'["2026-12-11T10:00:00","trace","k"]'), b64(b'["2026-12-11T10:00:00+00:00","trace",3]'),
               "A" * 5000]
        for text in bad:
            with self.subTest(cursor=text[:20]):
                with self.assertRaises(ValueError):
                    traces.activity({"cursor": text}, self.db, now=NOW)

    def test_bad_parameters_are_value_errors(self):
        self.seed()
        cases = [{"range": "2y"}, {"limit": "0"}, {"limit": "201"}, {"limit": "abc"},
                 {"q": "x" * 201}, {"result": "x"}, {"blocked_by": "đoán"}, {"version": "abc"},
                 {"from": "2026-12-11T10:00:00"},
                 {"from": "2026-12-11T12:00:00+00:00", "to": "2026-12-11T10:00:00+00:00"}]
        for params in cases:
            with self.subTest(params=params):
                with self.assertRaises(ValueError):
                    traces.activity(params, self.db, now=NOW)

    def test_search_escapes_and_ignores_addresses(self):
        self.seed()
        self.assertEqual(self.items(q="%")["rows"], [])
        self.assertEqual(self.items(q="10.1.2.4")["rows"], [])  # không tìm IP
        self.assertEqual([r["key"] for r in self.items(q="a00000000002")["rows"]], ["a00000000002"])
        self.assertEqual(len(self.items(q="example")["rows"]), 2)  # 2 trace (api.example); outside.example ở Đã gặp

    def test_missing_database_is_empty_and_not_created(self):
        missing = self.db.parent / "khong-co" / "traces.db"
        data = traces.activity({}, missing, now=NOW, full=False)
        self.assertEqual((data["rows"], data["next"], data["total"]), ([], None, 0))
        self.assertFalse(missing.exists())
        self.assertFalse(missing.parent.exists())

    def test_old_database_is_refused(self):
        with sqlite3.connect(self.db) as con:
            con.execute("CREATE TABLE traces (x INTEGER)")
            con.execute("PRAGMA user_version = 5")
        with self.assertRaises(traces.OldTraces):
            traces.activity({}, self.db, now=NOW)


if __name__ == "__main__":
    unittest.main()
