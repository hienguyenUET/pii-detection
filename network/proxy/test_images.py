"""Test quét ảnh (images.py, vision_client.py) với service OCR / VLM giả, không cần model.

Chạy từ network/: uv run python -m unittest proxy.test_images
"""
import base64
import json
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from proxy import detector
from proxy.detector import Detector, detection_config
from proxy.images import ImageScan, image_blocks, image_data
from proxy.ner_client import NerClient
from proxy.vision_client import VisionClient

PNG = b"\x89PNG\r\n\x1a\n"


def png(name: str) -> bytes:
    return PNG + name.encode()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class FakeVision:
    """Service ảnh giả: `ocr` / `vlm` = {bytes ảnh: (mã HTTP, payload)}; ảnh không có trong bảng -> 500.
    `calls` ghi lại endpoint được gọi theo thứ tự."""

    def __init__(self):
        self.ocr, self.vlm, self.calls = {}, {}, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                kind = self.path.strip("/")
                fake.calls.append(kind)
                image = base64.b64decode(json.loads(self.rfile.read(int(self.headers["content-length"])))["image"])
                status, payload = getattr(fake, kind).get(image, (500, {"error": "modelError"}))
                data = json.dumps(payload, ensure_ascii=False).encode()
                self.send_response(status)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def set(self, image: bytes, regions=None, vlm=None, ocr_status=200, vlm_status=200):
        if regions is not None or ocr_status != 200:
            self.ocr[image] = (ocr_status, {"model": "fake-ocr",
                                            "regions": [{"text": t, "score": s} for t, s in regions or []]})
        if vlm is not None or vlm_status != 200:
            self.vlm[image] = (vlm_status, {"model": "fake-vlm", **(vlm or {})})

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def setUpModule():
    global _saved_ner
    _saved_ner, detector.NER = detector.NER, NerClient(None)


def tearDownModule():
    detector.NER = _saved_ner


