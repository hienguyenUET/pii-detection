#!/usr/bin/env python3
"""Proxy tầng mạng bằng mitmproxy: adapter mỏng gọi inspector (inspector.py) để che dữ liệu.

    cd network && uv run proxy                 # NER, vision, inspector, Admin UI rồi proxy (stack.py)
    cd network && uv run proxy --no-services   # chỉ proxy (inspector phải đang chạy)

Process này ra được internet nên không giữ credential Postgres, không nạp lõi che, không gọi NER / vision: mọi quyết
định hỏi inspector (PROXY_INSPECTOR_URL, địa chỉ nội bộ). Chỉ giữ dữ liệu chưa che trong bộ nhớ của request đang xử lý.

Client đặt HTTP(S) proxy là http://127.0.0.1:8080 và tin CA trong secrets/mitmproxy/ (README). Không cần API key:
credential của người dùng (OAuth của Claude Code, cookie của web) đi nguyên văn tới provider, chỉ body được che.

- CONNECT / ClientHello tới host KHÔNG có trong bảng endpoint: đi tunnel, proxy không giải mã, không ghi gì.
- Host có trong bảng: giải mã; mỗi request gửi inspector một lần (che / cho qua / chặn theo bảng endpoint).
- Mọi lỗi (inspector tắt / trả sai, policy, hook của addon) -> chặn. Không hỏi được danh sách host thì từ chối cả
  CONNECT, không giải mã gì.
- Phản hồi luôn đi thẳng (stream), không bị đệm; trace chỉ giữ phần đầu / đuôi của phản hồi cho endpoint mask.

Biến môi trường (.env): PROXY_HOST (127.0.0.1; nhiều địa chỉ cách nhau bằng dấu phẩy, vd. 127.0.0.1,192.168.64.1
cho VM UTM "Shared Network": địa chỉ chưa có trên máy (VM chưa bật) thì tự nghe khi nó xuất hiện, tự thôi khi nó mất),
PROXY_PORT (8080), PROXY_CONFDIR (secrets/mitmproxy: CA),
PROXY_MAX_BODY_BYTES (body request lớn nhất được quét, mặc định 32 MiB; lớn hơn -> chặn), PROXY_INSPECTOR_URL
(http://127.0.0.1:8092), PROXY_INSPECT_TIMEOUT (300 giây), PROXY_AUDIT_LOG, PROXY_TRACE_DB.
"""
import asyncio
import os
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
from mitmproxy.net import encoding  # noqa: E402

try:  # import từ test (package proxy)
    from . import inspection, traces
    from .inspector_client import InspectorClient, InspectorUnavailable
except ImportError:  # chạy trực tiếp: python proxy/interceptor.py
    import inspection  # noqa: E402
    import traces  # noqa: E402
    from inspector_client import InspectorClient, InspectorUnavailable  # noqa: E402

HOSTS = [h.strip() for h in os.environ.get("PROXY_HOST", "127.0.0.1").split(",") if h.strip()]
WATCH_EVERY = 3.0  # giây giữa hai lần xem địa chỉ nghe có xuất hiện / mất (interface của VM)
PORT = int(os.environ.get("PROXY_PORT", "8080"))
CONFDIR = Path(os.environ.get("PROXY_CONFDIR", ROOT / "secrets" / "mitmproxy"))
MAX_BODY = int(os.environ.get("PROXY_MAX_BODY_BYTES", str(32 * 1024 * 1024)))
KEY = "dept"  # flow.metadata[KEY]: Decision của request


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


def sender(flow: http.HTTPFlow) -> dict:
    """Máy (IP của kết nối client) và ứng dụng (đoán từ User-Agent) gửi request. Chưa phải danh tính người dùng
    (giai đoạn 3). Không lỗi được: thiếu thông tin thì để trống."""
    try:
        peer = flow.client_conn.peername
        addr = str(peer[0]) if peer else ""
    except Exception:
        addr = ""
    if addr.startswith("::ffff:"):  # IPv4 qua socket IPv6
        addr = addr[7:]
    return {"client_addr": addr[:64], "client_app": inspection.client_app(flow.request.headers.get("user-agent"))}


class Interceptor:
    def __init__(self, client: InspectorClient | None = None, max_body: int = MAX_BODY):
        self.client, self.max_body = client or InspectorClient(), max_body

    def declared(self, host: str | None) -> bool | None:
        return self.client.declared(host)

    # --- kết nối ---------------------------------------------------------------------------------------------------
    async def http_connect(self, flow: http.HTTPFlow) -> None:
        """CONNECT: kho policy lỗi -> từ chối (không biết host nào phải giải mã, không cho đi tunnel)."""
        try:
            if await asyncio.to_thread(self.declared, flow.request.host) is None:
                flow.response = http.Response.make(503, b"Proxy: khong kiem tra duoc policy, ket noi bi chan\n")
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
        if declared is False:
            return  # HTTP thường tới host không khai báo: không xem, không ghi, không gửi inspector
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
    def responseheaders(self, flow: http.HTTPFlow) -> None:
        decision = flow.metadata.get(KEY)
        if decision is None or flow.metadata.get("dept_blocked"):
            flow.response.stream = True  # không đệm phản hồi
            return
        capture = Capture(keep=decision.store_response)
        flow.metadata["dept_capture"] = capture
        flow.response.stream = capture

    async def response(self, flow: http.HTTPFlow) -> None:
        decision = flow.metadata.pop(KEY, None)
        if decision is None:
            return
        try:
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


def listen_modes(hosts: list[str], port: int) -> list[str]:
    return [f"regular@{host}:{port}" for host in hosts]


async def follow_addresses(master, hosts: list[str], listening: list[str], port: int,
                           every: float = WATCH_EVERY) -> None:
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
            master.options.update(mode=listen_modes(present, port))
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
    master.addons.add(Interceptor(client))
    master.options.update(termlog_verbosity="warn", http3=False, mode=listen_modes(listening, PORT))
    urls = ", ".join(f"http://{h}:{PORT}" for h in listening)
    print(f"[proxy] mitmproxy nghe tại {urls}  CA: {CONFDIR / 'mitmproxy-ca-cert.pem'}  "
          f"audit: {inspection.AUDIT_LOG}", flush=True)
    print("[proxy] sẵn sàng tại", urls, flush=True)
    watcher = asyncio.create_task(follow_addresses(master, HOSTS, listening, PORT)) if len(HOSTS) > 1 else None
    try:
        await master.run()
    finally:
        if watcher:
            watcher.cancel()


def main() -> None:
    try:
        asyncio.run(serve())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
