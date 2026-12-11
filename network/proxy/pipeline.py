"""Lõi quyết định cho một request trên host được giải mã: che / cho qua / chặn. Không phụ thuộc mitmproxy.

Chạy trong inspector (inspector.py); adapter gửi host, method, path và body đã giải nén, nhận lại Decision
(inspection.py):
    forward  gửi đi (body None = giữ nguyên, bytes = body đã che)
    block    không gửi gì, trả lỗi cho client (status, kind, reason theo kiểu API của endpoint)
    ignore   host không có trong bảng endpoint (HTTP thường tới host khác): không xem, không ghi

Quyết định theo bảng endpoint của version policy đang kích hoạt (endpoints.py); mọi lớp che của một request dùng cùng
version. Mọi lỗi (kho policy, parser, detector, models.json, OCR / VLM) -> block (fail closed).

Dữ liệu chưa che chỉ nằm trong bộ nhớ của request đang xử lý. Audit / trace chỉ có body đã che; request bị chặn sau
khi quét thì trace lưu bản che hết mọi nhãn; endpoint "pass" không lưu body (nội dung chưa quét).
"""
import json
import os
import time
import uuid
from collections import Counter
from pathlib import Path

try:
    from . import database, parsers
    from .images import scan as images
    from .detector import Detector, MaskSession, NerUnavailable
    from .inspection import Decision, ms, new_trace
    from .policy_store import PolicyStore
    from .seen import body_keys
except ImportError:
    import database
    from images import scan as images
    import parsers
    from detector import Detector, MaskSession, NerUnavailable
    from inspection import Decision, ms, new_trace
    from policy_store import PolicyStore
    from seen import body_keys

ROOT = Path(__file__).resolve().parent.parent  # network/
MODELS_FILE = ROOT / "proxy" / "models.json"  # giới hạn ảnh theo model, đọc lại mỗi request
DATA_DIR = Path(os.environ.get("PROXY_DATA_DIR", ROOT / "data"))
POLICY = PolicyStore(database.DB)  # schema policy trong Postgres (PROXY_DATABASE_URL / secrets/database.url)
DETECTOR = Detector(DATA_DIR, source=POLICY)
DEPARTMENT = "default"  # chưa xác thực người dùng / thiết bị: mọi request dùng policy default
# Khối chứa tệp / ảnh / âm thanh: nội dung là base64, URL hoặc file id, detector không quét được.
UNSCANNED_TYPES = {"image", "document", "input_image", "input_file", "input_audio", "image_url", "file"}


def load_models() -> dict:
    config = json.loads(MODELS_FILE.read_text(encoding="utf-8"))
    default = config["defaultEffort"]
    for model, conf in config["models"].items():
        if conf["provider"] not in ("anthropic", "openai") or default not in conf["efforts"]:
            raise ValueError(f"models.json: {model} sai provider hoặc không hỗ trợ defaultEffort {default}")
        if "image" in conf:
            try:
                images.check_image_config(conf["image"])
            except ValueError as error:
                raise ValueError(f"models.json: {model}: {error}") from None
    return config


def image_config(provider: str, model) -> dict | None:
    """models.json "image" của model trong body; None nếu không có / khác provider: ảnh không bị thu nhỏ."""
    conf = load_models()["models"].get(model) if isinstance(model, str) else None
    return conf.get("image") if conf and conf["provider"] == provider else None


def last_user_text(body: dict, limit: int = 300) -> str:
    """Câu hỏi cuối của user: messages (Anthropic, Chat Completions) hoặc input (Responses)."""
    if isinstance(body.get("input"), str):
        return body["input"][:limit]
    for msg in reversed(body.get("messages") or body.get("input") or []):
        if not isinstance(msg, dict) or msg.get("role") != "user":
            continue
        content = msg.get("content")
        if isinstance(content, str):
            return content[:limit]
        if not isinstance(content, list):
            continue
        texts = [b.get("text", "") for b in content if isinstance(b, dict) and b.get("type") in ("text", "input_text")]
        if texts:
            return " ".join(texts)[:limit]
    return ""


def unscanned_files(obj) -> int:
    """Số khối tệp trong body (cả lịch sử) mà proxy gửi đi nguyên văn."""
    if isinstance(obj, list):
        return sum(map(unscanned_files, obj))
    if not isinstance(obj, dict) or obj.get("type") in MaskSession.SKIP_TYPES:
        return 0
    return (obj.get("type") in UNSCANNED_TYPES) + sum(map(unscanned_files, obj.values()))