class ImageBlocksTest(unittest.TestCase):
    def test_finds_base64_images_of_every_api_and_marks_the_rest_unscannable(self):
        image = png("a")
        body = [
            {"role": "user", "content": [
                {"type": "text", "text": "xem"},
                {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64(image)}},
                {"type": "image", "source": {"type": "url", "url": "https://example.com/a.png"}},
                {"type": "tool_result", "content": [
                    {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": "@@"}}]},
            ]},
            {"role": "assistant", "content": [{"type": "thinking", "thinking": "", "image": {"type": "image"}}]},
            {"role": "user", "content": [
                {"type": "input_image", "image_url": "data:image/png;base64," + b64(image)},
                {"type": "input_image", "file_id": "file_123"},
                {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + b64(b"not an image")}},
                {"type": "image_url", "image_url": {"url": "data:image/png;base64," + b64(image)}},
            ]},
        ]
        found = image_blocks(body, "messages")
        self.assertEqual([path for path, _ in found], [
            "messages[0].content[1]", "messages[0].content[2]", "messages[0].content[3].content[0]",
            "messages[2].content[0]", "messages[2].content[1]", "messages[2].content[2]", "messages[2].content[3]"])
        self.assertEqual([data for _, data in found], [image, None, None, image, None, None, image])

    def test_vietnamese_marks_but_not_japanese_kana(self):
        from proxy.images import has_vietnamese
        self.assertTrue(has_vietnamese("Tng: 120 đơn hàng"))
        self.assertTrue(has_vietnamese("ngày mai"))
        self.assertFalse(has_vietnamese("Goi ch Lan 0912 345 678"))  # rơi hết dấu: không nhận ra (giới hạn đã biết)
        self.assertFalse(has_vietnamese("ダイヤモンド 山田太郎さん"))

    def test_webp_and_gif_are_images(self):
        webp = b"RIFF\x00\x00\x00\x00WEBPVP8 "
        for data in (webp, b"GIF89a...", b"\xff\xd8\xff\xe0"):
            block = {"type": "input_image", "image_url": "data:image/x;base64," + b64(data)}
            self.assertEqual(image_data(block), data)


class ImageScanTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data = Path(cls.tmp.name)
        (data / "catalog.json").write_text(json.dumps({"customers": {"key": "customer_id", "columns": {
            "full_name": "CUSTOMER_NAME"}}}), encoding="utf-8")
        (data / "customers.csv").write_text("customer_id,full_name\nKH001,Nguyễn Văn An\n", encoding="utf-8")
        cls.det = Detector(data)
        cls.fake = FakeVision()

    @classmethod
    def tearDownClass(cls):
        cls.fake.close()
        cls.tmp.cleanup()

    def setUp(self):
        self.fake.calls.clear()
        self.client = VisionClient(self.fake.url, timeout=5)

    def scan(self, *images, allow=(), block=(), detection=None, client=None):
        scan = ImageScan(self.det.session(allow, detection), block, client or self.client)
        results = []
        for i, data in enumerate(images):
            results.append(scan.check(f"messages[{i}].content[0]", data))
            if results[-1] == "blocked":
                break
        return scan, results

    def test_clear_ocr_without_data_is_clean_and_skips_vlm(self):
        image = png("clean")
        self.fake.set(image, [("Q3 revenue report", 0.98), ("Total: 120 orders", 0.95)])
        scan, results = self.scan(image)
        self.assertEqual(results, ["clean"])
        self.assertEqual(self.fake.calls, ["ocr"])
        self.assertEqual(scan.summary()["models"], {"ocr": "fake-ocr"})

    def test_ocr_finding_blocks_without_calling_vlm_even_with_low_score_regions(self):
        image = png("email")
        self.fake.set(image, [("Liên hệ an.nguyen@mail.example", 0.97), ("mờ", 0.2), ("", 0.0)],
                      vlm={"text": "", "legible": True, "sensitive": False})
        scan, results = self.scan(image, png("never-scanned"))
        self.assertEqual(results, ["blocked"])  # ảnh sau không quét: request đã bị chặn
        self.assertEqual(self.fake.calls, ["ocr"])
        self.assertEqual(scan.blocked_labels, {"EMAIL"})
        finding = scan.sess.findings[0]
        self.assertEqual((finding["label"], finding["action"], list(finding["fields"])),
                         ("EMAIL", "masked", ["messages[0].content[0]#ocr"]))
        self.assertNotIn("an.nguyen", json.dumps([scan.summary(), scan.sess.findings], ensure_ascii=False))

    def test_allow_labels_pass_but_block_labels_still_block(self):
        image = png("customer")
        self.fake.set(image, [("Khách Nguyễn Văn An, email an@mail.example", 0.99)],
                      vlm={"text": "Khách Nguyễn Văn An, email an@mail.example", "legible": True, "sensitive": False})
        scan, results = self.scan(image, allow=["CUSTOMER_NAME", "EMAIL"])
        self.assertEqual(results, ["clean"])
        self.assertEqual(scan.summary()["allowed"], {"CUSTOMER_NAME": 2, "EMAIL": 2})  # chữ OCR + bản chép VLM
        self.assertEqual({f["action"] for f in scan.sess.findings}, {"allowed"})
        scan, results = self.scan(image, allow=["CUSTOMER_NAME", "EMAIL"], block=["EMAIL"])
        self.assertEqual((results, scan.blocked_labels), (["blocked"], {"EMAIL"}))

    def test_vlm_runs_only_when_ocr_has_no_text_an_empty_region_or_a_low_score(self):
        cases = {
            "no_text": [],
            "empty_region": [("Hoá đơn", 0.99), ("  ", 0.9)],
            "low_score": [("Hoá đơn", 0.99), ("Ghi chú", 0.6)],
            # Điểm cao nhưng có dấu tiếng Việt: OCR hay rơi dấu ("Goi ch Lan"), nên vẫn cho VLM đọc lại.
            "vietnamese": [("Lich hen ngày mai", 0.99), ("Goi ch Lan", 0.996)],
        }
        for reason, regions in cases.items():
            with self.subTest(reason):
                image = png(reason)
                self.fake.set(image, regions, vlm={"text": "Hoá đơn tháng 5", "legible": True, "sensitive": False})
                self.fake.calls.clear()
                scan, results = self.scan(image)
                self.assertEqual((results, self.fake.calls), (["clean"], ["ocr", "vlm"]))
                self.assertEqual(scan.reasons, {reason: 1})

    def test_ocr_threshold_comes_from_policy_detection(self):
        image = png("threshold")
        self.fake.set(image, [("Notes", 0.6)], vlm={"text": "", "legible": False, "sensitive": False})
        self.assertEqual(self.scan(image, detection={"ocr_min_score": 0.5})[1], ["clean"])
        self.assertEqual(self.scan(image)[1], ["inconclusive"])  # mặc định 0.9 -> VLM -> không đọc rõ
        with self.assertRaises(ValueError):
            detection_config({"ocr_min_score": 1.5})

    def test_vlm_transcript_goes_through_the_detector(self):
        image = png("blurry-phone")
        self.fake.set(image, [("SĐT", 0.4)], vlm={"text": "SĐT 0912 345 678", "legible": True, "sensitive": False})
        scan, results = self.scan(image)
        self.assertEqual((results, scan.blocked_labels), (["blocked"], {"PHONE"}))
        self.assertEqual(list(scan.sess.findings[0]["fields"]), ["messages[0].content[0]#vlm"])

    def test_unreadable_sensitive_and_scanner_errors_are_inconclusive_never_clean(self):
        unreadable, document, ocr_down, vlm_down, bad_format = (png(n) for n in
                                                                 ("unreadable", "id-card", "ocr-500", "vlm-503", "bad"))
        self.fake.set(unreadable, [], vlm={"text": "", "legible": False, "sensitive": False})
        self.fake.set(document, [("CĂN CƯỚC", 0.5)], vlm={"text": "CĂN CƯỚC", "legible": True, "sensitive": True})
        self.fake.set(ocr_down, ocr_status=500)
        self.fake.set(vlm_down, [("x", 0.1)], vlm_status=503)
        self.fake.ocr[bad_format] = (200, {"model": "fake-ocr", "regions": [{"text": "x", "score": 7}]})
        scan, results = self.scan(unreadable, document, ocr_down, vlm_down, bad_format, None)
        self.assertEqual(results, ["inconclusive"] * 6)
        self.assertEqual(scan.reasons, {"no_text": 1, "vlm_unreadable": 1, "low_score": 2, "vlm_sensitive": 1,
                                        "ocr_error": 2, "vlm_error": 1, "unsupported": 1})
        self.assertEqual(scan.calls["errors"], 3)
        self.assertEqual(self.fake.calls, ["ocr", "vlm", "ocr", "vlm", "ocr", "ocr", "vlm", "ocr"])  # lỗi OCR: không gọi VLM

    def test_results_are_cached_by_image_hash_errors_are_not(self):
        image, broken = png("cached"), png("broken")
        self.fake.set(image, [], vlm={"text": "", "legible": True, "sensitive": False})
        self.scan(image, broken)
        self.fake.calls.clear()
        scan, results = self.scan(image, broken)  # lượt sau của hội thoại gửi lại cùng ảnh
        self.assertEqual(results, ["clean", "inconclusive"])
        self.assertEqual(self.fake.calls, ["ocr"])  # chỉ ảnh lỗi được gọi lại
        self.assertEqual(scan.calls["cached"], 2)

    def test_refuses_a_public_scanner_address_without_sending_the_image(self):
        client = VisionClient("http://8.8.8.8:9", timeout=1)
        with self.assertRaisesRegex(ValueError, "nội bộ"):
            client.ocr(png("x"))
        scan, results = self.scan(png("x"), client=client)
        self.assertEqual((results, scan.reasons), (["inconclusive"], {"ocr_error": 1}))
        self.assertFalse(VisionClient(None).enabled)


if __name__ == "__main__":
    unittest.main()
