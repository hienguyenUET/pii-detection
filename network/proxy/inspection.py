"""Phần dùng chung giữa addon mitmproxy (interceptor.py) và inspector (inspector.py): kết quả kiểm tra một request
(Decision), dạng JSON trao đổi qua HTTP, và ghi audit + trace khi request xong.

Thuần: chỉ thư viện chuẩn + traces / parsers (không detector, không Postgres), để process ra internet không phải nạp lõi.
"""
import base64
import binascii
import json
import os
import re
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path

try:
    from . import parsers, traces
    from .servicelog import RotatingFile, env_int
except ImportError:
    import parsers
    import traces
    from servicelog import RotatingFile, env_int

ROOT = Path(__file__).resolve().parent.parent  # network/
AUDIT_LOG = Path(os.environ.get("PROXY_AUDIT_LOG", ROOT / "logs" / "audit.jsonl"))
# audit.jsonl xoay vòng như log của các service (servicelog.py): audit.jsonl.1 ... .5, mỗi file tối đa 10 MB.
AUDIT_MAX_BYTES = env_int("PROXY_AUDIT_MAX_BYTES", 10 * 1024 * 1024)
AUDIT_KEEP = env_int("PROXY_AUDIT_KEEP", 5)
_AUDIT_FILES: dict = {}
DECISIONS = ("forward", "block", "ignore")
STYLES = ("anthropic", "openai", "plain")
RESTORE_KEY = re.compile(r"[0-9a-f]{32}")  # khoá bảng trả lại giá trị gốc trong kho tạm (restore_store.new_key)
# Bước đã chặn request, ghi ngay lúc quyết định (trace / Monitoring không đoán lại từ câu chữ reason).
BLOCKED_BY = ("endpoint", "label", "keyword", "key", "image", "file", "format", "policy_error", "detection_error",
              "ner_error", "vision_error", "inspector_error", "proxy_error")
# Ứng dụng gửi request, đoán từ User-Agent (chỉ để thống kê, không phải danh tính). Thứ tự: mẫu đầu tiên khớp.
CLIENT_APPS = (("claude-code", re.compile(r"claude-cli|claude-code", re.I)),
               ("codex", re.compile(r"codex", re.I)),
               ("claude-desktop", re.compile(r"Claude/\d", re.I)),
               ("chatgpt-desktop", re.compile(r"ChatGPT/\d", re.I)),
               ("sdk-anthropic", re.compile(r"anthropic", re.I)),
               ("sdk-openai", re.compile(r"openai", re.I)),
               ("browser", re.compile(r"Mozilla/\d", re.I)),
               ("curl", re.compile(r"^curl/", re.I)))


def client_app(user_agent: str | None) -> str:
    """Tên ứng dụng (claude-code, codex, browser...) từ User-Agent; không khớp mẫu nào -> "other", không có -> ""."""
    if not user_agent:
        return ""
    return next((name for name, pattern in CLIENT_APPS if pattern.search(user_agent)), "other")


def now_iso() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def ms(seconds: float) -> float:
    return round(seconds * 1000, 1)


@dataclass
class Decision:
    action: str                      # forward / block / ignore
    status: int = 200
    kind: str = ""
    reason: str = ""
    body: bytes | None = None        # forward: body đã che (None = giữ nguyên)
    style: str = "plain"             # kiểu lỗi: anthropic / openai / plain
    endpoint: str | None = None      # id dòng endpoint khớp
    rule_action: str = "unknown"     # mask / pass / block / unknown / nobody / websocket
    blocked_by: str = ""             # action block: một giá trị của BLOCKED_BY
    record: bool = False             # có ghi audit + trace không (request có body hoặc bị chặn)
    store_response: bool = False     # trace được lưu body phản hồi (chỉ endpoint mask)
    keys: list = field(default_factory=list)  # tên khoá cấp một của body JSON (cho endpoint đã gặp)
    # Trả lại giá trị gốc (docs/design/2026-12-13-restore-placeholders.md). restore: bảng placeholder -> chữ gốc, chỉ
    # có trong inspector (đưa vào kho tạm rồi bỏ), KHÔNG đi qua to_wire, trace, audit hay log. restore_key: khoá của
    # bảng trong kho tạm, proxy dùng để lấy bảng khi phản hồi về.
    restore: dict | None = field(default=None, repr=False)
    restore_key: str | None = None
    ctx: dict = field(default_factory=dict)
    trace: dict = field(default_factory=dict)
    started: float = field(default_factory=time.monotonic)

    def error_body(self) -> bytes:
        return json.dumps(parsers.error_body(self.style, self.kind, self.reason), ensure_ascii=False).encode()