def layer_steps(at: float, stages, texts: int, ner: dict | None, candidates) -> list[dict]:
    """Bước con cho từng lớp detector (dictionary, regex, ner, names), cộng qua mọi đoạn chữ (aggregated)."""
    steps, ner = [], ner or {}
    for name, seconds, hits in stages:
        attributes = {"aggregated": True, "texts": texts}
        if name == "ner":
            attributes.update(model=ner.get("model"), requests=ner.get("texts", 0), cached=ner.get("cached", 0))
        else:
            attributes["hits"] = hits
        if name == "names":
            attributes["candidates"] = dict(candidates)
        steps.append({"name": name, "start": at, "end": at + seconds, "attributes": attributes})
        at += seconds
    return steps


def image_steps(started: float, scan) -> list[dict]:
    """Bước con của span "images": resize, OCR, detector trên chữ của ảnh, VLM, redact, recheck (aggregated)."""
    steps, at = [], started

    def add(name: str, seconds: float, **attributes):
        nonlocal at
        steps.append({"name": name, "start": at, "end": at + seconds, "attributes": {"aggregated": True, **attributes}})
        at += seconds

    if scan.calls["resize"] or scan.seconds["resize"]:
        add("resize", scan.seconds["resize"], calls=scan.calls["resize"], resized=scan.resized)
    if scan.calls["ocr"] or scan.seconds["ocr"]:
        add("ocr", scan.seconds["ocr"], calls=scan.calls["ocr"], model=scan.models.get("ocr"))
    layers = scan.layers
    for step in layer_steps(at, layers.stages, layers.texts, None, layers.names):  # ảnh không gọi NER
        step["attributes"]["source"] = "image"
        steps.append(step)
        at = step["end"]
    if scan.calls["vlm"] or scan.seconds["vlm"]:
        add("vlm", scan.seconds["vlm"], calls=scan.calls["vlm"], model=scan.models.get("vlm"))
    if scan.calls["redact"] or scan.seconds["redact"]:
        add("redact", scan.seconds["redact"], calls=scan.calls["redact"], fallback=scan.reasons["word_fallback"])
    if scan.recheck_runs:
        rechecks = scan.rechecks
        detect = sum(seconds for _, seconds, _ in rechecks.stages)
        add("recheck", scan.recheck_seconds, runs=scan.recheck_runs, failed=scan.reasons["word_fallback"],
            ocr_ms=ms(scan.seconds["recheck_ocr"]), detect_ms=ms(detect), texts=rechecks.texts)
    return steps


