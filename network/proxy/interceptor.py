#!/usr/bin/env python3
"""Proxy tầng mạng bằng mitmproxy: adapter mỏng gọi inspector (inspector.py) để che dữ liệu.

    cd network && uv run proxy                 # NER, vision, inspector, Admin UI rồi proxy (stack.py)
    cd network && uv run proxy --no-services   # chỉ proxy (inspector phải đang chạy)

Process này ra được internet nên không giữ credential Postgres, không nạp lõi che, không gọi NER / vision: mọi quyết
định hỏi inspector (PROXY_INSPECTOR_URL, địa chỉ nội bộ). Chỉ giữ dữ liệu chưa che trong bộ nhớ của request đang xử lý.

Client đặt HTTP(S) proxy là http://127.0.0.1:8080 và tin CA trong secrets/mitmproxy/ (README). Không cần API key:
credential của người dùng (OAuth của Claude Code, cookie của web) đi nguyên văn tới provider, chỉ body được che.

- CONNECT / ClientHello tới host KHÔNG có trong bảng endpoint: đi tunnel, proxy không giải mã. Chỉ ghi host, cổng, IP
  máy, ứng dụng vào traces.db (hosts_seen) cho Traces › Traffic; HTTP thường tới host đó ghi thêm method + path đã chuẩn hoá.
- Host có trong bảng: giải mã; mỗi request gửi inspector một lần (che / cho qua / chặn theo bảng endpoint).
- Mọi lỗi (inspector tắt / trả sai, policy, hook của addon) -> chặn. Không hỏi được danh sách host thì từ chối cả
  CONNECT, không giải mã gì.
- Phản hồi luôn đi thẳng (stream), không bị đệm; trace chỉ giữ phần đầu / đuôi của phản hồi cho endpoint mask.
- Trả lại giá trị gốc (docs/design/2026-12-13-restore-placeholders.md): dòng endpoint bật restore thì inspector trả
  khoá bảng placeholder -> chữ gốc trong kho tạm Redis. Proxy lấy bảng một lần (GETDEL) khi phản hồi về, đổi
  placeholder trên đường về (restore.py, sau Capture: trace giữ bản đã che), bỏ bảng khi phản hồi xong. Kho tắt /
  lỗi / phản hồi nén: phản hồi đi nguyên văn (đã che).
- Reverse proxy theo base URL (docs/design/2026-12-12-trace-filters-capture.md mục 4.1): mỗi upstream trong
  PROXY_REVERSE một cổng, client đặt vd. ANTHROPIC_BASE_URL=http://127.0.0.1:8081, không cần tin CA. Request đi qua
  đúng các hook bên dưới (gọi inspector, ghi trace với capture=reverse). Upstream không có trong bảng endpoint -> chặn
  mọi request (không có tunnel). Listener chỉ nghe PROXY_REVERSE_HOST (127.0.0.1; 0.0.0.0 chỉ dùng trong container có
  cổng map ra 127.0.0.1), vì client nói HTTP thường với proxy: nghe trên mạng là để lộ token người dùng.

Biến môi trường (.env): PROXY_HOST (127.0.0.1; nhiều địa chỉ cách nhau bằng dấu phẩy, vd. 127.0.0.1,192.168.64.1
cho VM UTM "Shared Network": địa chỉ chưa có trên máy (VM chưa bật) thì tự nghe khi nó xuất hiện, tự thôi khi nó mất),
PROXY_PORT (8080), PROXY_CONFDIR (secrets/mitmproxy: CA),
PROXY_MAX_BODY_BYTES (body request lớn nhất được quét, mặc định 32 MiB; lớn hơn -> chặn), PROXY_INSPECTOR_URL
(http://127.0.0.1:8092), PROXY_INSPECT_TIMEOUT (300 giây), PROXY_AUDIT_LOG, PROXY_TRACE_DB, PROXY_HOSTS_SEEN_KEEP
(5000 dòng traffic không giải mã trong traces.db), PROXY_HOSTS_SEEN_DETAIL (1 = HTTP thường tới host chưa khai báo ghi
từng request), PROXY_REVERSE (api.anthropic.com:8081,api.openai.com:8082; rỗng = tắt), PROXY_REVERSE_HOST (127.0.0.1),
PROXY_RESTORE_REDIS_URL (hoặc _FILE: kho tạm, quyền đọc; rỗng = không trả lại), PROXY_RESTORE_MAX_BYTES (phản hồi JSON
không stream lớn nhất được đổi, 8 MiB).
"""
import asyncio
import os
import re
import socket
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from envfile import ENV_FILE, load_env_file  # noqa: E402

