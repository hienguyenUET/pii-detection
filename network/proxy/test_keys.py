"""Rule theo khoá JSON (keyrules.py, detector.MaskSession, pipeline): docs/design/2026-12-11-json-key-rules.md.

Không gọi NER / vision thật, không dùng database dept: rule đọc từ thư mục tạm (FileSource).
Chạy từ network/: uv run python -m unittest proxy.test_keys
"""
import json
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

from proxy import detector, keyrules, names, parsers, pipeline, rules_loader
from proxy.detector import Detector, MaskSession, find_blocked_keys
from proxy.ner.client import NerClient

CASES = json.loads((Path(__file__).parent / "testdata" / "selector_cases.json").read_text(encoding="utf-8"))
HOST, PATH = "api.anthropic.com", "/v1/messages"


class RecordingNer:
    """NER giả: ghi lại chữ được gửi, không tìm thấy gì."""
    enabled = True

    def __init__(self):
        self.texts = []

    def entities(self, text):
        self.texts.append(text)
        return "fake", [], False


def setUpModule():
    global _saved_ner
    _saved_ner, detector.NER = detector.NER, NerClient(None)


def tearDownModule():
    detector.NER = _saved_ner


class RulesDir:
    """Thư mục rule tạm (bản sao proxy/rules + policy.json) với keys.json / dictionary.json / policy tuỳ test."""

    def __init__(self, keys, terms=(), block_labels=(), allow_labels=()):
        self.tmp = tempfile.TemporaryDirectory()
        root = Path(self.tmp.name)
        self.data, self.rules = root / "data", root / "rules"
        self.data.mkdir()
        (self.data / "catalog.json").write_text("{}", encoding="utf-8")
        shutil.copytree(rules_loader.RULES_DIR, self.rules)
        (self.rules / "keys.json").write_text(json.dumps({"rules": list(keys)}, ensure_ascii=False), encoding="utf-8")
        (self.rules / "dictionary.json").write_text(json.dumps({"terms": list(terms)}, ensure_ascii=False),
                                                    encoding="utf-8")
        policy = json.loads(rules_loader.POLICY_FILE.read_text(encoding="utf-8"))
        policy["default"].update(block_labels=list(block_labels), allow_labels=list(allow_labels))
        self.policy = root / "policy.json"
        self.policy.write_text(json.dumps(policy, ensure_ascii=False), encoding="utf-8")
        source = rules_loader.FileSource(names.NameRules.from_config, self.rules, self.policy)
        self.det = Detector(self.data, self.rules, source=source)

    def close(self):
        self.tmp.cleanup()


def key_hits(sess: MaskSession) -> dict:
    return {field: f["label"] for f in sess.findings if f["method"] == "key" for field in f["fields"]}


class KeyNameTest(unittest.TestCase):
    def test_normalize_cases(self):
        for raw, expected in CASES["normalize"]:
            self.assertEqual(keyrules.norm_key(raw), expected, raw)

    def test_meta_lists_match_python(self):
        """Danh sách trong file ca kiểm thử (JS đọc) và Admin UI (/api/rules) phải là danh sách thật của Python."""
        self.assertEqual(CASES["meta"]["reserved"], sorted(keyrules.RESERVED))
        self.assertEqual(CASES["meta"]["skip_keys"], sorted(MaskSession.SKIP_KEYS))
        self.assertEqual(CASES["meta"]["skip_types"], sorted(MaskSession.SKIP_TYPES))
        self.assertEqual(CASES["meta"]["top_keys"], sorted(parsers.TECHNICAL_TOP_KEYS))
        self.assertEqual(keyrules.DETECTOR_SKIP_KEYS, MaskSession.SKIP_KEYS)
        self.assertEqual(keyrules.meta(), CASES["meta"])

    def test_parse_key(self):
        self.assertEqual(keyrules.parse_key("Customer.Name"), ("customer", "name"))
        self.assertEqual(keyrules.parse_key("employee_id"), ("employeeid",))
        for bad in ("name", "content", "messages.content", "a..b", ".a", "x", "", "a.b.c.d.e.f", "x" * 81, 3):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                keyrules.parse_key(bad)

    def test_rule_errors(self):
        for case in CASES["keys"]:
            if "error" in case:
                with self.subTest(case=case["name"]):
                    self.assertTrue(case["error"])
                    with self.assertRaises(ValueError):
                        rules_loader.parse_keys({"rules": case["rules"]})

    def test_seed_file_is_valid_and_secret_is_off(self):
        data = json.loads((rules_loader.RULES_DIR / "keys.json").read_text(encoding="utf-8"))
        rules = rules_loader.parse_keys(data)
        self.assertNotIn("key_secret", {r.rule for r in rules.rules})
        self.assertEqual(rules.match(("cmnd",)).label, "NATIONAL_ID")
        self.assertEqual(rules.match(("order", "customer", "name")).label, "PERSON_NAME")
        self.assertIsNone(rules.match(("name",)))

    def test_old_version_without_keys_section_still_parses(self):
        content = rules_loader.read_files(rules_loader.RULES_DIR, rules_loader.POLICY_FILE)
        content.pop("keys")
        snapshot = rules_loader.build_snapshot(content, names.NameRules.from_config)
        self.assertFalse(snapshot.key_rules)


