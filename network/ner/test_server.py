"""Log của service NER: mỗi lần gọi đúng một dòng, chỉ số liệu, không có chữ của request (model giả, không tải model).

Chạy từ network/ner/: uv run python -m unittest test_server
"""
import http.client
import json
import tempfile
import threading
import unittest
from http.server import ThreadingHTTPServer
from pathlib import Path
from unittest.mock import patch

import server
from servicelog import ServiceLog

SECRET = "Nguyễn Văn Bí Mật"


class FakeModel:
    def __init__(self, fail: bool = False):
        self.fail = fail

    def set_word_splitter(self, _):
        pass

    def extract_entities_long(self, text, labels, **_):
        if self.fail:
            raise RuntimeError(f"hỏng ở {text}")
        start = text.find(SECRET)
        return {"entities": {"person": [{"start": start, "end": start + len(SECRET), "confidence": 0.9}]}
                if start >= 0 else {}}


class NerLogTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())
        log = ServiceLog("ner", server.LOG.fields, self.dir, echo=False)
        patcher = patch.multiple(server, LOG=log, MODEL=FakeModel())
        patcher.start()
        self.addCleanup(patcher.stop)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def post(self, body: bytes, headers=None, path="/entities") -> tuple[int, dict]:
        con = http.client.HTTPConnection("127.0.0.1", self.http.server_address[1], timeout=10)
        try:
            con.request("POST", path, body, {"content-type": "application/json", **(headers or {})})
            response = con.getresponse()
            return response.status, json.loads(response.read())
        finally:
            con.close()

    def lines(self) -> list[dict]:
        text = (self.dir / "ner.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("Bí Mật", text)
        return [json.loads(line) for line in text.splitlines()]

    def test_call_writes_one_line_with_counts_only(self):
        status, payload = self.post(json.dumps({"texts": [f"gửi {SECRET} nhé"]}).encode(),
                                    {"X-Request-Id": "req-001"})
        self.assertEqual((status, len(payload["entities"][0])), (200, 1))
        [entry] = self.lines()
        self.assertEqual({k: v for k, v in entry.items() if k not in ("ts", "duration_ms")},
                         {"service": "ner", "level": "info", "event": "call", "request_id": "req-001",
                          "status": 200, "model": server.MODEL_NAME, "texts": 1, "chars": len(f"gửi {SECRET} nhé"),
                          "spans": 1, "labels": {"PERSON_NAME": 1}})

    def test_model_error_logs_only_the_class_name(self):
        server.MODEL.fail = True
        status, _ = self.post(json.dumps({"texts": [SECRET]}).encode(), {"X-Request-Id": "bad id; x"})
        [entry] = self.lines()
        self.assertEqual((status, entry["event"], entry["level"], entry["error"]), (500, "error", "error",
                                                                                     "RuntimeError"))
        self.assertNotIn("request_id", entry)

    def test_rejections_are_logged(self):
        self.assertEqual(self.post(b"{", {"X-Request-Id": "r1"})[0], 400)
        with patch.object(server, "MAX_CHARS", 3):
            self.assertEqual(self.post(json.dumps({"texts": [SECRET]}).encode())[0], 413)
        self.assertEqual(self.post(b"{}", path="/khac")[0], 404)
        self.assertEqual([(e["event"], e["status"], e["error"]) for e in self.lines()],
                         [("reject", 400, "badRequest"), ("reject", 413, "tooLarge"), ("reject", 404, "notFound")])


if __name__ == "__main__":
    unittest.main()