ROOT = Path(__file__).resolve().parent.parent  # network/
load_env_file(ENV_FILE)

# Import sau khi nạp .env: các module đọc biến môi trường lúc import (PROXY_INSPECTOR_URL, PROXY_TRACE_DB...).
from mitmproxy import http  # noqa: E402
from mitmproxy.proxy.mode_specs import ReverseMode  # noqa: E402
from mitmproxy.net import encoding  # noqa: E402

try:  # import từ test (package proxy)
    from . import inspection, restore, restore_store, traces
    from .inspector_client import InspectorClient, InspectorUnavailable
    from .seen import normalize_path
except ImportError:  # chạy trực tiếp: python proxy/interceptor.py
    import inspection  # noqa: E402
    import restore  # noqa: E402
    import restore_store  # noqa: E402
    import traces  # noqa: E402
    from seen import normalize_path  # noqa: E402
    from inspector_client import InspectorClient, InspectorUnavailable  # noqa: E402

HOSTS = [h.strip() for h in os.environ.get("PROXY_HOST", "127.0.0.1").split(",") if h.strip()]
WATCH_EVERY = 3.0  # giây giữa hai lần xem địa chỉ nghe có xuất hiện / mất (interface của VM)
PORT = int(os.environ.get("PROXY_PORT", "8080"))
CONFDIR = Path(os.environ.get("PROXY_CONFDIR", ROOT / "secrets" / "mitmproxy"))
MAX_BODY = int(os.environ.get("PROXY_MAX_BODY_BYTES", str(32 * 1024 * 1024)))
RESTORE_MAX_BYTES = int(os.environ.get("PROXY_RESTORE_MAX_BYTES", str(8 * 1024 * 1024)))
KEY = "dept"  # flow.metadata[KEY]: Decision của request
MAX_CONNECT_APPS = 10000  # ứng dụng của CONNECT đang chờ ClientHello (theo id kết nối client)
REVERSE_DEFAULT = "api.anthropic.com:8081,api.openai.com:8082"
REVERSE_LISTEN_HOSTS = ("127.0.0.1", "0.0.0.0")  # 0.0.0.0: chỉ trong container, cổng map ra 127.0.0.1


def parse_reverse(text: str, proxy_port: int = PORT) -> list[tuple[str, int]]:
    """PROXY_REVERSE "host:cổng,host:cổng" -> [(host upstream HTTPS, cổng nghe)]. Sai định dạng / trùng cổng -> ValueError."""
    out, ports = [], {proxy_port}
    for item in (part.strip() for part in text.split(",")):
        if not item:
            continue
        host, _, port = item.rpartition(":")
        host = host.lower().rstrip(".")
        if not re.fullmatch(r"[a-z0-9]([a-z0-9-]*[a-z0-9])?(\.[a-z0-9]([a-z0-9-]*[a-z0-9])?)*", host) \
                or not port.isdigit() or not 1 <= int(port) <= 65535:
            raise ValueError(f"PROXY_REVERSE sai ở {item!r}: cần host:cổng")
        if int(port) in ports:
            raise ValueError(f"PROXY_REVERSE: cổng {port} bị trùng")
        ports.add(int(port))
        out.append((host, int(port)))
    return out


def capture_of(flow: http.HTTPFlow) -> str:
    """forward (client đặt HTTP(S) proxy) hoặc reverse (client đặt base URL vào listener reverse)."""
    try:
        return "reverse" if isinstance(flow.client_conn.proxy_mode, ReverseMode) else "forward"
    except Exception:
        return "forward"


def json_response(status: int, body: bytes) -> http.Response:
    return http.Response.make(status, body, {"content-type": "application/json", "cache-control": "no-store"})


