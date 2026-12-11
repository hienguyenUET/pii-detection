"""servicelog.py: danh sách trường, xoay vòng, ghi lỗi không làm hỏng service, ba bản giống hệt nhau."""
import json
import tempfile
import unittest
from contextlib import redirect_stdout
from io import StringIO
from pathlib import Path
from unittest.mock import patch

from proxy import servicelog
from proxy.servicelog import RotatingFile, ServiceLog

NETWORK = Path(__file__).resolve().parent.parent
SECRET = "Nguyễn Văn Bí Mật 0912345678"


def lines(path: Path) -> list[dict]:
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines()]


class ServiceLogTest(unittest.TestCase):
    def setUp(self):
        self.dir = Path(tempfile.mkdtemp())

    def log(self, **kwargs) -> ServiceLog:
        return ServiceLog("ner", {"chars": "int", "legible": "bool", "labels": "counts"}, self.dir, echo=False,
                          **kwargs)

    def test_only_declared_fields_with_valid_values_are_written(self):
        entry = self.log().write("call", request_id="a1b2c3", status=200, duration_ms=12, model="org/model-1.5",
                                 chars=812, legible=True, labels={"PERSON_NAME": 2}, text=SECRET,
                                 error=f"ValueError: {SECRET}")
        written = lines(self.dir / "ner.jsonl")
        self.assertEqual(written, [entry])
        self.assertEqual({k: v for k, v in entry.items() if k != "ts"},
                         {"service": "ner", "level": "info", "event": "call", "request_id": "a1b2c3", "status": 200,
                          "duration_ms": 12, "model": "org/model-1.5", "chars": 812, "legible": True,
                          "labels": {"PERSON_NAME": 2}})
        self.assertNotIn("Bí Mật", (self.dir / "ner.jsonl").read_text(encoding="utf-8"))

    def test_wrong_types_are_dropped(self):
        entry = self.log().write("call", request_id="có dấu cách", chars=-1, legible="yes", status=True,
                                 labels={SECRET: 1}, model="a b")
        for key in ("request_id", "chars", "legible", "status", "labels", "model"):
            self.assertNotIn(key, entry)
        self.assertEqual(self.log().write("bogus", level="bogus")["event"], "error")

    def test_rotation_keeps_the_configured_number_of_files(self):
        log = self.log(max_bytes=200, keep=2)
        for i in range(30):
            log.write("call", chars=i)
        names = sorted(p.name for p in self.dir.iterdir())
        self.assertEqual(names, ["ner.jsonl", "ner.jsonl.1", "ner.jsonl.2"])
        for name in names:
            self.assertLessEqual((self.dir / name).stat().st_size, 200)
        self.assertEqual(lines(self.dir / "ner.jsonl")[-1]["chars"], 29)

    def test_write_errors_do_not_raise(self):
        log = self.log()
        out = StringIO()
        with patch.object(RotatingFile, "write_line", side_effect=PermissionError("x")), redirect_stdout(out):
            entry = log.write("call", chars=1)
        self.assertEqual(entry["chars"], 1)
        self.assertIn("không ghi được log", out.getvalue())

    def test_from_env(self):
        with patch.dict("os.environ", {"NER_LOG_DIR": "", "NER_LOG_KEEP": "3"}):
            log = ServiceLog.from_env("ner", "NER", {}, self.dir)
        self.assertIsNone(log.file)
        with patch.dict("os.environ", {"NER_LOG_MAX_BYTES": "1000", "NER_LOG_KEEP": "3"}, clear=False):
            log = ServiceLog.from_env("ocr", "NER", {}, self.dir)
        self.assertEqual((log.file.path, log.file.max_bytes, log.file.keep), (self.dir / "ocr.jsonl", 1000, 3))

    def test_echo_line_has_no_values_outside_the_list(self):
        out = StringIO()
        with redirect_stdout(out):
            ServiceLog("ner", {}, None).write("call", text=SECRET, status=200)
        self.assertEqual(out.getvalue().strip(), "[ner] info call status=200")

    def test_audit_log_rotates(self):
        from proxy import inspection
        with patch.multiple(inspection, AUDIT_LOG=self.dir / "audit.jsonl", AUDIT_MAX_BYTES=300, AUDIT_KEEP=1), \
                redirect_stdout(StringIO()):
            for i in range(20):
                inspection.audit({"request_id": f"r{i}", "action": "forwarded"})
        self.assertEqual(sorted(p.name for p in self.dir.iterdir()), ["audit.jsonl", "audit.jsonl.1"])
        self.assertEqual(lines(self.dir / "audit.jsonl")[-1]["request_id"], "r19")

    def test_the_three_copies_are_identical(self):
        source = Path(servicelog.__file__).read_bytes()
        for copy in (NETWORK / "ner" / "servicelog.py", NETWORK / "vision" / "servicelog.py"):
            with self.subTest(copy=copy):
                self.assertEqual(copy.read_bytes(), source, "chép proxy/servicelog.py sang " + str(copy))


if __name__ == "__main__":
    unittest.main()
