"""Test mã KH / HĐ, ứng viên tên người (names.py) và lớp NER với service NER giả (không cần model).

Chạy từ network/: uv run python -m unittest proxy.test_names
"""
import json
import tempfile
import unittest
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from threading import Thread

from proxy import detector
from proxy.detector import Detector, detection_config
from proxy.ner.client import NerClient

CATALOG = {"customers": {"key": "customer_id", "columns": {
    "full_name": "CUSTOMER_NAME", "name_latin": "CUSTOMER_NAME", "name_kana": "CUSTOMER_NAME"}}}
CSV = ("customer_id,full_name,name_latin,name_kana\n"
       "KH001,Nguyễn Văn An,,\n"
       "KH002,Hồ Ngọc Lan,,\n"
       "KH003,山田 太郎,Yamada Taro,ヤマダ タロウ\n")


class FakeNer:
    """Service NER giả: trả span cho các chuỗi trong `spans` {chữ: (nhãn, điểm)}, ghi lại số lần được gọi."""

    def __init__(self):
        self.spans, self.calls, self.status, self.texts = {}, 0, 200, []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *_):
                pass

            def do_POST(self):
                fake.calls += 1
                texts = json.loads(self.rfile.read(int(self.headers["content-length"])))["texts"]
                fake.texts += texts
                found = [[{"start": i, "end": i + len(word), "label": label, "score": score}
                          for word, (label, score) in fake.spans.items()
                          for i in [text.find(word)] if i >= 0] for text in texts]
                data = json.dumps({"model": "fake-ner", "entities": found}).encode()
                self.send_response(fake.status)
                self.send_header("content-length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        Thread(target=self.server.serve_forever, daemon=True).start()
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class Base(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.tmp = tempfile.TemporaryDirectory()
        data = Path(cls.tmp.name)
        (data / "catalog.json").write_text(json.dumps(CATALOG), encoding="utf-8")
        (data / "customers.csv").write_text(CSV, encoding="utf-8")
        cls.det = Detector(data)
        cls.saved_ner = detector.NER
        detector.NER = NerClient(None)

    @classmethod
    def tearDownClass(cls):
        detector.NER = cls.saved_ner
        cls.tmp.cleanup()

    def mask(self, text, allow=(), detection=None):
        s = self.det.session(allow, detection)
        return s.mask_text(text), s


class IdTest(Base):
    def test_customer_and_contract_ids_without_data(self):
        out, s = self.mask("KH007, KH-120 và kh999 chưa trả HĐ2025-101 / HD2026-999. Mã KH01 quá ngắn, BKH0012 không phải.")
        self.assertEqual(out, "[CUSTOMER_ID_1], [CUSTOMER_ID_2] và [CUSTOMER_ID_3] chưa trả [CONTRACT_ID_1] / "
                              "[CONTRACT_ID_2]. Mã KH01 quá ngắn, BKH0012 không phải.")
        self.assertEqual({f["rule"] for f in s.findings}, {"customer_id", "contract_id"})


class NameCandidateTest(Base):
    """NER tắt: rule chắc chắn và rule dự phòng đều che (fail closed); cụm không khớp rule nào thì giữ."""

    def test_names_not_in_data(self):
        cases = {
            "Hôm qua anh Hiển gọi lại.": "Hôm qua anh [PERSON_NAME_1] gọi lại.",
            "Gửi cho Nguyễn Chí Hiển nhé.": "Gửi cho [PERSON_NAME_1] nhé.",
            "Khách Trần Thị Mai muốn đổi gói.": "Khách [PERSON_NAME_1] muốn đổi gói.",
            "Hiển ơi xem giúp.": "[PERSON_NAME_1] ơi xem giúp.",
            "Hỏi Mr. Smith và Tanaka-san.": "Hỏi Mr. [PERSON_NAME_1] và [PERSON_NAME_2]-san.",
            "田中さんと佐藤部長、ヤマダ様、林さん": "[PERSON_NAME_1]さんと[PERSON_NAME_2]部長、[PERSON_NAME_3]様、[PERSON_NAME_4]さん",
        }
        for text, expected in cases.items():
            with self.subTest(text=text):
                self.assertEqual(self.mask(text)[0], expected)

    def test_common_words_are_not_names(self):
        for text in ["Mở Trang chủ rồi vào mục Hà Lan.", "Hiển thị danh sách, an toàn là trên hết.",
                     "Trang này lỗi.", "Dùng Python, Docker Compose và Claude Code.",
                     "class UserService: return None  # TODO Fix Later", "gửi cho hiển bản mới",
                     "đường Lê Lợi, 56 Trần Hưng Đạo", "この仕様書をお客様に。皆さん、カスタマー様、同様に"]:
            with self.subTest(text=text):
                self.assertEqual(self.mask(text)[0], text)

    def test_short_name_reuses_full_name_placeholder(self):
        out, _ = self.mask("Nguyễn Chí Hiển đã ký. Hiển ơi gửi bản scan.")
        self.assertEqual(out, "[PERSON_NAME_1] đã ký. [PERSON_NAME_1] ơi gửi bản scan.")

    def test_rules_without_scores(self):
        out, s = self.mask("Anh Minh gửi Nguyễn Chí Hiển và Nguyen Van Binh, cc 鈴木部長.")
        self.assertEqual(out, "Anh [PERSON_NAME_1] gửi [PERSON_NAME_2] và [PERSON_NAME_3], cc [PERSON_NAME_4]部長.")
        self.assertEqual([f["rule"] for f in s.findings], ["name_honorific", "name_vn", "name_latin", "name_jp_title"])
        self.assertTrue(all("score" not in f for f in s.findings))
        # name_latin / name_jp_title là rule dự phòng: chỉ che vì chưa bật NER.
        self.assertEqual(dict(s.name_stats), {"masked": 2, "masked_without_ner": 2})

    def test_single_word_without_honorific_is_left_to_ner(self):
        for text in ["Hôm nay Lan gửi hợp đồng", "Cảm ơn anh. Có thể gửi lại không?", "Hỏi Smith nhé"]:
            with self.subTest(text=text):
                self.assertEqual(self.mask(text)[0], text)

    def test_allowed_value_is_not_rescanned(self):
        # Sale cho gửi CUSTOMER_NAME: tên đầy đủ đi nguyên văn, lớp ứng viên không che lại thành PERSON_NAME.
        out, s = self.mask("Nguyễn Văn An gọi, anh Hiển nghe.", allow=["CUSTOMER_NAME"])
        self.assertEqual(out, "Nguyễn Văn An gọi, anh [PERSON_NAME_1] nghe.")
        self.assertEqual(dict(s.allowed), {"CUSTOMER_NAME": 1})

    def test_detection_config(self):
        self.assertEqual(detection_config({"ner_min_score": 0.8}), {"ner_min_score": 0.8, "ocr_min_score": 0.9})
        with self.assertRaises(ValueError):
            detection_config({"ner_min_score": 2})
        with self.assertRaises(ValueError):
            detection_config({"name_mask_score": 0.7})  # ngưỡng điểm ứng viên tên đã bỏ
        with self.assertRaises(ValueError):
            detection_config({"unknown": 0.5})

    def test_private_use_characters_in_input_survive(self):
        text = "\U000F0000 anh Hiển \U000F0001"
        self.assertEqual(self.mask(text)[0], "\U000F0000 anh [PERSON_NAME_1] \U000F0001")


class NerTest(Base):
    def setUp(self):
        self.fake = FakeNer()
        detector.NER = NerClient(self.fake.url, timeout=5)

    def tearDown(self):
        detector.NER = NerClient(None)
        self.fake.close()

    def test_ner_finds_names_without_context(self):
        self.fake.spans = {"太郎": ("PERSON_NAME", 0.9), "25 Lý Thường Kiệt": ("ADDRESS", 0.8)}
        out, s = self.mask("太郎に送って。Giao tới 25 Lý Thường Kiệt.")
        self.assertEqual(out, "[PERSON_NAME_1]に送って。Giao tới [ADDRESS_1].")
        self.assertEqual({f["method"] for f in s.findings}, {"ner"})
        self.assertEqual([f["score"] for f in s.findings], [0.9, 0.8])  # confidence của model
        self.assertEqual(s.ner_stats.as_dict()["texts"], 1)
        # Bước con cho trace: các lớp theo thứ tự chạy; NER chỉ trả span, giá trị được che ở bước names.
        self.assertEqual([(name, hits) for name, _, hits in s.stages],
                         [("dictionary", 0), ("regex", 0), ("ner", 0), ("names", 2)])
        self.assertEqual(s.texts, 1)

    def test_fallback_rules_are_left_to_ner(self):
        # Bật NER: rule dự phòng (name_latin) không tự che, NER quyết; rule chắc chắn vẫn che.
        self.fake.spans = {"Nguyen Van Binh": ("PERSON_NAME", 0.9)}
        out, s = self.mask("Gửi Nguyen Van Binh, Le Van Tam và Mr. Jones.")
        self.assertEqual(out, "Gửi [PERSON_NAME_1], Le Van Tam và Mr. [PERSON_NAME_2].")
        self.assertEqual(dict(s.name_stats), {"masked": 1, "masked_with_ner": 1, "rejected_by_ner": 1})
        self.assertEqual([(f["method"], f["rule"]) for f in s.findings],
                         [("ner", "fake-ner"), ("regex", "name_honorific")])

    def test_fallback_rule_confirmed_by_low_score_ner(self):
        # NER thấy tên ở chỗ ứng viên dự phòng nhưng dưới ner_min_score: vẫn che cả ứng viên (rule + model cùng
        # thấy). Span NER dưới ngưỡng ở chỗ không có ứng viên thì vẫn bỏ qua.
        self.fake.spans = {"Van Binh": ("PERSON_NAME", 0.35), "Tam": ("PERSON_NAME", 0.35)}
        out, s = self.mask("Gửi Nguyen Van Binh và Le Van Hung, cc Tam.")
        self.assertEqual(out, "Gửi [PERSON_NAME_1] và Le Van Hung, cc Tam.")
        self.assertEqual(dict(s.name_stats), {"masked_with_ner": 1, "rejected_by_ner": 1})
        self.assertEqual([(f["method"], f["rule"]) for f in s.findings], [("regex", "name_latin")])
        self.assertTrue(all("score" not in f for f in s.findings))

    def test_low_score_ner_does_not_confirm_other_labels(self):
        # Chỉ span tên người xác nhận ứng viên tên; span địa chỉ điểm thấp trùng chỗ thì không.
        self.fake.spans = {"Nguyen Van Binh": ("ADDRESS", 0.35)}
        out, s = self.mask("Gửi Nguyen Van Binh nhé")
        self.assertEqual(out, "Gửi Nguyen Van Binh nhé")
        self.assertEqual(dict(s.name_stats), {"rejected_by_ner": 1})

    def test_low_score_and_lowercase_and_generic_are_ignored(self):
        self.fake.spans = {"Hiển": ("PERSON_NAME", 0.3), "self": ("PERSON_NAME", 0.9),
                           "khách hàng": ("PERSON_NAME", 0.9), "お客様": ("PERSON_NAME", 0.9)}
        text = "Hiển thị def get(self) cho khách hàng và お客様"
        self.assertEqual(self.mask(text)[0], text)

    def test_ner_span_touching_placeholder_is_dropped(self):
        # NER thấy placeholder / giá trị đã che như một tên: không che chồng lên, không làm hỏng placeholder.
        self.fake.spans = {"[CUSTOMER_NAME_1] Hiển": ("PERSON_NAME", 0.9)}
        out, _ = self.mask("gặp Nguyễn Văn An Hiển")
        self.assertEqual(out, "gặp [CUSTOMER_NAME_1] Hiển")

    def test_ner_sees_text_as_it_will_be_sent(self):
        seen = []
        original = NerClient._call

        def spy(client, text):
            seen.append(text)
            return original(client, text)
        NerClient._call = spy
        try:
            self.mask("Nguyễn Văn An, KH001 gọi")
        finally:
            NerClient._call = original
        self.assertEqual(seen, ["[CUSTOMER_NAME_1], [CUSTOMER_ID_1] gọi"])

    def test_honorifics_trimmed_from_ner_spans(self):
        self.fake.spans = {"chị Mai Anh": ("PERSON_NAME", 0.9), "鈴木部長と": ("PERSON_NAME", 0.9)}
        out, _ = self.mask("báo chị Mai Anh và 鈴木部長と相談")
        self.assertEqual(out, "báo chị [PERSON_NAME_1] và [PERSON_NAME_2]部長と相談")

    def test_span_cutting_a_word_snaps_to_word_edges(self):
        # Model tách từ sai: "1-1. M" (lấn sang chữ đầu của "Mở") -> lùi về ranh giới; "Nguy" -> nới ra hết từ.
        self.fake.spans = {"東京都港区1-1. M": ("ADDRESS", 0.9), "Nguy": ("PERSON_NAME", 0.9)}
        out, _ = self.mask("ở 東京都港区1-1. Mở cho Nguyên")
        self.assertEqual(out, "ở [ADDRESS_1]. Mở cho [PERSON_NAME_1]")

    def test_cache_avoids_second_call(self):
        self.fake.spans = {"太郎": ("PERSON_NAME", 0.9)}
        self.mask("太郎に送って")
        _, s = self.mask("太郎に送って")
        self.assertEqual(self.fake.calls, 1)
        self.assertEqual(s.ner_stats.as_dict()["cached"], 1)

    def test_ner_error_fails_closed(self):
        self.fake.status = 500
        with self.assertRaises(Exception):
            self.mask("太郎に送って")

    def test_ner_down_fails_closed(self):
        detector.NER = NerClient("http://127.0.0.1:9", timeout=1)
        with self.assertRaises(Exception):
            self.mask("太郎に送って")


class PromptScopeTest(Base):
    """Có parser prompt: NER chỉ chạy trên phần người dùng gõ, giá trị tìm được che lại ở phần khác."""

    def setUp(self):
        self.fake = FakeNer()
        detector.NER = NerClient(self.fake.url, timeout=5)

    def tearDown(self):
        detector.NER = NerClient(None)
        self.fake.close()

    BODY = {"model": "x", "instructions": "Liên hệ Sato khi cần.", "input": [
        {"role": "user", "content": [{"type": "input_text", "text": "<environment_context>Sato</environment_context>"}]},
        {"role": "user", "content": [{"type": "input_text", "text": "Gửi báo giá cho Tanaka Ichiro ở Shibuya 2-1"}]},
        {"type": "function_call_output", "call_id": "c1",
         "output": "owner: Tanaka Ichiro\naddr: Shibuya 2-1\nnote: Sato, Nguyen Van Binh, KH001 an@example.com"},
        {"role": "assistant", "content": [{"type": "output_text", "text": "Đã gửi cho tanaka ichiro"}]}]}

    def run_mask(self, prompts):
        self.fake.spans = {"Tanaka Ichiro": ("PERSON_NAME", 0.9), "Shibuya 2-1": ("ADDRESS", 0.9),
                           "Sato": ("PERSON_NAME", 0.9)}
        s = self.det.session()
        return s.mask_fields(self.BODY, ("instructions", "input"), prompts), s

    def test_ner_only_on_prompt_and_learned_values_masked_elsewhere(self):
        out, s = self.run_mask(frozenset({"input[1].content[0]"}))
        self.assertEqual(self.fake.texts, ["Gửi báo giá cho Tanaka Ichiro ở Shibuya 2-1"])  # chỉ prompt tới NER
        self.assertEqual(out["input"][1]["content"][0]["text"], "Gửi báo giá cho [PERSON_NAME_1] ở [ADDRESS_1]")
        # Ngoài prompt: giá trị NER đã che trong prompt được che lại với cùng placeholder; rule dự phòng luôn che
        # (Nguyen Van Binh); dictionary / regex vẫn chạy. "Sato" chỉ NER mới thấy, nằm ngoài prompt: giữ nguyên.
        self.assertEqual(out["input"][2]["output"],
                         "owner: [PERSON_NAME_1]\naddr: [ADDRESS_1]\nnote: Sato, [PERSON_NAME_2], "
                         "[CUSTOMER_ID_1] [EMAIL_1]")
        self.assertEqual(out["instructions"], "Liên hệ Sato khi cần.")
        self.assertEqual(out["input"][0], self.BODY["input"][0])
        # So khớp phân biệt hoa thường: chữ thường không phải cách viết tên đã gặp.
        self.assertEqual(out["input"][3]["content"][0]["text"], "Đã gửi cho tanaka ichiro")
        prompt = [(f["method"], f["rule"]) for f in s.findings if f["placeholder"] == "[PERSON_NAME_1]"]
        self.assertEqual(prompt, [("ner", "fake-ner"), ("ner", "prompt")])
        self.assertEqual(s.name_stats["masked_without_ner"], 1)
        self.assertEqual(self.BODY["input"][2]["output"].count("Tanaka"), 1)  # body gốc không bị sửa

    def test_without_prompts_ner_scans_everything(self):
        out, _ = self.run_mask(None)
        self.assertEqual(len(self.fake.texts), 5)
        self.assertEqual(out["instructions"], "Liên hệ [PERSON_NAME_1] khi cần.")

    def test_images_reuse_learned_values(self):
        _, s = self.run_mask(frozenset({"input[1].content[0]"}))
        calls = len(self.fake.texts)
        image = s.fork(ner=False)
        self.assertEqual(image.scan_text("Tanaka Ichiro / Shibuya 2-1", "ocr"), "[PERSON_NAME_1] / [ADDRESS_1]")
        self.assertEqual(len(self.fake.texts), calls)  # chữ của ảnh không gọi NER

    def test_short_single_word_names_are_not_learned(self):
        self.fake.spans = {"Lan": ("PERSON_NAME", 0.9)}
        body = {"input": [{"role": "user", "content": "Gửi Lan"}, {"type": "function_call_output", "output": "Lan"}]}
        out = self.det.session().mask_fields(body, ("input",), frozenset({"input[0].content"}))
        self.assertEqual(out["input"][0]["content"], "Gửi [PERSON_NAME_1]")
        self.assertEqual(out["input"][1]["output"], "Lan")


if __name__ == "__main__":
    unittest.main()
