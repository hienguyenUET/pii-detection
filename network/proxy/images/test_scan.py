"""Test quét và che ảnh (images/scan.py, images/client.py) với service OCR / VLM / redact giả, không cần model.

Chạy từ network/: uv run python -m unittest proxy.images.test_scan
"""
import ast
import copy
import base64
import json
import re
import tempfile
import unittest
from unittest import mock
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from proxy import detector
from proxy.detector import Detector, detection_config
from proxy.images.scan import (ImageScan, check_image_config, has_latin, image_blocks, image_data, image_limits,
                          replace_image, skeleton)
from proxy.ner.client import NerClient
from proxy.images.client import VisionClient
from proxy.rules_loader import build_snapshot
from proxy.names import NameRules

PNG = b"\x89PNG\r\n\x1a\n"


def png(name: str) -> bytes:
    return PNG + name.encode()


def b64(data: bytes) -> str:
    return base64.b64encode(data).decode()


class FakeVision:
    """Service ảnh giả: `ocr` / `vlm` = {bytes ảnh: (mã HTTP, payload)}; ảnh không có trong bảng -> 500.
    /redact trả PNG giả và ghi các ô vào `redactions` (`redact_status` != 200 -> lỗi). `calls` ghi endpoint quét đã
    gọi (không gồm /resize). /resize ghi giới hạn vào `resizes`, trả `resize[ảnh]` nếu có (đã thu nhỏ), không thì giữ
    nguyên ảnh; `resize_status` != 200 -> lỗi."""

    def __init__(self):
        self.ocr, self.vlm, self.calls, self.redactions, self.redact_status = {}, {}, [], [], 200
        self.resize, self.resizes, self.resize_status = {}, [], 200
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                kind = self.path.strip("/")
                body = json.loads(self.rfile.read(int(self.headers["content-length"])))
                image = base64.b64decode(body["image"])
                if kind == "resize":
                    fake.resizes.append(body["limits"])
                    out = fake.resize.get(image)
                    status, payload = fake.resize_status, {"model": "fake-resize", "resized": out is not None,
                                                           "width": 1, "height": 1, **({"image": b64(out)} if out else {})}
                    data = json.dumps(payload).encode()
                    self.send_response(status)
                    self.send_header("content-length", str(len(data)))
                    self.end_headers()
                    self.wfile.write(data)
                    return
                fake.calls.append(kind)
                if kind == "redact":
                    fake.redactions.append(body["boxes"])
                    status, payload = fake.redact_status, {"model": "fake-redact",
                                                           "image": b64(PNG + b"redacted:" + image)}
                else:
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
        """regions: [(chữ, điểm)] hoặc [(chữ, điểm, box)] hoặc [(chữ, điểm, box, từ)]; box mặc định là dòng thứ i,
        cao 30 px; từ: True = words_of(chữ, dòng thứ i)."""
        if regions is not None or ocr_status != 200:
            self.ocr[image] = (ocr_status, {"model": "fake-ocr", "regions": [
                {"text": r[0], "score": r[1], "box": r[2] if len(r) > 2 else [10, 10 + 40 * i, 400, 40 + 40 * i],
                 "words": words_of(r[0], i) if len(r) > 3 and r[3] is True else (r[3] if len(r) > 3 else None)}
                for i, r in enumerate(regions or [])]})
        if vlm is not None or vlm_status != 200:
            self.vlm[image] = (vlm_status, {"model": "fake-vlm", **(vlm or {})})

    def reset(self):
        self.calls.clear()
        self.redactions.clear()
        self.resizes.clear()
        self.redact_status = self.resize_status = 200

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def words_of(text: str, line: int) -> list[dict]:
    """Từ của một dòng như service trả: mỗi ký tự rộng 10 px từ x=10, khung từ nới thêm 10 px mỗi bên."""
    y0, y1 = 10 + 40 * line, 40 + 40 * line
    return [{"start": m.start(), "end": m.end(), "box": [max(10, 10 + 10 * m.start() - 10), y0,
                                                         min(400, 10 + 10 * m.end() + 10), y1]}
            for m in re.finditer(r"\S+", text)]