class SharedCasesTest(unittest.TestCase):
    """Ca kiểm thử chung với bản JS của Admin UI (admin/ui/tests/selector.test.js)."""

    def test_key_cases(self):
        for case in CASES["keys"]:
            if "hits" not in case:
                continue
            with self.subTest(case=case["name"]):
                rules = RulesDir(case["rules"])
                try:
                    sess = rules.det.session()
                    sess.mask_fields(case["body"], parsers.text_fields(case["body"]))
                    self.assertEqual(key_hits(sess), case["hits"])
                finally:
                    rules.close()

    def test_parser_cases(self):
        for case in CASES["parsers"]:
            with self.subTest(case=case["name"]):
                if "selector" in case:
                    with self.assertRaises(ValueError):
                        parsers.parse_selector(case["selector"])
                    continue
                prompts, used = parsers.select_prompts(list(parsers.parse_parsers(case["parsers"]).values()),
                                                       case["body"])
                self.assertEqual(sorted(prompts) if prompts is not None else None, case["prompts"])
                self.assertEqual(list(used), case["used"])


class DetectorKeyTest(unittest.TestCase):
    KEYS = [{"label": "NATIONAL_ID", "rule": "k_id", "keys": ["cmnd"]},
            {"label": "EMAIL", "rule": "k_mail", "keys": ["email"]},
            {"label": "PERSON_NAME", "rule": "k_name", "keys": ["customer.name", "ho ten"]},
            {"label": "SECRET", "rule": "k_secret", "keys": ["password"], "action": "block"}]

    def make(self, **kw):
        rules = RulesDir(self.KEYS, **kw)
        self.addCleanup(rules.close)
        return rules

    def test_label_in_key_is_masked_even_when_regex_misses_it(self):
        body = {"messages": [{"role": "user", "content": "x"}], "customer": {"cmnd": "123456789", "name": "An"}}
        sess = self.make().det.session()
        out = sess.mask_fields(body, parsers.text_fields(body))
        self.assertEqual(out["customer"], {"cmnd": "[NATIONAL_ID_1]", "name": "[PERSON_NAME_1]"})
        self.assertEqual(body["customer"]["cmnd"], "123456789")  # body gốc không bị sửa
        self.assertEqual(sess.key_hits, 2)
        self.assertEqual(sess.masked, {"NATIONAL_ID": 1, "PERSON_NAME": 1})  # không đếm hai lần (session phụ)

    def test_same_value_same_placeholder_across_layers(self):
        body = {"note": "Liên hệ an@example.com", "contact": {"email": "an@example.com"}}
        out = self.make().det.session().mask_fields(body, ["note", "contact"])
        self.assertEqual(out, {"note": "Liên hệ [EMAIL_1]", "contact": {"email": "[EMAIL_1]"}})

    def test_tool_names_ids_and_roles_are_untouched(self):
        body = {"messages": [{"role": "assistant", "content": [
            {"type": "tool_use", "id": "toolu_1", "name": "lookup", "input": {"ho_ten": "Trần Văn Bình"}}]}]}
        out = self.make().det.session().mask_fields(body, ["messages"])
        block = out["messages"][0]["content"][0]
        self.assertEqual((block["type"], block["id"], block["name"]), ("tool_use", "toolu_1", "lookup"))
        self.assertEqual(block["input"], {"ho_ten": "[PERSON_NAME_1]"})
        self.assertEqual(out["messages"][0]["role"], "assistant")

    def test_keyword_block_inside_value_still_blocks_and_pass_does_not_win(self):
        terms = [{"label": "SECRET", "rule": "codename", "values": ["Sao Mai"], "action": "block"},
                 {"label": "PRODUCT", "rule": "cafe", "values": ["Smith Cafe"], "action": "pass"}]
        sess = self.make(terms=terms).det.session()
        out = sess.mask_fields({"x": {"ho_ten": "Sao Mai"}, "y": {"ho_ten": "Smith Cafe"}}, ["x", "y"])
        self.assertEqual(sess.blocked_rules, {"dictionary.json:codename"})
        self.assertEqual(out["y"]["ho_ten"], "[PERSON_NAME_2]")  # keyword pass không làm lọt giá trị khớp khoá

    def test_inner_labels_and_allow_labels(self):
        sess = self.make().det.session(allow_labels=["NATIONAL_ID"])
        out = sess.mask_fields({"x": {"cmnd": "001234567890", "ho_ten": "liên hệ an@example.com"}}, ["x"])
        self.assertEqual(out["x"]["cmnd"], "001234567890")  # nhãn trong allow_labels: gửi nguyên văn như regex
        self.assertEqual(out["x"]["ho_ten"], "[PERSON_NAME_1]")
        self.assertIn("EMAIL", sess.inner_labels)  # nhãn bên trong giá trị đã thay vẫn được biết (block_labels)

    def test_strict_session_masks_allowed_labels(self):
        rules = self.make()
        out = rules.det.session(strict=True).mask_fields({"x": {"cmnd": "123456789"}}, ["x"])
        self.assertEqual(out["x"]["cmnd"], "[NATIONAL_ID_1]")

    def test_prompt_scope_masks_each_value_once_and_ner_sees_placeholder(self):
        ner = RecordingNer()
        body = {"messages": [{"role": "user", "content": [{"type": "text", "text": "Hỏi giúp"}]},
                             {"role": "user", "content": [{"type": "tool_result", "tool_use_id": "t",
                                                           "content": "x"}]}],
                "variables": {"ho_ten": "Trần Văn Bình", "cmnd": 123456789}}
        prompts = frozenset({"messages[0].content[0]", "variables.ho_ten"})
        with patch.object(detector, "NER", ner):
            sess = self.make().det.session()
            out = sess.mask_fields(body, ["messages", "variables"], prompts)
        self.assertEqual(out["variables"], {"ho_ten": "[PERSON_NAME_1]", "cmnd": "[NATIONAL_ID_1]"})
        self.assertEqual(sess.key_hits, 2)
        self.assertNotIn("Trần Văn Bình", " ".join(ner.texts))  # giá trị khớp khoá không gửi NER

    def test_find_blocked_keys(self):
        rules = self.make().det.snapshot().key_rules
        self.assertEqual(find_blocked_keys(rules, {"cfg": {"password": "p@ss"}}, ["cfg"]), {"k_secret"})
        self.assertEqual(find_blocked_keys(rules, {"cfg": {"password": " "}, "b": {"password": [None, ""]}},
                                           ["cfg", "b"]), set())
        thinking = {"messages": [{"role": "assistant", "content": [{"type": "thinking", "password": "x"}]}]}
        self.assertEqual(find_blocked_keys(rules, thinking, ["messages"]), set())