def new_trace(method: str, host: str, path: str, headers) -> dict:
    clean = path.split("?", 1)[0]
    return {"spans": [], "findings": [], "body": None, "body_note": None, "policy": None,
            "request": {"method": method, "url": f"https://{host}{clean}", "headers": traces.redact_headers(headers)}}


# --- JSON qua HTTP ---------------------------------------------------------------------------------------------------
def to_wire(decision: Decision) -> dict:
    """Decision -> JSON. Thời gian span tính bằng ms từ decision.started (đồng hồ của mỗi process khác nhau)."""
    base = decision.started

    def rel(value):
        return None if value is None else ms(value - base)

    spans = []
    for span in decision.trace.get("spans", []):
        spans.append({"name": span["name"], "start_ms": rel(span["start"]), "end_ms": rel(span["end"]),
                      "status": span["status"], "error": span.get("error"), "attributes": span["attributes"],
                      "children": [{"name": c["name"], "start_ms": rel(c["start"]), "end_ms": rel(c["end"]),
                                    "attributes": c["attributes"]} for c in span.get("children", ())]})
    trace = {key: decision.trace.get(key) for key in ("findings", "body", "body_note", "policy", "blocked_labels")}
    trace["spans"] = spans
    return {
        "request_id": decision.ctx.get("request_id"), "decision": decision.action, "status": decision.status,
        "kind": decision.kind, "reason": decision.reason, "style": decision.style, "endpoint": decision.endpoint,
        "rule_action": decision.rule_action, "blocked_by": decision.blocked_by, "record": decision.record, "store_response": decision.store_response,
        "keys": decision.keys, "ctx": decision.ctx, "trace": trace, "restore_key": decision.restore_key,
        "body": None if decision.body is None else base64.b64encode(decision.body).decode(),
    }


def from_wire(data, request_id: str, called_at: float, had_body: bool) -> Decision:
    """JSON của inspector -> Decision; sai định dạng ở bất kỳ đâu -> ValueError (người gọi chặn request).
    called_at: thời điểm (monotonic, process gọi) gửi request, để đặt span của inspector vào đúng chỗ."""
    if not isinstance(data, dict):
        raise ValueError("không phải object")
    if data.get("request_id") != request_id:
        raise ValueError("request_id không khớp")
    action = data.get("decision")
    if action not in DECISIONS:
        raise ValueError("decision lạ")
    status = data.get("status")
    if not isinstance(status, int) or isinstance(status, bool) or not 100 <= status <= 599:
        raise ValueError("status sai")
    if action == "block" and status < 400:
        raise ValueError("block mà status không phải lỗi")
    style = data.get("style")
    if style not in STYLES:
        raise ValueError("style lạ")
    for key in ("kind", "reason", "rule_action"):
        if not isinstance(data.get(key), str):
            raise ValueError(f"{key} sai")
    if data.get("endpoint") is not None and not isinstance(data.get("endpoint"), str):
        raise ValueError("endpoint sai")
    blocked_by = data.get("blocked_by") or ""
    if blocked_by and blocked_by not in BLOCKED_BY:
        raise ValueError("blocked_by lạ")
    if action == "block" and not blocked_by:
        blocked_by = "proxy_error"  # inspector bản cũ: vẫn chặn, chỉ không biết bước nào
    for key in ("ctx", "trace"):
        if not isinstance(data.get(key), dict):
            raise ValueError(f"{key} sai")
    body = data.get("body")
    if body is not None:
        if action != "forward" or not isinstance(body, str):
            raise ValueError("body sai")
        try:
            body = base64.b64decode(body, validate=True)
        except (binascii.Error, ValueError):
            raise ValueError("body không phải base64") from None
    elif action == "forward" and data["rule_action"] == "mask" and had_body:
        raise ValueError("endpoint mask có body mà inspector không trả body đã che")
    restore_key = data.get("restore_key")
    if restore_key is not None and (action != "forward" or not isinstance(restore_key, str)
                                    or not RESTORE_KEY.fullmatch(restore_key)):
        raise ValueError("restore_key sai")
    keys = data.get("keys") or []
    if not isinstance(keys, list) or not all(isinstance(k, str) for k in keys):
        raise ValueError("keys sai")
    trace = data["trace"]
    spans = trace.get("spans") or []
    if not isinstance(spans, list):
        raise ValueError("spans sai")

    def at(value):
        if value is None:
            return None
        if isinstance(value, bool) or not isinstance(value, (int, float)):
            raise ValueError("thời gian span sai")
        return called_at + value / 1000

    local = []
    for span in spans:
        if not isinstance(span, dict) or not isinstance(span.get("name"), str):
            raise ValueError("span sai")
        children = span.get("children") or []
        local.append({"name": span["name"], "start": at(span.get("start_ms")), "end": at(span.get("end_ms")),
                      "status": span.get("status", "ok"), "error": span.get("error"),
                      "attributes": span.get("attributes") or {},
                      "children": [{"name": c["name"], "start": at(c.get("start_ms")), "end": at(c.get("end_ms")),
                                    "attributes": c.get("attributes") or {}} for c in children]})
    # Đóng bước cuối khi nhận quyết định để không cộng thời gian chờ upstream vào inspector.
    if local and local[-1]["end"] is None:
        local[-1]["end"] = time.monotonic()
    return Decision(
        action, status=status, kind=data["kind"], reason=data["reason"], body=body, style=style,
        endpoint=data.get("endpoint"), rule_action=data["rule_action"], blocked_by=blocked_by,
        record=data.get("record") is True,
        store_response=data.get("store_response") is True, keys=keys, ctx={**data["ctx"], "request_id": request_id},
        restore_key=restore_key,
        trace={"spans": local, "findings": trace.get("findings") or [], "body": trace.get("body"),
               "body_note": trace.get("body_note"), "policy": trace.get("policy"),
               "blocked_labels": trace.get("blocked_labels")})


