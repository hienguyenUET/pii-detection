"""health.py: gộp mẫu thành đoạn, khoảng trống là "không có dữ liệu", ô của thanh uptime, sự cố, xoá dữ liệu cũ,
file chỉ có tên service / trạng thái / số."""
import sqlite3
import tempfile
import threading
import unittest
from pathlib import Path

from control import health

T0 = 1_800_000_000.0  # mốc thời gian giả, chia hết cho 30


class HealthTest(unittest.TestCase):
    def setUp(self):
        self.path = Path(tempfile.mkdtemp()) / "health" / "health.db"
        self.log = health.HealthLog(self.path, step=30)

    def tearDown(self):
        self.log.close()

    def feed(self, service, statuses, start=T0, every=30, latency=None):
        for i, status in enumerate(statuses):
            self.log.record([(service, status, latency)], at=start + i * every)

    def spans(self, service):
        con = sqlite3.connect(self.path)
        try:
            return con.execute("SELECT status, start, until, samples FROM spans WHERE service = ? ORDER BY start",
                               (service,)).fetchall()
        finally:
            con.close()

    def test_same_status_samples_merge_into_one_span(self):
        self.feed("ner", ["up"] * 100)
        self.assertEqual(self.spans("ner"), [("up", T0, T0 + 100 * 30, 100)])

    def test_status_change_starts_new_span_without_gap(self):
        self.feed("ner", ["up", "up", "down", "down", "up"])
        self.assertEqual(self.spans("ner"), [("up", T0, T0 + 60, 2), ("down", T0 + 60, T0 + 120, 2),
                                             ("up", T0 + 120, T0 + 150, 1)])

    def test_gap_longer_than_gap_factor_is_no_data(self):
        self.feed("ner", ["up", "up"])
        self.feed("ner", ["up"], start=T0 + 30 + 10 * 30)  # bên giám sát tắt 5 phút
        rows = self.spans("ner")
        self.assertEqual(len(rows), 2)
        result = health.summary(T0, T0 + 900, self.path, now=T0 + 900, cells=30)["services"]["ner"]
        self.assertEqual(result["up_seconds"], 90)
        self.assertEqual(result["down_seconds"], 0)
        self.assertEqual(result["uptime"], 100.0)  # không có dữ liệu không tính là down
        self.assertEqual(result["none_seconds"], 810)

    def test_unknown_service_and_status_are_ignored(self):
        self.log.record([("postgres", "up", 1), ("ner", "sick", 1), ("ner", "up", "x")], at=T0)
        con = sqlite3.connect(self.path)
        rows = con.execute("SELECT service, status, latency_sum, latency_count FROM spans").fetchall()
        con.close()
        self.assertEqual(rows, [("ner", "up", 0, 0)])

    def test_summary_cells_uptime_and_incidents(self):
        # 1 giờ: 40 phút up, 10 phút down, 10 phút up; ô 10 phút.
        statuses = ["up"] * 80 + ["down"] * 20 + ["up"] * 20
        self.feed("inspector", statuses, latency=4)
        data = health.summary(T0, T0 + 3600, self.path, now=T0 + 3600, cells=6)
        s = data["services"]["inspector"]
        self.assertEqual(s["current"], "up")
        self.assertEqual(s["down_seconds"], 600)
        self.assertAlmostEqual(s["uptime"], 100 * 3000 / 3600, places=2)
        self.assertEqual(s["incident_count"], 1)
        self.assertEqual(s["incidents"][0]["seconds"], 600)
        self.assertEqual(s["latency_ms"], 4)
        self.assertEqual([c["down"] for c in s["cells"]], [0, 0, 0, 0, 600, 0])
        self.assertEqual(data["services"]["ner"]["current"], "unknown")
        self.assertEqual(data["services"]["ner"]["none_seconds"], 3600)
        self.assertEqual(data["window"]["cells"], 6)

    def test_ongoing_incident_has_no_end_and_future_cells_are_marked(self):
        self.feed("vlm", ["up", "up", "down", "down"])
        s = health.summary(T0, T0 + 600, self.path, now=T0 + 120, cells=10)["services"]["vlm"]
        self.assertEqual(s["current"], "down")
        self.assertIsNone(s["incidents"][0]["end"])
        self.assertTrue(s["cells"][-1]["future"])
        self.assertFalse(s["cells"][0]["future"])

    def test_disabled_is_not_counted_in_uptime(self):
        self.feed("vlm", ["disabled"] * 10)
        s = health.summary(T0, T0 + 300, self.path, now=T0 + 300, cells=5)["services"]["vlm"]
        self.assertEqual(s["current"], "disabled")
        self.assertIsNone(s["uptime"])
        self.assertEqual(s["disabled_seconds"], 300)

    def test_old_data_is_pruned(self):
        self.feed("ner", ["up"], start=T0)
        self.log.event("ner", "requested", "admin", at=T0)
        self.log._pruned = 0
        self.log.record([("ner", "down", None)], at=T0 + health.KEEP + 10_000)
        self.assertEqual([r[0] for r in self.spans("ner")], ["down"])
        con = sqlite3.connect(self.path)
        self.assertEqual(con.execute("SELECT COUNT(*) FROM events").fetchone()[0], 0)
        con.close()

    def test_events_only_keep_valid_names(self):
        self.log.event("vision", "requested", "admin.1", at=T0)
        self.log.event("vision", "ok", "<script>", at=T0 + 1)
        self.log.event("postgres", "ok", "admin", at=T0 + 2)
        self.log.event("ner", "maybe", "admin", at=T0 + 3)
        self.feed("ner", ["up"])
        events = health.summary(T0, T0 + 60, self.path, now=T0 + 60)["events"]
        self.assertEqual([(e["service"], e["result"], e["actor"]) for e in events],
                         [("vision", "ok", None), ("vision", "requested", "admin.1")])

    def test_reader_is_read_only_and_missing_file_raises(self):
        with self.assertRaises(health.NoHealth):
            health.summary(T0, T0 + 60, Path(tempfile.mkdtemp()) / "none.db")
        self.feed("ner", ["up"])
        con = health.reader(self.path)
        with self.assertRaises(sqlite3.OperationalError):
            con.execute("DELETE FROM spans")
        con.close()
        with self.assertRaises(ValueError):
            health.summary(T0 + 60, T0, self.path)

    def test_sampler_records_and_skips_failed_probe(self):
        calls = []

        def probe():
            calls.append(1)
            if len(calls) == 2:
                raise RuntimeError("probe lỗi")
            return [("proxy", "up", 1)]

        sampler = health.Sampler(self.log, probe, step=0.01).start()
        deadline = threading.Event()
        while len(calls) < 4 and not deadline.wait(0.01):
            pass
        sampler.stop()
        self.assertGreaterEqual(len(calls), 4)
        self.assertEqual(self.spans("proxy")[0][0], "up")


if __name__ == "__main__":
    unittest.main()