class PipelineKeyTest(unittest.TestCase):
    """Luồng của inspector (pipeline.inspect) với bảng endpoint mẫu: /v1/messages của api.anthropic.com là Che PII."""

    def run_pipeline(self, body, **kw):
        rules = RulesDir(DetectorKeyTest.KEYS, **kw)
        self.addCleanup(rules.close)
        strict = []
        session = rules.det.session

        def recording(*args, **kwargs):
            strict.append(kwargs.get("strict", False))
            return session(*args, **kwargs)

        with patch.object(pipeline, "DETECTOR", rules.det), patch.object(rules.det, "session", recording):
            decision = pipeline.inspect(HOST, "POST", PATH, {}, json.dumps(body, ensure_ascii=False).encode())
        return decision, strict

    def test_masked_body_is_forwarded_with_key_findings(self):
        body = {"model": "x", "messages": [{"role": "user", "content": "Tra cứu"},
                                            {"role": "assistant", "content": [{"type": "tool_use", "id": "t", "name":
                                             "crm", "input": {"customer": {"name": "An", "cmnd": "123456789"}}}]}]}
        decision, _ = self.run_pipeline(body)
        self.assertEqual(decision.action, "forward")
        sent = json.loads(decision.body)
        self.assertEqual(sent["messages"][1]["content"][0]["input"]["customer"],
                         {"name": "[PERSON_NAME_1]", "cmnd": "[NATIONAL_ID_1]"})
        self.assertIn("key", {f["method"] for f in decision.trace["findings"]})
        mask = next(s for s in decision.trace["spans"] if s["name"] == "mask")
        self.assertEqual(mask["attributes"]["key_hits"], 2)
        self.assertNotIn("123456789", json.dumps(decision.trace, ensure_ascii=False))

    def test_block_rule_blocks_before_scanning(self):
        body = {"model": "x", "messages": [{"role": "user", "content": [
            {"type": "tool_result", "tool_use_id": "t", "content": "x"}]}], "config": {"password": "hunter2"}}
        decision, strict = self.run_pipeline(body)
        self.assertEqual((decision.action, decision.blocked_by), ("block", "key"))
        self.assertIn("k_secret", decision.reason)
        self.assertNotIn("hunter2", decision.reason)
        self.assertEqual(strict, [True])  # chỉ session che body cho trace, không quét để gửi
        self.assertNotIn("hunter2", json.dumps(decision.trace, ensure_ascii=False))

    def test_block_labels_see_labels_inside_replaced_values(self):
        body = {"model": "x", "messages": [{"role": "user", "content": "hi"}],
                "customer": {"ho_ten": "liên hệ an@example.com"}}
        decision, _ = self.run_pipeline(body, block_labels=["EMAIL"])
        self.assertEqual((decision.action, decision.blocked_by), ("block", "label"))


if __name__ == "__main__":
    unittest.main()