# --- audit + trace ---------------------------------------------------------------------------------------------------
def audit(entry: dict) -> dict:
    entry = {"ts": now_iso(), **entry}
    key = (AUDIT_LOG, AUDIT_MAX_BYTES, AUDIT_KEEP)
    target = _AUDIT_FILES.get(key)
    if target is None:
        target = _AUDIT_FILES[key] = RotatingFile(*key)
    target.write_line(json.dumps(entry, ensure_ascii=False))
    print(f"[proxy] {entry['action']:<9} {entry.get('status', '-')!s:<4} {entry.get('host', '')}{entry.get('path', '')} "
          f"[{entry.get('endpoint') or '-'}] masked={entry.get('masked', {})} {entry.get('reason', '')}", flush=True)
    return entry


def finish(decision: Decision, status: int | None, response: dict | None = None, usage: dict | None = None,
           action: str | None = None) -> None:
    """Ghi audit + trace của một request đã xong (status: mã phản hồi cho client). Lỗi khi ghi chỉ in cảnh báo."""
    if not decision.record:
        return
    end = time.monotonic()
    started = decision.started
    action = action or ("rejected" if decision.action == "block" else "forwarded")
    try:
        entry = audit({**decision.ctx, "action": action, "status": status, "rule": decision.rule_action,
                       "latency_ms": int((end - started) * 1000),
                       **({"blocked_by": decision.blocked_by} if decision.blocked_by else {}),
                       **({"reason": decision.reason} if decision.reason else {})})
        trace = decision.trace
        body, truncated = traces.body_text(trace.get("body"))
        spans = [{"name": "proxy", "start_ms": 0, "duration_ms": ms(end - started), "depth": 0,
                  "status": "error" if action in ("rejected", "cancelled") else "ok",
                  "attributes": {"action": action, "status": status, "endpoint": decision.endpoint,
                                 "rule": decision.rule_action}}]
        for span in trace.get("spans", []):
            spans.append({"name": span["name"], "start_ms": ms(span["start"] - started),
                          "duration_ms": ms((span["end"] or end) - span["start"]), "depth": 1,
                          "status": span["status"], "error": span.get("error"), "attributes": span["attributes"]})
            spans += [{"name": child["name"], "start_ms": ms(child["start"] - started),
                       "duration_ms": ms((child["end"] or end) - child["start"]), "depth": 2, "status": "ok",
                       "error": None, "attributes": child["attributes"]} for child in span.get("children", ())]
        traces.record({
            "entry": {**entry, "provider": decision.style, "endpoint": decision.endpoint,
                      "path": f"{decision.ctx.get('host')}{decision.ctx.get('path')}"},
            "duration_ms": ms(end - started), "spans": spans,
            "findings": trace.get("findings") or [], "blocked_labels": trace.get("blocked_labels"),
            "policy": trace.get("policy"), "unscanned_files": entry.get("unscanned_files", 0),
            "preview": entry.get("prompt_preview") or "",
            "request": {**trace.get("request", {}), "body": body, "body_truncated": truncated,
                        "body_note": trace.get("body_note")},
            "response": response, "usage": usage,
        })
    except Exception as error:  # trace hỏng không được làm hỏng request
        print(f"[proxy] không ghi được audit / trace {decision.ctx.get('request_id')}: {error}", flush=True)
