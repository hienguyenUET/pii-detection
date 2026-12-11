"""Test phần không cần model của service ảnh: tính kích thước, POST /resize (prepare), giải mã ảnh trong suốt.

Chạy từ network/vision/: uv run python -m unittest test_server   (không nạp OCR / VLM)
"""
import base64
import io
import unittest

from PIL import Image, ImageDraw

import server
from server import checked_limits, decode, fit_size, prepare

CLAUDE = {"max_edge": 2576, "max_patches": 4784, "patch": 28}
CLAUDE_STANDARD = {"max_edge": 1568, "max_patches": 1568, "patch": 28}
GPT_HIGH = {"max_edge": 2048, "max_patches": 2500, "patch": 32}


def encoded(image: Image.Image, fmt: str, **options) -> str:
    buffer = io.BytesIO()
    image.save(buffer, fmt, **options)
    return base64.b64encode(buffer.getvalue()).decode()


def patches(width: int, height: int, patch: int) -> int:
    return -(-width // patch) * -(-height // patch)


class FitSizeTest(unittest.TestCase):
    def test_matches_the_sizes_in_the_claude_docs(self):
        # Ví dụ trong tài liệu Claude (hạng thường: 1568 px, 1568 token ảnh): giới hạn token quyết định, không phải cạnh.
        self.assertEqual(fit_size(1920, 1080, **CLAUDE_STANDARD), (1456, 819))
        self.assertEqual(fit_size(1075, 1520, **CLAUDE_STANDARD), (924, 1307))

    def test_is_the_largest_size_within_both_limits_and_never_enlarges(self):
        for width, height, limits in ((4032, 3024, CLAUDE), (4032, 3024, GPT_HIGH), (12000, 300, GPT_HIGH),
                                      (300, 12000, CLAUDE), (5000, 5000, {"max_edge": 512})):
            with self.subTest(size=(width, height), limits=limits):
                w, h = fit_size(width, height, **limits)
                patch, budget = limits.get("patch", 1), limits.get("max_patches")
                self.assertLessEqual(max(w, h), limits["max_edge"])
                if budget:
                    self.assertLessEqual(patches(w, h, patch), budget)
                    # Lớn hơn 1 px ở cạnh dài là vượt một trong hai giới hạn.
                    longest = max(width, height)
                    edge = max(w, h) + 1
                    bigger = (round(width * edge / longest), round(height * edge / longest))
                    self.assertTrue(max(bigger) > limits["max_edge"] or patches(*bigger, patch) > budget)
                self.assertAlmostEqual(w / h, width / height, delta=0.02 * width / height)
        self.assertEqual(fit_size(800, 600, **CLAUDE), (800, 600))

    def test_limits_are_checked(self):
        self.assertIsNone(checked_limits(None))
        self.assertEqual(checked_limits({"max_edge": 512}), {"max_edge": 512, "max_patches": None, "patch": 1})
        for bad in ({}, {"max_edge": 0}, {"max_edge": 512, "extra": 1}, {"max_edge": True}, {"max_edge": 512, "patch": 0},
                    [512]):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                checked_limits(bad)


class PrepareTest(unittest.TestCase):
    def open(self, image: Image.Image, fmt: str, **options) -> Image.Image:
        return server.open_image(encoded(image, fmt, **options))

    def test_small_opaque_image_is_kept_as_is(self):
        self.assertEqual(prepare(self.open(Image.new("RGB", (800, 600), "white"), "PNG"), CLAUDE), (None, 800, 600))
        self.assertEqual(prepare(self.open(Image.new("RGB", (8000, 600), "white"), "PNG"), None), (None, 8000, 600))

    def test_large_image_is_shrunk_and_keeps_jpeg(self):
        for fmt, magic in (("JPEG", b"\xff\xd8\xff"), ("PNG", b"\x89PNG"), ("WEBP", b"\x89PNG")):
            with self.subTest(fmt=fmt):
                data, width, height = prepare(self.open(Image.new("RGB", (4032, 3024), "white"), fmt), CLAUDE)
                self.assertEqual((width, height), fit_size(4032, 3024, **CLAUDE))
                self.assertTrue(data.startswith(magic))
                self.assertEqual(Image.open(io.BytesIO(data)).size, (width, height))

    def test_exif_rotation_is_applied_so_the_sent_image_is_the_scanned_one(self):
        image = Image.new("RGB", (600, 400), "white")
        exif = Image.Exif()
        exif[0x0112] = 6  # xoay 90°: ảnh hiện ra dựng đứng
        data, width, height = prepare(self.open(image, "JPEG", exif=exif), CLAUDE)
        self.assertEqual((width, height), (400, 600))
        out = Image.open(io.BytesIO(data))
        self.assertEqual(out.size, (400, 600))
        self.assertNotIn(0x0112, out.getexif())

    def test_transparency_is_flattened_on_white_like_ocr_sees_it(self):
        image = Image.new("RGBA", (200, 60), (0, 0, 0, 0))
        ImageDraw.Draw(image).rectangle([20, 20, 60, 40], fill=(0, 0, 0, 255))
        data, *_ = prepare(self.open(image, "PNG"), CLAUDE)
        out = Image.open(io.BytesIO(data))
        self.assertEqual(out.mode, "RGB")
        self.assertEqual((out.getpixel((5, 5)), out.getpixel((30, 30))), ((255, 255, 255), (0, 0, 0)))
        # OCR / VLM đọc ảnh gốc giống hệt ảnh gửi đi: nền trắng, không phải đen trên đen.
        self.assertEqual(decode(encoded(image, "PNG")).tobytes(), out.tobytes())


class VisionLogTest(unittest.TestCase):
    """Mỗi endpoint ghi một dòng vào đúng file, chỉ số liệu; OCR / VLM được thay bằng hàm giả."""
    SECRET = "Nguyễn Văn Bí Mật"

    def setUp(self):
        import tempfile
        import threading
        from http.server import ThreadingHTTPServer
        from pathlib import Path
        from unittest.mock import patch

        from servicelog import ServiceLog

        self.dir = Path(tempfile.mkdtemp())
        logs = {name: ServiceLog(name, log.fields, self.dir, echo=False) for name, log in server.LOGS.items()}
        secret = self.SECRET
        regions = [{"text": secret, "score": 0.9, "box": [1, 1, 5, 5], "words": None},
                   {"text": "", "score": 0, "box": None, "words": None}]

        def fake_vlm(_):
            raise ValueError(f"không đọc được {secret}")

        patcher = patch.multiple(server, LOGS=logs, VLM=object(), ocr=lambda _: regions, vlm=fake_vlm)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.http = ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        threading.Thread(target=self.http.serve_forever, daemon=True).start()
        self.addCleanup(self.http.server_close)
        self.addCleanup(self.http.shutdown)

    def post(self, path: str, body: dict) -> int:
        import http.client
        import json
        con = http.client.HTTPConnection("127.0.0.1", self.http.server_address[1], timeout=10)
        try:
            con.request("POST", path, json.dumps(body), {"content-type": "application/json", "X-Request-Id": "r-1"})
            response = con.getresponse()
            response.read()
            return response.status
        finally:
            con.close()

    def lines(self, name: str) -> list[dict]:
        import json
        text = (self.dir / f"{name}.jsonl").read_text(encoding="utf-8")
        self.assertNotIn("Bí Mật", text)
        return [json.loads(line) for line in text.splitlines()]

    def test_each_endpoint_logs_to_its_own_file(self):
        image = encoded(Image.new("RGB", (40, 20), "white"), "PNG")
        self.assertEqual(self.post("/ocr", {"image": image}), 200)
        self.assertEqual(self.post("/vlm", {"image": image}), 500)
        self.assertEqual(self.post("/resize", {"image": image, "limits": None}), 200)
        self.assertEqual(self.post("/redact", {"image": image, "boxes": [{"box": [1, 1, 9, 9], "text": "[X_1]"}]}),
                         200)
        self.assertEqual(self.post("/ocr", {"image": "khong-phai-base64"}), 400)
        [ocr, bad] = self.lines("ocr")
        self.assertEqual({k: v for k, v in ocr.items() if k not in ("ts", "duration_ms")},
                         {"service": "ocr", "level": "info", "event": "call", "request_id": "r-1", "status": 200,
                          "model": server.OCR_NAME, "width": 40, "height": 20, "regions": 2,
                          "chars": len(self.SECRET), "empty_regions": 1})
        self.assertEqual((bad["event"], bad["status"], bad["error"]), ("reject", 400, "badRequest"))
        [vlm] = self.lines("vlm")
        self.assertEqual((vlm["event"], vlm["level"], vlm["error"], vlm["request_id"]),
                         ("error", "error", "ValueError", "r-1"))
        resize, redact = self.lines("vision")
        self.assertEqual((resize["endpoint"], resize["resized"], resize["out_width"]), ("resize", False, 40))
        self.assertEqual((redact["endpoint"], redact["boxes"]), ("redact", 1))


if __name__ == "__main__":
    unittest.main()