class Capture:
    """Hàm stream của phản hồi: chuyển nguyên từng đoạn cho client; nếu keep thì giữ MAX_BODY byte đầu + TAIL byte
    cuối cho trace (đọc usage ở cuối luồng SSE)."""

    def __init__(self, keep: bool):
        self.keep, self.head, self.tail, self.size = keep, bytearray(), bytearray(), 0

    def __call__(self, data: bytes) -> bytes:
        if self.keep and data:
            if (room := traces.MAX_BODY - len(self.head)) > 0:
                self.head += data[:room]
            if self.size + len(data) > traces.MAX_BODY:
                self.tail += data[-traces.TAIL:]
                del self.tail[:-traces.TAIL]
        self.size += len(data)
        return data


class Chain:
    """Hàm stream: Capture (giữ bản đã che cho trace) rồi Restore (trả lại giá trị gốc cho client)."""

    def __init__(self, capture: Capture, restorer: restore.Restore):
        self.capture, self.restorer = capture, restorer

    def __call__(self, data: bytes) -> list[bytes]:
        return self.restorer(self.capture(data))


def response_trace(flow: http.HTTPFlow, capture: Capture | None) -> tuple[dict, dict | None]:
    """(phản hồi cho trace, usage) từ phần đã giữ. Body nén mà bị cắt thì không giải được: bỏ body."""
    response = flow.response
    content_type = response.headers.get("content-type", "")
    head = {"status_line": f"HTTP/{response.http_version.split('/')[-1]} {response.status_code} {response.reason}",
            "headers": traces.redact_headers(response.headers.items()), "content_type": content_type,
            "body": "", "size": capture.size if capture else len(response.raw_content or b""), "truncated": False}
    if capture is None or not capture.keep:
        return head, None
    truncated = capture.size > len(capture.head)
    data, tail = bytes(capture.head), bytes(capture.tail)
    coding = response.headers.get("content-encoding", "").strip().lower()
    if coding and coding != "identity":
        if truncated:
            return {**head, "body": f"<{coding}, {capture.size:,} byte, bị cắt: không giải nén>"}, None
        try:
            data = encoding.decode(data, coding)
        except Exception:
            return {**head, "body": f"<{coding}: không giải nén được>"}, None
    text = data.decode("utf-8", errors="replace")
    tail_text = tail.decode("utf-8", errors="replace") if truncated else ""
    head.update(body=text, truncated=truncated)
    return head, traces.usage_of(content_type, text, tail_text)


def peer_addr(client) -> str:
    """IP của kết nối client; không có thì chuỗi rỗng."""
    try:
        peer = client.peername
        addr = str(peer[0]) if peer else ""
    except Exception:
        addr = ""
    return addr[7:] if addr.startswith("::ffff:") else addr  # IPv4 qua socket IPv6


def sender(flow: http.HTTPFlow) -> dict:
    """Máy (IP của kết nối client) và ứng dụng (đoán từ User-Agent) gửi request. Chưa phải danh tính người dùng
    (giai đoạn 3). Không lỗi được: thiếu thông tin thì để trống."""
    addr = peer_addr(flow.client_conn)
    return {"client_addr": addr[:64], "client_app": inspection.client_app(flow.request.headers.get("user-agent")),
            "capture": capture_of(flow)}