class Inspection:
    """Một request: dựng Decision, span và findings cho trace."""

    def __init__(self, host: str, method: str, path: str, headers, raw: bytes, websocket: bool = False,
                 request_id: str | None = None):
        self.host, self.method, self.path, self.raw, self.websocket = host.lower(), method.upper(), path, raw, websocket
        self.decision = Decision("forward")
        self.decision.ctx = {"request_id": request_id or uuid.uuid4().hex[:12], "method": self.method,
                             "host": self.host, "path": path.split("?", 1)[0], "source": "network",
                             "department": DEPARTMENT, "bytes": len(raw)}
        self.decision.trace = new_trace(self.method, self.host, path, headers)
        self.snapshot = self.detection = None

    # --- span ----------------------------------------------------------------------------------------------------
    def begin(self, name: str, **attributes) -> dict:
        now = time.monotonic()
        spans = self.decision.trace["spans"]
        if spans and spans[-1]["end"] is None:
            spans[-1]["end"] = now
        span = {"name": name, "start": now, "end": None, "status": "ok", "attributes": attributes}
        spans.append(span)
        return span

    def block(self, status: int, kind: str, reason: str, by: str) -> Decision:
        """Chặn; `by` là bước đã chặn (inspection.BLOCKED_BY), cho trace / Monitoring."""
        d = self.decision
        d.action, d.status, d.kind, d.reason, d.record, d.blocked_by = "block", status, kind, reason, True, by
        spans = d.trace["spans"]
        if spans:
            spans[-1].update(status="error", error=reason)
        return d

    def unsent(self, original: dict, fields, blocked=(), rules=()) -> None:
        """Bị chặn sau khi quét: không gửi gì; trace lưu bản che hết mọi nhãn (kể cả allow_labels và keyword action
        pass). `blocked`: nhãn bị chặn, `rules`: keyword action block đã gặp."""
        trace = self.decision.trace
        trace["blocked_labels"] = list(blocked)
        for finding in trace["findings"]:
            finding["blocked"] = finding["label"] in blocked or finding["rule"] in rules
        try:
            trace["body"] = DETECTOR.session(detection=self.detection, snapshot=self.snapshot,
                                             strict=True).mask_fields(original, fields)
        except Exception:  # không che được thì không lưu body
            trace["body"] = None
        trace["body_note"] = "unsent"

    def keyword_block(self, original: dict, fields, rules, prefix: str) -> Decision:
        """Gặp keyword action block. Lý do chỉ ghi tên rule, không ghi giá trị keyword."""
        names = sorted(rule.removeprefix("dictionary.json:") for rule in rules)
        self.unsent(original, fields, rules=set(rules))
        return self.block(403, "permission_error", f"{prefix}có keyword bị chặn (rule {', '.join(names)})", "keyword")

    # --- luồng chính -----------------------------------------------------------------------------------------------
    def run(self) -> Decision:
        d = self.decision
        self.begin("policy", department=DEPARTMENT)
        try:
            self.snapshot = DETECTOR.snapshot()  # một version cho cả request
            endpoints = self.snapshot.endpoints
            if endpoints is None:
                raise ValueError("version policy không có bảng endpoint")
        except Exception as error:  # kho policy hỏng / chưa có version -> không gửi gì
            return self.block(503, "api_error", f"Policy lỗi, request bị chặn: {error}", "policy_error")
        d.ctx["policy_version"] = self.snapshot.version
        host = endpoints.host(self.host)
        if host is None:
            d.action = "ignore"
            return d
        rule = endpoints.match(self.host, self.method, self.path)
        if rule is not None:
            d.endpoint, d.rule_action = rule.id, rule.action
            d.style = parsers.error_style(rule.parser)
            d.ctx.update(endpoint=rule.id, app=rule.app)
        d.trace["policy"] = {"version": self.snapshot.version, "sha256": self.snapshot.sha256, "endpoint": d.endpoint}
        self.decision.trace["spans"][-1]["attributes"].update(version=self.snapshot.version, endpoint=d.endpoint)
        if self.websocket:  # nội dung WebSocket không quét được: chỉ cho qua khi endpoint ghi rõ pass
            d.rule_action = "websocket" if rule is None else rule.action
            if rule is None or rule.action != "pass":
                return self.block(403, "permission_error",
                                  f"WebSocket tới {self.host}{d.ctx['path']} chưa được cho phép trong bảng endpoint",
                                  "endpoint")
            return d
        if rule is None:
            if not self.raw:
                d.rule_action = "nobody"
                return d
            if host.unknown == "pass":
                d.rule_action, d.record = "unknown", True
                d.trace["body_note"] = "pass: endpoint chưa cấu hình, host cho qua (không quét, không lưu body)"
                return d
            return self.block(403, "permission_error",
                              f"Endpoint {self.method} {d.ctx['path']} trên {self.host} chưa được cấu hình che dữ "
                              "liệu, request bị chặn. Admin thêm endpoint này trong Admin UI.", "endpoint")
        if rule.action == "block":
            return self.block(403, "permission_error", f"Endpoint {rule.id} bị chặn theo bảng endpoint", "endpoint")
        if rule.action == "pass" or not self.raw:
            d.record = bool(self.raw)
            if self.raw:
                d.trace["body_note"] = "pass: không quét, không lưu body"
            return d
        return self.mask(rule)

    def mask(self, rule) -> Decision:
        d, trace = self.decision, self.decision.trace
        d.record = d.store_response = True
        policies = self.snapshot.policy
        policy = policies["default"]
        self.detection = policies.get("detection")
        trace["policy"].update({key: policy.get(key) for key in ("allow_labels", "block_labels",
                                                                 "allow_unscanned_files")})
        try:
            body = json.loads(self.raw)
        except (ValueError, UnicodeDecodeError):
            body = None
        if not isinstance(body, dict):
            return self.block(400, "invalid_request_error", "Body không phải JSON object, request bị chặn", "format")
        d.keys = body_keys(body)
        try:
            fields = parsers.fields_for(rule.parser, d.ctx["path"], body)
        except ValueError as error:
            return self.block(403, "permission_error", f"Không che được request: {error}", "format")
        mask_span = self.begin("mask", fields=list(fields), parser=rule.parser)
        try:
            sess = DETECTOR.session(policy.get("allow_labels", []), self.detection, snapshot=self.snapshot)
            prepared = time.monotonic()
            original, body = body, sess.mask_fields(body, fields)
        except NerUnavailable as error:
            return self.block(500, "api_error", f"Lỗi detection, request bị chặn: {error}", "ner_error")
        except Exception as error:
            return self.block(500, "api_error", f"Lỗi detection, request bị chặn: {error}", "detection_error")
        mask_span["children"] = [{"name": "prepare", "start": mask_span["start"], "end": prepared, "attributes": {}},
                                 *layer_steps(prepared, sess.stages, sess.texts, sess.ner_stats.as_dict(),
                                              sess.name_stats)]
        masked, allowed = dict(sess.masked), dict(sess.allowed)
        trace["findings"] = sess.findings
        methods = Counter()
        for finding in sess.findings:
            methods[finding["method"]] += finding["count"]
        mask_span["attributes"].update(masked=masked, allowed=allowed, methods=dict(methods),
                                       name_candidates=dict(sess.name_stats), ner=sess.ner_stats.as_dict())
        d.ctx.update(model=body.get("model"), masked=masked, allowed_unmasked=allowed)
        files = sum(unscanned_files(body.get(name)) for name in fields)
        block_labels = set(policy.get("block_labels", []))
        blocked = sorted((set(masked) | set(allowed)) & block_labels)
        if blocked:
            self.unsent(original, fields, blocked)
            return self.block(403, "permission_error", f"Không được gửi dữ liệu loại {', '.join(blocked)}", "label")
        if sess.blocked_rules:
            return self.keyword_block(original, fields, sess.blocked_rules, "")
        allow_files = policy.get("allow_unscanned_files") is True  # thiếu khoá = chặn
        scan = None
        found = ([image for name in fields for image in images.image_blocks(body.get(name), name)]
                 if images.VISION.enabled else [])
        if found and (allow_files or len(found) == files):
            image_span = self.begin("images", images=len(found))
            try:
                sizes = image_config(d.style, body.get("model"))
            except Exception as error:
                return self.block(500, "api_error", f"models.json lỗi, request có ảnh bị chặn: {error}", "policy_error")
            try:
                scan = images.ImageScan(sess, policy.get("block_labels", []))
                for image_path, data, block in found:
                    status, replaced = scan.check(image_path, data, images.image_limits(sizes, block))
                    if status == "blocked":
                        break
                    if replaced is not None:
                        images.replace_image(block, replaced)
            except Exception as error:
                return self.block(500, "api_error", f"Lỗi detection trên ảnh, request bị chặn: {error}",
                                  "detection_error")
            summary = scan.summary()
            image_span["attributes"].update(summary)
            image_span["children"] = image_steps(image_span["start"], scan)
            masked, allowed = dict(sess.masked), dict(sess.allowed)
            trace["findings"] = sess.findings
            d.ctx.update(images=summary, masked=masked, allowed_unmasked=allowed)
            if scan.blocked_rules and not scan.blocked_labels:
                return self.keyword_block(original, fields, scan.blocked_rules, "Ảnh đính kèm bị chặn: ")
            if scan.blocked:
                labels = sorted(scan.blocked_labels | scan.unmaskable)
                self.unsent(original, fields, labels)
                why = (f"không được gửi dữ liệu loại {', '.join(sorted(scan.blocked_labels))}" if scan.blocked_labels
                       else f"có dữ liệu loại {', '.join(sorted(scan.unmaskable))} mà proxy không xác định được vị "
                            "trí để che trên ảnh")
                return self.block(403, "permission_error", f"Ảnh đính kèm bị chặn: {why}",
                                  "label" if scan.blocked_labels else "image")
            files -= scan.results["clean"] + scan.results["masked"]
        if files and not allow_files:
            d.ctx["unscanned_files"] = files
            self.unsent(original, fields)
            # Ảnh chưa kết luận vì service vision lỗi (không phải vì ảnh / tệp không quét được): ghi là vision lỗi.
            vision_failed = scan is not None and any(scan.reasons[k] for k in images.SERVICE_ERRORS)
            return self.block(403, "permission_error", "Không được gửi ảnh / tệp mà proxy không quét được",
                              "vision_error" if vision_failed else "file")
        d.ctx.update(unscanned_files=files, prompt_preview=last_user_text(body))
        mask_span["attributes"]["unscanned_files"] = files
        trace["body"] = body
        d.body = json.dumps(body, ensure_ascii=False).encode()
        return d


def inspect(host: str, method: str, path: str, headers, raw: bytes, websocket: bool = False,
            request_id: str | None = None) -> Decision:
    """Quyết định cho một request; không bao giờ raise (lỗi bất ngờ -> block)."""
    inspection = Inspection(host, method, path, headers, raw, websocket, request_id)
    try:
        return inspection.run()
    except Exception as error:  # lỗi ngoài dự kiến -> không gửi gì
        return inspection.block(500, "api_error", f"Lỗi proxy, request bị chặn: {type(error).__name__}", "proxy_error")