def vlm(text: str, legible=True, sensitive=False) -> dict:
    return {"text": text, "legible": legible, "sensitive": sensitive}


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
        self.assertEqual([path for path, _, _ in found], [
            "messages[0].content[1]", "messages[0].content[2]", "messages[0].content[3].content[0]",
            "messages[2].content[0]", "messages[2].content[1]", "messages[2].content[2]", "messages[2].content[3]"])
        self.assertEqual([data for _, data, _ in found], [image, None, None, image, None, None, image])
        self.assertIs(found[0][2], body[0]["content"][1])

    def test_replace_image_writes_png_in_each_api_shape_without_touching_shared_objects(self):
        shared = {"url": "data:image/jpeg;base64," + b64(b"\xff\xd8\xff"), "detail": "high"}
        blocks = [{"type": "image", "source": {"type": "base64", "media_type": "image/jpeg", "data": "x"}},
                  {"type": "input_image", "image_url": "data:image/jpeg;base64,x"},
                  {"type": "image_url", "image_url": shared}]
        for block in blocks:
            replace_image(block, PNG + b"new")
            self.assertEqual(image_data(block), PNG + b"new")
        self.assertEqual(blocks[0]["source"]["media_type"], "image/png")
        self.assertEqual(blocks[2]["image_url"]["detail"], "high")
        self.assertTrue(shared["url"].startswith("data:image/jpeg"))  # body gốc không bị sửa

    def test_latin_text_and_skeleton(self):
        self.assertTrue(has_latin("Goi ch Lan 0912 345 678"))
        self.assertTrue(has_latin("đ"))
        self.assertFalse(has_latin("山田太郎さん ０９０－４８２１"))
        self.assertEqual(skeleton("Gặp chị Lan, lúc 9 giờ!"), "gapchilanluc9gio")
        self.assertEqual(skeleton("Đơn"), "don")

    def test_webp_and_gif_are_images(self):
        webp = b"RIFF\x00\x00\x00\x00WEBPVP8 "
        for data in (webp, b"GIF89a...", b"\xff\xd8\xff\xe0"):
            block = {"type": "input_image", "image_url": "data:image/x;base64," + b64(data)}
            self.assertEqual(image_data(block), data)


class SeparationTest(unittest.TestCase):
    def test_image_code_does_not_import_ner(self):
        """NER chỉ cho chữ của body: code ảnh không import client NER (detector vẫn có NER cho phần chữ)."""
        for path in Path(__file__).resolve().parent.glob("*.py"):
            if path.name.startswith("test_"):  # test tắt NER thật cho phần chữ của request
                continue
            for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
                if isinstance(node, ast.Import):
                    names = [a.name for a in node.names]
                elif isinstance(node, ast.ImportFrom):
                    names = [node.module or ""] + [a.name for a in node.names]
                else:
                    continue
                with self.subTest(file=path.name, names=names):
                    self.assertFalse({"ner", "ner_client"} & {part for n in names for part in n.split(".")})