class Interceptor:
    def __init__(self, client: InspectorClient | None = None, max_body: int = MAX_BODY,
                 recorder: traces.HostRecorder | None = None, store=None):
        self.client, self.max_body, self.recorder = client or InspectorClient(), max_body, recorder
        self.store = store  # kho tạm bảng trả lại giá trị gốc (restore_store), None = không trả lại
        self._connect_apps: dict[str, str] = {}  # id kết nối client -> ứng dụng theo User-Agent của CONNECT

    def note_host(self, kind: str, host: str | None, port, client, app: str = "", method: str = "",
                  path: str = "") -> None:
        """Ghi traffic không giải mã (Traces › Traffic). Không bao giờ ném lỗi."""
        if self.recorder is not None and host:
            self.recorder.add(kind, host, port, method, path, peer_addr(client), app)

    def declared(self, host: str | None) -> bool | None:
        return self.client.declared(host)

    # --- kết nối ---------------------------------------------------------------------------------------------------
    async def http_connect(self, flow: http.HTTPFlow) -> None:
        """CONNECT: kho policy lỗi -> từ chối (không biết host nào phải giải mã, không cho đi tunnel)."""
        try:
            app = inspection.client_app(flow.request.headers.get("user-agent"))
            if await asyncio.to_thread(self.declared, flow.request.host) is None:
                flow.response = http.Response.make(503, b"Proxy: khong kiem tra duoc policy, ket noi bi chan\n")
                self.note_host("refused", flow.request.host, flow.request.port, flow.client_conn, app)
            elif self.recorder is not None:
                if len(self._connect_apps) >= MAX_CONNECT_APPS:  # kết nối không có ClientHello (không phải TLS)
                    self._connect_apps.clear()
                self._connect_apps[flow.client_conn.id] = app
        except Exception:
            flow.response = http.Response.make(503, b"Proxy: loi, ket noi bi chan\n")

    async def tls_clienthello(self, data) -> None:
        """Chỉ giải mã host khai báo (theo SNI hoặc host của CONNECT); host khác đi tunnel. Lỗi -> giải mã (request
        sau đó bị chặn ở hook request), không bao giờ tunnel khi không chắc."""
        try:
            sni = data.client_hello.sni
            address = data.context.server.address
            hosts = [h for h in (sni, address[0] if address else None) if h]
            results = [await asyncio.to_thread(self.declared, h) for h in hosts]
            data.ignore_connection = bool(results) and all(r is False for r in results)
        except Exception:
            data.ignore_connection = False
            return
        try:
            client = data.context.client
            app = self._connect_apps.pop(client.id, "")
            if data.ignore_connection:
                self.note_host("tunnel", hosts[0], address[1] if address else 443, client, app)
        except Exception as error:  # chỉ là thống kê: không đổi quyết định tunnel
            print(f"[proxy] không ghi được host đi tunnel: {type(error).__name__}", flush=True)

    # --- request ---------------------------------------------------------------------------------------------------
    async def requestheaders(self, flow: http.HTTPFlow) -> None:
        try:
            length = int(flow.request.headers.get("content-length") or 0)
        except ValueError:
            length = self.max_body + 1
        if length > self.max_body and await asyncio.to_thread(self.declared, flow.request.host) is not False:
            self.reply_block(flow, 413, f"Body {length:,} byte vượt giới hạn quét {self.max_body:,} byte", "format")

    async def request(self, flow: http.HTTPFlow) -> None:
        if flow.response is not None:  # đã chặn ở requestheaders
            return
        try:
            await self.inspect(flow)
        except Exception as error:  # hook lỗi -> chặn, không để mitmproxy gửi request đi nguyên văn
            self.reply_block(flow, 500, f"Lỗi proxy, request bị chặn: {type(error).__name__}", "proxy_error")

    async def inspect(self, flow: http.HTTPFlow) -> None:
        started = time.monotonic()
        request = flow.request
        host = request.host.lower().rstrip(".")
        header = (request.host_header or "").rsplit(":", 1)[0].strip("[]").lower().rstrip(".")
        declared = await asyncio.to_thread(self.declared, host)
        if header and header != host and (declared is not False
                                          or await asyncio.to_thread(self.declared, header) is not False):
            # Host header khác host đang kết nối tới (domain fronting): không đoán, chặn.
            return self.reply_block(flow, 421, f"Host header {header} không khớp kết nối tới {host}", "format")
        if declared is False and capture_of(flow) == "reverse":  # base URL tới upstream chưa khai báo: không tunnel
            return self.reply_block(flow, 403, f"Upstream {host} không có trong bảng endpoint", "endpoint")
        if declared is False:  # HTTP thường tới host không khai báo: không gửi inspector, chỉ ghi host + path
            who = sender(flow)
            self.note_host("http", host, request.port, flow.client_conn, who["client_app"], request.method,
                           normalize_path(request.path))
            return
        try:
            raw = request.content or b""  # đã giải nén theo content-encoding
        except ValueError as error:
            return self.reply_block(flow, 400, f"Không giải nén được body: {error}", "format")
        if len(raw) > self.max_body:
            return self.reply_block(flow, 413, f"Body {len(raw):,} byte vượt giới hạn quét {self.max_body:,} byte",
                                    "format")
        websocket = request.headers.get("upgrade", "").lower() == "websocket"
        request_id = os.urandom(6).hex()
        try:
            decision = await asyncio.to_thread(self.client.inspect, request_id, host, request.method, request.path,
                                               request.headers.get("content-type", ""), raw, websocket)
        except InspectorUnavailable as error:
            print(f"[proxy] {request_id}: {error}", flush=True)
            return self.reply_block(flow, 503, "Không kiểm tra được dữ liệu, request bị chặn", "inspector_error")
        if decision.action == "ignore":
            return
        decision.started = started
        decision.ctx.update(sender(flow))
        decision.trace["request"] = inspection.new_trace(request.method, host, request.path,
                                                         request.headers.items())["request"]
        flow.metadata[KEY] = decision
        if decision.action == "block":
            flow.response = json_response(decision.status, decision.error_body())
            flow.metadata["dept_blocked"] = True
            return
        if decision.body is not None:
            request.content = decision.body  # mã hoá lại theo content-encoding cũ, cập nhật content-length
        if decision.restore_key:  # phản hồi không nén để đổi được placeholder
            request.headers["accept-encoding"] = "identity"

    def reply_block(self, flow: http.HTTPFlow, status: int, reason: str, by: str) -> None:
        """Chặn ngay trong adapter; `by` là bước đã chặn (inspection.BLOCKED_BY)."""
        decision = inspection.Decision("block", status=status, kind="api_error" if status >= 500 else
                                       "invalid_request_error", reason=reason, record=True, blocked_by=by)
        host = flow.request.host.lower()
        decision.ctx = {"request_id": os.urandom(6).hex(), "method": flow.request.method, "host": host,
                        "path": flow.request.path.split("?", 1)[0], "source": "network", "department": "default",
                        **sender(flow)}
        decision.trace = inspection.new_trace(flow.request.method, host, flow.request.path,
                                              flow.request.headers.items())
        flow.metadata[KEY] = decision
        flow.metadata["dept_blocked"] = True
        flow.response = json_response(status, decision.error_body())

    # --- response --------------------------------------------------------------------------------------------------
    async def responseheaders(self, flow: http.HTTPFlow) -> None:
        decision = flow.metadata.get(KEY)
        if decision is None or flow.metadata.get("dept_blocked"):
            flow.response.stream = True  # không đệm phản hồi
            return
        capture = Capture(keep=decision.store_response)
        flow.metadata["dept_capture"] = capture
        flow.response.stream = capture
        if decision.restore_key:
            try:
                restorer = await self.start_restore(flow, decision)
            except Exception as error:  # không trả lại được: phản hồi đi nguyên văn (đã che)
                print(f"[proxy] không bắt đầu trả lại giá trị gốc: {type(error).__name__}", flush=True)
                restorer = None
            if restorer is not None:
                flow.response.stream = Chain(capture, restorer)

    # --- trả lại giá trị gốc ---------------------------------------------------------------------------------------
    async def start_restore(self, flow: http.HTTPFlow, decision) -> restore.Restore | None:
        """Lấy bảng (một lần, xoá khỏi kho) và dựng hàm đổi placeholder. None = phản hồi đi nguyên văn; lý do ghi vào
        span "restore" của trace (không có giá trị gốc)."""
        key, decision.restore_key = decision.restore_key, None
        span = {"name": "restore", "start": time.monotonic(), "end": None, "status": "ok", "error": None,
                "attributes": {}, "children": []}
        decision.trace.setdefault("spans", []).append(span)
        flow.metadata["dept_restore_span"] = span
        attributes = span["attributes"]
        if self.store is None:
            attributes["skipped"] = "store_off"
            return None
        try:
            table = await asyncio.to_thread(self.store.take, key)
        except restore_store.StoreError as error:
            attributes["skipped"] = "store_error"
            print(f"[proxy] không đọc được kho tạm: {error}", flush=True)
            return None
        if table is None:
            attributes["skipped"] = "expired"
            return None
        table = restore.valid_table(table)
        if table is None:
            attributes["skipped"] = "invalid"
            return None
        response = flow.response
        coding = response.headers.get("content-encoding", "").strip().lower()
        if coding and coding != "identity":
            attributes["skipped"] = "encoding"
            return None
        restorer = restore.Restore(table, response.headers.get("content-type", ""), RESTORE_MAX_BYTES)
        if restorer.skipped:
            attributes.update(restorer.summary())
            return None
        # Độ dài body đổi: bỏ content-length; client HTTP/1 nhận chunked (không thì phải đóng kết nối để báo hết).
        response.headers.pop("content-length", None)
        if flow.request.http_version.startswith("HTTP/1"):
            response.headers["transfer-encoding"] = "chunked"
        flow.metadata["dept_restore"] = restorer
        return restorer

    def end_restore(self, flow: http.HTTPFlow, decision) -> None:
        """Ghi số liệu vào span "restore", bỏ bảng khỏi bộ nhớ; khoá chưa dùng (không có phản hồi) thì xoá khỏi kho."""
        restorer = flow.metadata.pop("dept_restore", None)
        span = flow.metadata.pop("dept_restore_span", None)
        if span is not None:
            span["end"] = time.monotonic()
            if restorer is not None:
                span["attributes"].update(restorer.summary(), ms=round(restorer.seconds * 1000, 3))
                if restorer.error:
                    span["status"], span["error"] = "error", restorer.error
                restorer.mapping.table = {}
        key, decision.restore_key = decision.restore_key, None
        if key and self.store is not None:
            try:
                self.store.drop(key)
            except restore_store.StoreError:
                pass  # hết hạn theo PROXY_RESTORE_TTL

    async def response(self, flow: http.HTTPFlow) -> None:
        decision = flow.metadata.pop(KEY, None)
        if decision is None:
            return
        try:
            await asyncio.to_thread(self.end_restore, flow, decision)
            if flow.metadata.get("dept_blocked"):
                await asyncio.to_thread(self.record_result, decision, decision.status, None, None, None)
                return
            body, usage = response_trace(flow, flow.metadata.get("dept_capture"))
            await asyncio.to_thread(self.record_result, decision, flow.response.status_code, body, usage, None)
        except Exception as error:
            print(f"[proxy] lỗi khi ghi kết quả request: {type(error).__name__}: {error}", flush=True)

    async def error(self, flow: http.HTTPFlow) -> None:
        decision = flow.metadata.pop(KEY, None)
        if decision is None:
            return
        cancelled = flow.error is not None and "client" in (flow.error.msg or "").lower()
        decision.reason = decision.reason or (flow.error.msg if flow.error else "")
        action = "cancelled" if cancelled else ("rejected" if decision.action == "block" else "upstream_error")
        try:
            await asyncio.to_thread(self.end_restore, flow, decision)
            await asyncio.to_thread(self.record_result, decision, 499 if cancelled else 502, None, None, action)
        except Exception as error:
            print(f"[proxy] lỗi khi ghi kết quả request: {type(error).__name__}: {error}", flush=True)

    def record_result(self, decision, status, response, usage, action) -> None:
        inspection.finish(decision, status, response, usage, action)


