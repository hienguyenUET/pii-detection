"""Tab Logs (admin/logs.py): gộp nhiều file và bản xoay vòng theo thời gian, lọc, cursor, quyền viewer, dòng hỏng,
trường ngoài danh sách. Thư mục log tạm, không đọc logs/ thật, không cần Postgres."""
import json
import tempfile
import unittest
from pathlib import Path

from admin import logs
from admin.server import Admin, HttpError

ADMIN = {"username": "a", "role": "admin"}
VIEWER = {"username": "v", "role": "viewer"}


def write(path: Path, *entries) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as f:
        for entry in entries:
            f.write((entry if isinstance(entry, str) else json.dumps(entry, ensure_ascii=False)) + "\n")


def ts(second: int) -> str:
    return f"2026-12-11T09:00:{second:02d}.000+00:00"


class LogsTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        # audit.jsonl: dạng proxy ghi (giây, không mili giây), kèm một dòng demo cũ có tên người
        write(self.dir / "audit.jsonl",
              {"ts": "2026-12-04T02:46:26+00:00", "request_id": "old", "user": "Nguyễn Thu Hà", "department": "HR",
               "action": "rejected", "status": 403},
              {"ts": "2026-12-11T09:00:10+00:00", "request_id": "r1", "action": "forwarded", "status": 200,
               "host": "api.anthropic.com", "path": "/v1/messages", "latency_ms": 900, "masked": {"PHONE": 1},
               "prompt_preview": "đã che [PHONE_1]", "client_ip": "10.0.0.5"})
        write(self.dir / "inspector" / "inspector.jsonl",
              {"ts": ts(2), "service": "inspector", "level": "info", "event": "call", "request_id": "r1",
               "action": "forward", "masked": 1, "duration_ms": 300})
        # ner: bản đã xoay vòng (cũ hơn) + bản đang ghi, có dòng hỏng và trường lạ
        write(self.dir / "ner" / "ner.jsonl.1",
              {"ts": ts(0), "service": "ner", "level": "info", "event": "ready", "load_ms": 4000})
        write(self.dir / "ner" / "ner.jsonl", "{hỏng",
              {"ts": ts(3), "service": "ner", "level": "info", "event": "call", "request_id": "r1", "chars": 80,
               "text": "Nguyễn Văn An", "labels": {"PERSON_NAME": 1}},
              {"ts": ts(20), "service": "ner", "level": "error", "event": "error", "request_id": "r2",
               "error": "RuntimeError"})
        write(self.dir / "vision" / "ocr.jsonl",
              {"ts": ts(4), "service": "ocr", "level": "info", "event": "call", "request_id": "r1", "regions": 2})
        write(self.dir / "vision" / "vlm.jsonl", {"no_ts": True})

    def search(self, full=True, **params):
        return logs.search({k: str(v) for k, v in params.items()}, full, self.dir)

    def test_merges_all_sources_newest_first(self):
        data = self.search()
        self.assertEqual([(e["service"], e["event"]) for e in data["logs"]],
                         [("ner", "error"), ("proxy", "forwarded"), ("ocr", "call"), ("ner", "call"),
                          ("inspector", "call"), ("ner", "ready"), ("proxy", "rejected")])
        self.assertEqual(data["skipped"], 2)
        self.assertIsNone(data["next"])

    def test_only_listed_fields_are_returned(self):
        text = json.dumps(self.search()["logs"], ensure_ascii=False)
        self.assertNotIn("Nguyễn", text)
        self.assertNotIn("department", text)
        ner = next(e for e in self.search(service="ner", level="info")["logs"] if e["event"] == "call")
        self.assertEqual(ner, {"ts": ts(3), "service": "ner", "level": "info", "event": "call", "request_id": "r1",
                               "chars": 80, "labels": {"PERSON_NAME": 1}})
        proxy = self.search(request_id="r1", service="proxy")["logs"][0]
        self.assertEqual((proxy["level"], proxy["duration_ms"], proxy["client_ip"]), ("info", 900, "10.0.0.5"))

    def test_viewer_does_not_see_preview_or_address(self):
        proxy = self.search(full=False, request_id="r1", service="proxy")["logs"][0]
        self.assertNotIn("prompt_preview", proxy)
        self.assertNotIn("client_ip", proxy)
        self.assertEqual(proxy["masked"], {"PHONE": 1})

    def test_filters(self):
        self.assertEqual([e["service"] for e in self.search(request_id="r1")["logs"]],
                         ["proxy", "ocr", "ner", "inspector"])
        self.assertEqual([e["request_id"] for e in self.search(level="error")["logs"]], ["r2"])
        self.assertEqual(len(self.search(**{"from": ts(3), "to": ts(10)})["logs"]), 3)
        self.assertEqual(self.search(**{"from": "2026-12-11T18:00:03+09:00", "service": "ner"})["logs"][-1]["ts"],
                         ts(3))
        for bad in ({"service": "khac"}, {"level": "debug"}, {"from": "hôm qua"}, {"before": "x|y"},
                    {"from": ts(9), "to": ts(1)}, {"limit": "nhiều"}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                self.search(**bad)

    def test_cursor_pages_through_everything_once(self):
        seen, cursor = [], None
        while True:
            data = self.search(limit=2, **({"before": cursor} if cursor else {}))
            seen += [(e["service"], e["ts"]) for e in data["logs"]]
            cursor = data["next"]
            if not cursor:
                break
        self.assertEqual(seen, [(e["service"], e["ts"]) for e in self.search()["logs"]])

    def test_reverse_reading_across_blocks(self):
        path = self.dir / "vision" / "vision.jsonl"
        write(path, *({"ts": ts(30) if i < 500 else ts(31), "service": "vision", "level": "info",
                       "event": "call", "boxes": i, "endpoint": "x" * 200} for i in range(1000)))
        boxes = [e["boxes"] for e in self.search(service="vision", limit=500)["logs"]]
        self.assertEqual(boxes, list(range(999, 499, -1)))
        self.assertEqual(len(self.search(service="vision", limit=500, **{"to": ts(30)})["logs"]), 500)

    def test_sources(self):
        sources = {s["service"]: s for s in logs.sources(self.dir)}
        self.assertEqual((sources["ner"]["files"], sources["vlm"]["files"]), (2, 1))
        self.assertEqual(logs.sources(self.dir / "khong-co")[0]["files"], 0)

    def test_admin_api_layer(self):
        admin = Admin(None, None)
        admin.log_dir = self.dir
        self.assertTrue(admin.logs(ADMIN, "service=proxy&request_id=r1")["full"])
        viewer = admin.logs(VIEWER, "service=proxy&request_id=r1")
        self.assertFalse(viewer["full"])
        self.assertNotIn("prompt_preview", viewer["logs"][0])
        with self.assertRaises(HttpError):
            admin.logs(ADMIN, "level=debug")
        self.assertEqual(len(admin.log_sources()["sources"]), len(logs.SOURCES))


if __name__ == "__main__":
    unittest.main()