class ImageLimitsTest(unittest.TestCase):
    GPT = {"patch": 32, "sizes": {"low": {"max_edge": 512}, "high": {"max_edge": 2048, "max_patches": 2500},
                                  "auto": {"max_edge": 6000, "max_patches": 10000}}}

    def test_limits_follow_the_detail_of_each_image_block(self):
        cases = [({"type": "image", "source": {"type": "base64"}}, "auto"),       # Anthropic: không có detail
                 ({"type": "input_image", "image_url": "data:...", "detail": "low"}, "low"),   # Responses
                 ({"type": "image_url", "image_url": {"url": "data:...", "detail": "high"}}, "high"),  # Chat Completions
                 ({"type": "input_image", "image_url": "data:..."}, "auto")]
        for block, detail in cases:
            with self.subTest(block=block):
                self.assertEqual(image_limits(self.GPT, block), {**self.GPT["sizes"][detail], "patch": 32})
        # detail lạ, hoặc model không khai báo kích thước: không thu nhỏ (quét và gửi ảnh nguyên cỡ).
        self.assertIsNone(image_limits(self.GPT, {"type": "input_image", "detail": "original"}))
        self.assertIsNone(image_limits(None, {"type": "image"}))

    def test_bad_image_config_is_refused(self):
        check_image_config(self.GPT)
        for bad in (None, {}, {"patch": 32}, {"patch": 0, "sizes": {"auto": {"max_edge": 512}}},
                    {"patch": 32, "sizes": {}}, {"patch": 32, "sizes": {"auto": {"max_edge": 8}}},
                    {"patch": 32, "sizes": {"auto": {"max_edge": 512, "max_patches": 0}}},
                    {"patch": 32, "sizes": {"auto": {"max_edge": 512, "extra": 1}}}, {"patch": 32, "x": 1, "sizes": {}}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                check_image_config(bad)

    def test_replaced_image_keeps_its_own_media_type(self):
        jpeg = b"\xff\xd8\xff" + b"small"
        anthropic = {"type": "image", "source": {"type": "base64", "media_type": "image/png", "data": b64(png("a"))}}
        responses = {"type": "input_image", "image_url": "data:image/png;base64," + b64(png("a"))}
        replace_image(anthropic, jpeg)
        replace_image(responses, jpeg)
        self.assertEqual(anthropic["source"], {"type": "base64", "media_type": "image/jpeg", "data": b64(jpeg)})
        self.assertEqual(responses["image_url"], "data:image/jpeg;base64," + b64(jpeg))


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
        self.fake.reset()
        self.client = VisionClient(self.fake.url, timeout=5)

    def scan(self, *images, allow=(), block=(), detection=None, client=None, sess=None):
        scan = ImageScan(sess or self.det.session(allow, detection), block, client or self.client)
        results = []
        for i, data in enumerate(images):
            results.append(scan.check(f"messages[{i}].content[0]", data))
            if results[-1][0] == "blocked":
                break
        return scan, results

    def scoped_session(self, terms):
        content = copy.deepcopy(self.det.snapshot().content)
        content["dictionary"]["terms"] = terms
        snapshot = build_snapshot(content, NameRules.from_config, require_policy=False)
        return self.det.session(snapshot=snapshot)

    def test_ocr_and_vlm_apply_their_own_and_shared_rules(self):
        sess = self.scoped_session([
            {"label": label, "rule": source, "values": [value], "applies_to": [source]}
            for source, label, value in [("ner", "TEXT_ONLY", "本文専用"), ("ocr", "OCR_ONLY", "光学専用"),
                                         ("vlm", "VLM_ONLY", "視覚専用")]] + [
            {"label": "SHARED", "rule": "shared", "values": ["共通機密"]}])
        text = "本文専用 光学専用 視覚専用 共通機密"
        image = png("scoped")
        self.fake.set(image, [(text, 0.5)], vlm(text))
        scan, results = self.scan(image, sess=sess)
        self.assertEqual(results[0][0], "masked")
        self.assertEqual(dict(sess.masked), {"OCR_ONLY": 1, "VLM_ONLY": 1, "SHARED": 1})
        self.assertEqual({f["fields"][0].split("#")[-1] for f in sess.findings}, {"ocr", "vlm"})

    def test_recheck_keeps_vlm_only_rules_when_ocr_reads_residue(self):
        sess = self.scoped_session([
            {"label": "SECRET", "rule": "vlm_secret", "values": ["視覚機密"], "applies_to": ["vlm"]}])
        image = png("vlm-residue")
        self.fake.set(image, [("視覚機密", 0.5, [10, 10, 400, 40], True)], vlm("視覚機密"))
        self.fake.set(PNG + b"redacted:" + image, [("視覚機密", 0.99)])
        scan, results = self.scan(image, sess=sess)
        self.assertEqual(results[0][0], "masked")
        self.assertEqual(scan.reasons["word_fallback"], 1)
        self.assertEqual(len(self.fake.redactions), 2)

    def test_clear_non_latin_ocr_without_data_is_clean_and_skips_vlm(self):
        image = png("clean")
        self.fake.set(image, [("第3四半期の売上報告", 0.98), ("合計 120 件", 0.95)])
        scan, results = self.scan(image)
        self.assertEqual(results, [("clean", None)])
        self.assertEqual(self.fake.calls, ["ocr"])
        self.assertEqual(scan.summary()["models"], {"resize": "fake-resize", "ocr": "fake-ocr"})

    def test_data_found_by_ocr_is_covered_on_its_line_with_the_request_placeholders(self):
        image = png("phone")
        self.fake.set(image, [("明日の予定", 0.99), ("電話 090-4821-3307", 0.99, [5, 50, 300, 80])])
        sess = self.det.session()
        self.assertEqual(sess.mask_text("Số 090-4821-3307"), "Số [PHONE_1]")  # phần chữ của request đi trước
        scan, results = self.scan(image, sess=sess)
        self.assertEqual(results, [("masked", PNG + b"redacted:" + image)])
        self.assertEqual(self.fake.calls, ["ocr", "redact"])  # OCR đủ chắc, không có chữ Latin: không gọi VLM
        self.assertEqual(self.fake.redactions, [[{"box": [5, 50, 300, 80], "text": "[PHONE_1]"}]])
        self.assertEqual(scan.summary()["regions_masked"], 1)
        finding = next(f for f in sess.findings if "#ocr" in next(iter(f["fields"])))
        self.assertEqual((finding["label"], finding["placeholder"]), ("PHONE", "[PHONE_1]"))

    def test_latin_text_goes_to_vlm_and_its_lines_are_matched_to_ocr_regions(self):
        image = png("name")
        # OCR làm rơi dấu: tên "chị Lan" lọt detector; VLM đọc đúng dấu.
        self.fake.set(image, [("Lch hn ngày mai", 1.0), ("Gp ch Lan lúc 9 gi", 0.999)],
                      vlm=vlm("Lịch hẹn ngày mai\nGặp chị Lan lúc 9 giờ"))
        scan, results = self.scan(image)
        self.assertEqual(results[0][0], "masked")
        self.assertEqual(self.fake.calls, ["ocr", "vlm", "redact"])
        self.assertEqual(self.fake.redactions, [[{"box": [10, 50, 400, 80], "text": "[PERSON_NAME_1]"}]])
        self.assertEqual(scan.reasons, {"latin_text": 1})

    def test_a_vlm_line_split_over_two_ocr_regions_covers_both(self):
        image = png("split")
        self.fake.set(image, [("Gọi chị Lan", 0.99), ("0912 345 678", 0.99)],
                      vlm=vlm("Gọi chị Lan 0912 345 678"))
        scan, results = self.scan(image)
        self.assertEqual(results[0][0], "masked")
        boxes = self.fake.redactions[0]
        self.assertEqual([b["box"] for b in boxes], [[10, 10, 400, 40], [10, 50, 400, 80]])
        self.assertIn("[PHONE_1]", boxes[1]["text"])

    def test_data_that_cannot_be_located_blocks_instead_of_being_sent(self):
        no_text, no_box, broken = png("no-text"), png("no-box"), png("redact-fails")
        self.fake.set(no_text, [], vlm=vlm("SĐT 0912 345 678"))
        self.fake.set(no_box, [("電話 090-4821-3307", 0.99, None)])
        self.fake.set(broken, [("電話 090-4821-3307", 0.99)])
        for image, reason in ((no_text, "unlocated"), (no_box, "no_box"), (broken, "redact_error")):
            with self.subTest(reason):
                self.fake.redact_status = 500 if reason == "redact_error" else 200
                scan, results = self.scan(image)
                self.assertEqual(results, [("blocked", None)])
                self.assertEqual((scan.reasons[reason], scan.unmaskable, scan.blocked_labels), (1, {"PHONE"}, set()))
                self.assertTrue(scan.blocked)

    def test_ocr_data_is_covered_word_by_word_and_the_masked_image_is_read_again(self):
        image = png("word")
        redacted = PNG + b"redacted:" + image
        self.fake.set(image, [("電話 090-4821-3307 まで", 0.99, [10, 10, 400, 40], True)])
        self.fake.set(redacted, [("電話 [PHONE_1] まで", 0.99)])  # OCR đọc lại ảnh đã che: không còn dữ liệu
        scan, results = self.scan(image)
        self.assertEqual(results, [("masked", redacted)])
        self.assertEqual(self.fake.calls, ["ocr", "redact", "ocr"])
        self.assertEqual(self.fake.redactions, [[{"box": [30, 10, 180, 40], "text": "[PHONE_1]", "pad_x": False}]])
        self.assertEqual((scan.summary()["covered"], scan.reasons), ({"word": 1}, {}))

    def test_a_vlm_value_is_mapped_to_its_ocr_word_even_when_ocr_dropped_marks(self):
        image = png("vlm-word")
        self.fake.set(image, [("Lch hn ngày mai", 1.0, [10, 10, 400, 40], True), ("Gp ch Lan lúc 9 gi", 0.999, [10, 50, 400, 80], True)],
                      vlm=vlm("Lịch hẹn ngày mai\nGặp chị Lan lúc 9 giờ"))
        self.fake.set(PNG + b"redacted:" + image, [("Lch hn ngày mai", 1.0), ("Gp ch [PERSON_NAME_1] lúc 9 gi", 0.99)])
        scan, results = self.scan(image)
        self.assertEqual(results[0][0], "masked")
        # "Lan" là ký tự 6..9 của dòng OCR thứ hai: khung từ 60..110, nới tới hết khoảng trắng hai bên.
        self.assertEqual(self.fake.redactions, [[{"box": [60, 50, 110, 80], "text": "[PERSON_NAME_1]", "pad_x": False}]])

    def test_word_masking_falls_back_to_the_whole_line_when_the_check_still_finds_data(self):
        image, check_fails = png("still-visible"), png("check-error")
        for target, after in ((image, [("電話 090-4821-3307", 0.99)]), (check_fails, None)):
            with self.subTest(after=after):
                self.fake.set(target, [("電話 090-4821-3307 まで", 0.99, [10, 10, 400, 40], True)])
                if after:
                    self.fake.set(PNG + b"redacted:" + target, after)
                self.fake.reset()
                scan, results = self.scan(target)
                self.assertEqual(results[0][0], "masked")
                self.assertEqual(self.fake.calls, ["ocr", "redact", "ocr", "redact"])
                self.assertEqual([b["box"] for b in self.fake.redactions[1]], [[10, 10, 400, 40]])
                self.assertEqual((scan.reasons, scan.summary()["covered"]), ({"word_fallback": 1}, {"line": 1}))

    def stub_ner(self):
        """NER giả đang bật, không thấy tên nào; đếm số lần gọi, fail = service lỗi."""
        class StubNer:
            enabled, calls, fail = True, 0, False

            def entities(self, text):
                self.calls += 1
                if self.fail:
                    raise RuntimeError("ner lỗi")
                return "stub-ner", [], False

        saved, detector.NER = detector.NER, StubNer()
        self.addCleanup(setattr, detector, "NER", saved)
        return detector.NER

    def test_images_never_call_ner_and_fallback_name_rules_always_mask_there(self):
        ner = self.stub_ner()
        sess = self.det.session()
        # Phần chữ: NER bật, không thấy tên -> rule dự phòng (林さん) không che.
        self.assertEqual(sess.mask_text("林さんに連絡"), "林さんに連絡")
        self.assertEqual(ner.calls, 1)
        image = png("fallback")
        self.fake.set(image, [("林さんに連絡 090-4821-3307", 0.99, [10, 10, 400, 40], True)])
        self.fake.set(PNG + b"redacted:" + image, [("[PERSON_NAME_1] [PHONE_1]", 0.99)])
        scan, results = self.scan(image, sess=sess)
        self.assertEqual(results[0][0], "masked")
        self.assertEqual(ner.calls, 1)  # ảnh (cả lần kiểm tra lại) không gọi NER
        self.assertEqual({f["label"] for f in sess.findings if any("#ocr" in k for k in f["fields"])},
                         {"PERSON_NAME", "PHONE"})
        self.assertEqual(scan.layers.names["masked_without_ner"], 1)

    def test_a_failing_ner_does_not_stop_images_from_being_masked(self):
        ner = self.stub_ner()
        ner.fail = True
        image = png("ner-down")
        self.fake.set(image, [("電話 090-4821-3307", 0.99, [10, 10, 400, 40], True)])
        self.fake.set(PNG + b"redacted:" + image, [("電話 [PHONE_1]", 0.99)])
        sess = self.det.session()
        scan, results = self.scan(image, sess=sess)
        self.assertEqual(results[0][0], "masked")
        self.assertEqual(ner.calls, 0)
        with self.assertRaises(RuntimeError):  # chữ của body vẫn cần NER: lỗi -> request bị chặn (fail closed)
            sess.mask_text("Gặp Tanaka")

    def test_the_check_covers_the_whole_line_when_any_rule_still_finds_a_name(self):
        for left, fallback in (("担当 [PERSON_NAME_1] まで", False), ("担当 [PERSON_NAME_1] 中さん まで", True)):
            with self.subTest(left=left):
                image = png(left)
                self.fake.set(image, [("担当 田中さん まで", 0.99, [10, 10, 400, 40], True)])
                self.fake.set(PNG + b"redacted:" + image, [(left, 0.99)])
                scan, results = self.scan(image)
                self.assertEqual(results[0][0], "masked")
                self.assertEqual(scan.summary()["covered"], {"line": 1} if fallback else {"word": 1})

    def test_the_detector_on_images_is_timed_apart_from_the_text_of_the_request(self):
        ner = self.stub_ner()
        image = png("timed")
        self.fake.set(image, [("電話 090-4821-3307 まで", 0.99, [10, 10, 400, 40], True)])
        self.fake.set(PNG + b"redacted:" + image, [("電話 [PHONE_1] まで", 0.99)])
        sess = self.det.session()
        scan, results = self.scan(image, sess=sess)
        self.assertEqual(results[0][0], "masked")
        self.assertEqual({k: scan.calls[k] for k in ("ocr", "redact", "recheck_ocr")},
                         {"ocr": 1, "redact": 1, "recheck_ocr": 1})
        self.assertEqual(ner.calls, 0)
        self.assertIsNone(sess.ner_stats.as_dict())
        self.assertEqual([name for name, _, _ in scan.layers.stages], ["dictionary", "regex", "names"])
        self.assertEqual((scan.layers.texts, scan.rechecks.texts), (1, 1))
        summary = scan.summary()
        self.assertNotIn("ner", summary)
        self.assertEqual(summary["recheck"], {"runs": 1, "failed": 0, "ms": summary["recheck"]["ms"]})

    def test_data_seen_by_both_ocr_and_vlm_is_counted_once_per_place_on_the_image(self):
        for lines, expected in ((["Call 0912 345 678"], 1), (["Call 0912 345 678", "Again 0912 345 678"], 2)):
            with self.subTest(lines=len(lines)):
                image = png(f"count-{len(lines)}")
                self.fake.set(image, [(line, 0.99) for line in lines], vlm=vlm("\n".join(lines)))
                scan, results = self.scan(image)
                self.assertEqual(results[0][0], "masked")
                self.assertEqual(scan.sess.masked, {"PHONE": expected})
                phone = [f for f in scan.sess.findings if f["label"] == "PHONE"]
                self.assertEqual(sum(f["count"] for f in phone), expected)
                self.assertEqual({p.split("#")[1] for f in phone for p in f["fields"]} >= {"ocr"}, True)

    def test_block_labels_still_block_without_calling_the_vlm(self):
        image = png("card")
        self.fake.set(image, [("Card 4111 1111 1111 1111", 0.99)], vlm=vlm("Card 4111 1111 1111 1111"))
        scan, results = self.scan(image, block=["CREDIT_CARD"])
        self.assertEqual((results, scan.blocked_labels), ([("blocked", None)], {"CREDIT_CARD"}))
        self.assertEqual(self.fake.calls, ["ocr"])

    def test_keyword_actions_on_the_image(self):
        sess = self.scoped_session([{"label": "SECRET", "rule": "secret", "values": ["極秘計画"], "action": "block"},
                                    {"label": "PRODUCT", "rule": "product", "values": ["公開製品"], "action": "pass"}])
        image = png("keyword-pass")
        self.fake.set(image, [("公開製品 のご案内", 0.99)], vlm=vlm("公開製品 のご案内"))
        scan, results = self.scan(image, sess=sess)
        self.assertEqual((results[0][0], scan.blocked_rules), ("clean", set()))
        self.assertEqual(dict(scan.sess.allowed), {"PRODUCT": 1})
        image = png("keyword-block")
        self.fake.set(image, [("極秘計画 の資料", 0.99)], vlm=vlm("極秘計画 の資料"))
        scan, results = self.scan(image, sess=sess.sibling())
        self.assertEqual((results, scan.blocked_rules), ([("blocked", None)], {"dictionary.json:secret"}))
        self.assertTrue(scan.blocked)

    def test_allow_labels_stay_visible_on_the_image(self):
        image = png("customer")
        text = "Khách Nguyễn Văn An, email an@mail.example"
        self.fake.set(image, [(text, 0.99)], vlm=vlm(text))
        scan, results = self.scan(image, allow=["CUSTOMER_NAME", "EMAIL"])
        self.assertEqual(results, [("clean", None)])
        self.assertEqual({f["action"] for f in scan.sess.findings}, {"allowed"})
        self.assertNotIn("redact", self.fake.calls)

    def test_vlm_runs_only_when_ocr_has_no_text_an_empty_region_a_low_score_or_latin_text(self):
        cases = {
            "no_text": [],
            "empty_region": [("請求書", 0.99), ("  ", 0.9)],
            "low_score": [("請求書", 0.99), ("備考", 0.6)],
            "latin_text": [("Invoice", 0.99)],
        }
        for reason, regions in cases.items():
            with self.subTest(reason):
                image = png(reason)
                self.fake.set(image, regions, vlm=vlm("Invoice 請求書"))
                self.fake.reset()
                scan, results = self.scan(image)
                self.assertEqual((results, self.fake.calls), ([("clean", None)], ["ocr", "vlm"]))
                self.assertEqual(scan.reasons, {reason: 1})

    def test_ocr_threshold_comes_from_policy_detection(self):
        image = png("threshold")
        self.fake.set(image, [("備考", 0.6)], vlm=vlm("", legible=False))
        self.assertEqual(self.scan(image, detection={"ocr_min_score": 0.5})[1], [("clean", None)])
        self.assertEqual(self.scan(image)[1], [("inconclusive", None)])  # mặc định 0.9 -> VLM -> không đọc rõ
        with self.assertRaises(ValueError):
            detection_config({"ocr_min_score": 1.5})

    def test_unreadable_sensitive_and_scanner_errors_are_inconclusive_never_clean(self):
        unreadable, document, ocr_down, vlm_down, bad_format = (png(n) for n in
                                                                 ("unreadable", "id-card", "ocr-500", "vlm-503", "bad"))
        self.fake.set(unreadable, [], vlm=vlm("", legible=False))
        self.fake.set(document, [("CĂN CƯỚC", 0.5)], vlm=vlm("CĂN CƯỚC", sensitive=True))
        self.fake.set(ocr_down, ocr_status=500)
        self.fake.set(vlm_down, [("x", 0.1)], vlm_status=503)
        self.fake.ocr[bad_format] = (200, {"model": "fake-ocr", "regions": [{"text": "x", "score": 7}]})
        scan, results = self.scan(unreadable, document, ocr_down, vlm_down, bad_format, None)
        self.assertEqual(results, [("inconclusive", None)] * 6)
        self.assertEqual(scan.reasons, {"no_text": 1, "vlm_unreadable": 1, "low_score": 2, "vlm_sensitive": 1,
                                        "ocr_error": 2, "vlm_error": 1, "unsupported": 1})
        self.assertEqual(scan.calls["errors"], 3)
        self.assertEqual(self.fake.calls, ["ocr", "vlm", "ocr", "vlm", "ocr", "ocr", "vlm", "ocr"])  # lỗi OCR: không gọi VLM

    def test_inconclusive_image_is_still_masked_where_data_was_found(self):
        image = png("partly-read")
        self.fake.set(image, [("電話 090-4821-3307", 0.99), ("?", 0.2)], vlm_status=503)
        scan, results = self.scan(image)
        self.assertEqual(results, [("inconclusive", PNG + b"redacted:" + image)])
        self.assertEqual(scan.reasons, {"low_score": 1, "vlm_error": 1})

    def test_results_are_cached_by_image_hash_errors_are_not(self):
        image, broken = png("cached"), png("broken")
        self.fake.set(image, [("電話 090-4821-3307", 0.99)])
        self.scan(image, broken)
        self.fake.reset()
        scan, results = self.scan(image, broken)  # lượt sau của hội thoại gửi lại cùng ảnh
        self.assertEqual([status for status, _ in results], ["masked", "inconclusive"])
        self.assertEqual(self.fake.calls, ["ocr"])  # chỉ ảnh lỗi được gọi lại; OCR và ảnh đã che lấy từ cache
        self.assertEqual(self.fake.resizes, [])  # bước chuẩn bị ảnh của cả hai ảnh cũng lấy từ cache
        self.assertEqual(scan.calls["cached"], 4)  # resize của 2 ảnh + OCR và redact của ảnh đọc được

    def test_the_shrunk_image_is_the_one_scanned_redacted_and_sent(self):
        limits = {"max_edge": 1568, "max_patches": 1568, "patch": 28}
        clean, leaked = png("big-clean"), png("big-leaked")
        small_clean, small_leaked = b"\xff\xd8\xff" + b"small-clean", png("small-leaked")
        self.fake.resize.update({clean: small_clean, leaked: small_leaked})
        # Chỉ ảnh đã thu nhỏ có kết quả OCR: gọi OCR với ảnh gốc sẽ lỗi (500).
        self.fake.set(small_clean, [("第3四半期の売上報告", 0.98)])
        self.fake.set(small_leaked, [("電話 090-4821-3307", 0.99)])
        scan = ImageScan(self.det.session(), [], self.client)
        clean_result = scan.check("messages[0].content[0]", clean, limits)
        leaked_result = scan.check("messages[1].content[0]", leaked, limits)
        self.assertEqual(clean_result, ("clean", small_clean))  # ảnh sạch cũng gửi bản đã quét
        self.assertEqual(leaked_result, ("masked", PNG + b"redacted:" + small_leaked))
        self.assertEqual(self.fake.resizes, [limits, limits])
        self.assertEqual(scan.summary()["resized"], 2)

    def test_an_image_already_small_enough_is_sent_unchanged(self):
        image = png("fits")
        self.fake.set(image, [("第3四半期の売上報告", 0.98)])
        scan, results = self.scan(image)
        self.assertEqual(results, [("clean", None)])
        self.assertEqual((self.fake.resizes, scan.summary()["resized"]), ([None], 0))

    def test_a_failed_or_bad_resize_is_inconclusive_and_nothing_is_scanned(self):
        image, gif = png("resize-fails"), png("resize-gif")
        self.fake.set(image, [("電話 090-4821-3307", 0.99)])
        self.fake.resize[gif] = b"GIF89a" + b"x"  # service trả ảnh không phải PNG / JPEG
        for target, status in ((image, 500), (gif, 200)):
            with self.subTest(status=status):
                self.fake.reset()
                self.fake.resize_status = status
                scan, results = self.scan(target)
                self.assertEqual(results, [("inconclusive", None)])
                self.assertEqual((scan.reasons, self.fake.calls), ({"resize_error": 1}, []))

    def test_refuses_a_public_scanner_address_without_sending_the_image(self):
        client = VisionClient("http://8.8.8.8:9", timeout=1)
        with self.assertRaisesRegex(ValueError, "nội bộ"):
            client.ocr(png("x"))
        scan, results = self.scan(png("x"), client=client)
        # Bước đầu tiên (chuẩn bị ảnh) đã bị từ chối: không có gì được gửi đi, ảnh chưa kết luận.
        self.assertEqual((results, dict(scan.reasons)), ([("inconclusive", None)], {"resize_error": 1}))
        self.assertFalse(VisionClient(None).enabled)

    def test_client_rejects_bad_boxes(self):
        image = png("bad-box")
        self.fake.ocr[image] = (200, {"model": "fake-ocr", "regions": [{"text": "x", "score": 0.9, "box": [5, 5, 1, 9]}]})
        with self.assertRaisesRegex(ValueError, "toạ độ"):
            self.client.ocr(image)


if __name__ == "__main__":
    unittest.main()