def check_inspector(client: InspectorClient) -> None:
    """Lúc khởi động: inspector phải trả lời được danh sách host, nếu không thì dừng (launcher mở inspector trước)."""
    try:
        client.check_internal()
        hosts = client.hosts()
    except InspectorUnavailable as error:
        sys.exit(f"[proxy] không dùng được inspector {client.url}: {error}")
    print(f"[proxy] inspector {client.url}; giải mã HTTPS cho: {', '.join(hosts) or '(không có)'}; "
          "host khác đi tunnel", flush=True)


def address_present(host: str) -> bool:
    """Địa chỉ có trên máy này không (bind thử cổng 0). 0.0.0.0 luôn có; IP của bridge100 chỉ có khi VM đang chạy."""
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
            probe.bind((host, 0))
        return True
    except OSError:
        return False


def listen_modes(hosts: list[str], port: int, reverse: list[tuple[str, int]] = (),
                 reverse_host: str = "127.0.0.1") -> list[str]:
    """Mode của mitmproxy: HTTP(S) proxy trên mỗi địa chỉ, thêm một listener reverse cho mỗi upstream (chỉ reverse_host)."""
    return [f"regular@{host}:{port}" for host in hosts] + \
        [f"reverse:https://{upstream}@{reverse_host}:{listen}" for upstream, listen in reverse]


async def follow_addresses(master, hosts: list[str], listening: list[str], port: int,
                           every: float = WATCH_EVERY, reverse: list[tuple[str, int]] = (),
                           reverse_host: str = "127.0.0.1") -> None:
    """Nghe thêm địa chỉ khi nó xuất hiện (VM bật), thôi nghe khi nó mất (VM tắt). Địa chỉ đang có luôn được giữ."""
    while True:
        await asyncio.sleep(every)
        present = [h for h in hosts if address_present(h)]
        if present == listening or not present:
            continue
        for host in present:
            if host not in listening:
                print(f"[proxy] nghe thêm tại http://{host}:{port}", flush=True)
        for host in listening:
            if host not in present:
                print(f"[proxy] thôi nghe {host}:{port}: địa chỉ không còn trên máy", flush=True)
        try:
            master.options.update(mode=listen_modes(present, port, reverse, reverse_host))
            listening = present
        except Exception as error:
            print(f"[proxy] không đổi được địa chỉ nghe: {error}", flush=True)


async def serve() -> None:
    from mitmproxy import options
    from mitmproxy.tools.dump import DumpMaster

    if not HOSTS or any(":" in h for h in HOSTS):
        sys.exit("[proxy] PROXY_HOST phải là một hoặc nhiều địa chỉ IPv4 / tên máy, cách nhau bằng dấu phẩy")
    listening = [h for h in HOSTS if address_present(h)]
    if not listening:
        sys.exit(f"[proxy] không địa chỉ nào trong PROXY_HOST có trên máy này: {', '.join(HOSTS)}")
    for host in HOSTS:
        if host not in listening:
            print(f"[proxy] {host} chưa có trên máy (VM chưa bật?): sẽ tự nghe khi địa chỉ xuất hiện", flush=True)
    reverse_host = os.environ.get("PROXY_REVERSE_HOST", "127.0.0.1").strip()
    if reverse_host not in REVERSE_LISTEN_HOSTS:
        sys.exit("[proxy] PROXY_REVERSE_HOST chỉ được là 127.0.0.1 (hoặc 0.0.0.0 trong container)")
    try:
        reverse = parse_reverse(os.environ.get("PROXY_REVERSE", REVERSE_DEFAULT))
    except ValueError as error:
        sys.exit(f"[proxy] {error}")
    CONFDIR.mkdir(parents=True, exist_ok=True, mode=0o700)
    master = DumpMaster(options.Options(listen_port=PORT, confdir=str(CONFDIR)), with_termlog=True,
                        with_dumper=False)
    client = InspectorClient()
    check_inspector(client)
    if traces.KEEP > 0:  # nâng cấp traces.db bản cũ ngay (Admin UI chỉ đọc, không tự nâng cấp được)
        try:
            traces.connect(traces.TRACE_DB).close()
        except Exception as error:
            print(f"[proxy] cảnh báo: không mở được {traces.TRACE_DB}: {type(error).__name__}", flush=True)
    recorder = traces.HostRecorder().start() if traces.KEEP > 0 and traces.HOSTS_KEEP > 0 else None
    store = restore_store.from_env("PROXY_RESTORE_REDIS_URL")
    if store is not None:
        print("[proxy] trả lại giá trị gốc: dùng kho tạm Redis", flush=True)
    master.addons.add(Interceptor(client, recorder=recorder, store=store))
    master.options.update(termlog_verbosity="warn", http3=False,
                          mode=listen_modes(listening, PORT, reverse, reverse_host))
    urls = ", ".join(f"http://{h}:{PORT}" for h in listening)
    print(f"[proxy] mitmproxy nghe tại {urls}  CA: {CONFDIR / 'mitmproxy-ca-cert.pem'}  "
          f"audit: {inspection.AUDIT_LOG}", flush=True)
    for upstream, listen in reverse:
        print(f"[proxy] base URL http://127.0.0.1:{listen} -> https://{upstream} (reverse, không cần CA)", flush=True)
    print("[proxy] sẵn sàng tại", urls, flush=True)
    watcher = asyncio.create_task(follow_addresses(master, HOSTS, listening, PORT, reverse=reverse,
                                                   reverse_host=reverse_host)) if len(HOSTS) > 1 else None
    try:
        await master.run()
    finally:
        if watcher:
            watcher.cancel()
        if recorder:
            recorder.stop()


def main() -> None:
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
