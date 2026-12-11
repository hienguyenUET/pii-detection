#!/usr/bin/env python3
"""Chatbot cài trên mỗi laptop. Chỉ nói chuyện với reverse proxy của công ty.

    uv run client/chat.py --device LT-SALE-01                          # OpenAI (Chat Completions), mặc định
    uv run client/chat.py --device LT-SALE-01 --provider anthropic     # Claude
    uv run client/chat.py --device LT-SALE-01 --model gpt-5.4-mini

Lệnh trong chat:
    /sql <câu SQL>      chạy trên các file data/*.csv (mỗi file một bảng, SQLite trong RAM),
                        kết quả được đính vào câu hỏi kế tiếp
    /csv <customers|contracts>   đính kèm file CSV vào câu hỏi kế tiếp

Dữ liệu khách hàng gốc nằm trong Postgres (schema company), laptop không thấy database: data/*.csv là bản export
seed.py ghi ra cho laptop.
    /reset              xoá lịch sử hội thoại
    /quit               thoát

Máy không giữ API key nào của Anthropic hay OpenAI: thứ duy nhất nó có là device token do
MDM cấp: đọc từ --token-file / DEVICE_TOKEN_FILE (file chỉ chứa token của máy này, như trong
Docker), nếu không có thì từ mdm/tokens.local.json theo --device. SDK anthropic / openai
được cài qua `uv sync`.
"""
import argparse
import csv
import importlib
import json
import os
import re
import sqlite3
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
PRIVATE_TABLES = {"users"}  # tài khoản web UI: không bao giờ nạp / đính vào câu hỏi
INTEGER = re.compile(r"-?(?:0|[1-9][0-9]*)")  # cột toàn số không có số 0 đứng đầu (SĐT, CCCD giữ dạng chữ)
DEFAULT_MODEL = {"anthropic": "claude-opus-5-5", "openai": "gpt-5.5"}
SYSTEM = ("Bạn là trợ lý nội bộ của công ty. Các chuỗi dạng [EMAIL_1], [CUSTOMER_NAME_2]... "
          "là dữ liệu đã được che; giữ nguyên chúng trong câu trả lời, không đoán giá trị thật.")


def quoted(name: str) -> str:
    return '"' + name.replace('"', '""') + '"'


def load_csv(con, path: Path) -> None:
    """Nạp một file CSV thành bảng cùng tên. Cột toàn số nguyên -> INTEGER (so sánh, SUM được), còn lại TEXT."""
    with path.open(encoding="utf-8", newline="") as f:
        rows = list(csv.reader(f))
    if not rows:
        return
    cols, data = rows[0], [r for r in rows[1:] if len(r) == len(rows[0])]
    columns = ", ".join(f"{quoted(c)} INTEGER" if data and all(INTEGER.fullmatch(r[i]) for r in data)
                        else f"{quoted(c)} TEXT" for i, c in enumerate(cols))
    con.execute(f"CREATE TABLE {quoted(path.stem)} ({columns})")
    con.executemany(f"INSERT INTO {quoted(path.stem)} VALUES ({', '.join('?' * len(cols))})", data)


def run_sql(query: str) -> str:
    con = sqlite3.connect(":memory:")
    for path in sorted((ROOT / "data").glob("*.csv")):
        if path.stem not in PRIVATE_TABLES:  # bảng tài khoản không bao giờ được nạp
            load_csv(con, path)
    con.execute("PRAGMA query_only = ON")
    try:
        cur = con.execute(query)
        cols = [c[0] for c in cur.description or []]
        rows = cur.fetchall()
    finally:
        con.close()
    return "\n".join([",".join(cols)] + [",".join(str(v) for v in r) for r in rows])


def ask_anthropic(client, model: str, messages: list) -> dict | None:
    """Stream câu trả lời ra màn hình. Trả về lượt assistant, hoặc None nếu model từ chối."""
    with client.beta.messages.stream(
        model=model,
        max_tokens=16000,
        output_config={"effort": "medium"},
        betas=["server-side-fallback-2026-07-01"],
        fallbacks="default",
        system=SYSTEM,
        messages=messages,
    ) as stream:
        for text in stream.text_stream:
            print(text, end="", flush=True)
        final = stream.get_final_message()
    if final.stop_reason == "refusal":
        return None
    return {"role": "assistant", "content": final.content}


def ask_openai(client, model: str, messages: list) -> dict | None:
    stream = client.chat.completions.create(
        model=model,
        messages=[{"role": "system", "content": SYSTEM}, *messages],
        stream=True,
    )
    parts, refused = [], False
    for chunk in stream:
        if not chunk.choices:
            continue
        delta = chunk.choices[0].delta
        if delta.content:
            print(delta.content, end="", flush=True)
            parts.append(delta.content)
        if getattr(delta, "refusal", None):
            refused = True
    if refused:
        return None
    return {"role": "assistant", "content": "".join(parts)}


def error_text(e) -> str:
    """Lấy câu lỗi của proxy từ body (Anthropic: {"error": {...}}, OpenAI: body = {...})."""
    body = getattr(e, "body", None)
    if isinstance(body, dict):
        inner = body.get("error", body)
        if isinstance(inner, dict) and inner.get("message"):
            return inner["message"]
    return e.message


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", required=True, help="ví dụ LT-HR-01, LT-IT-03, LT-SALE-02")
    ap.add_argument("--provider", choices=["anthropic", "openai"], default="openai")
    ap.add_argument("--model", help="mặc định: " + ", ".join(f"{k}={v}" for k, v in DEFAULT_MODEL.items()))
    ap.add_argument("--proxy", default="http://127.0.0.1:8080")
    ap.add_argument("--token-file", default=os.environ.get("DEVICE_TOKEN_FILE"),
                    help="file chỉ chứa device token của máy này (mặc định: env DEVICE_TOKEN_FILE)")
    args = ap.parse_args()

    sdk = importlib.import_module(args.provider)
    if args.token_file:
        token = Path(args.token_file).read_text(encoding="utf-8").strip()
    else:
        token = json.loads((ROOT / "mdm" / "tokens.local.json").read_text())[args.device]
    model = args.model or DEFAULT_MODEL[args.provider]
    if args.provider == "openai":
        client, ask, name = sdk.OpenAI(api_key=token, base_url=args.proxy + "/openai/v1"), ask_openai, "OpenAI"
    else:
        client, ask, name = sdk.Anthropic(api_key=token, base_url=args.proxy), ask_anthropic, "Claude"
    messages, attachment = [], ""
    print(f"Thiết bị {args.device} -> {args.proxy} ({args.provider}, {model}). Gõ /quit để thoát.")

    while True:
        try:
            line = input("\nBạn: ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not line:
            continue
        if line == "/quit":
            break
        if line == "/reset":
            messages, attachment = [], ""
            print("(đã xoá lịch sử)")
            continue
        if line.startswith("/sql "):
            try:
                result = run_sql(line[5:])
            except sqlite3.Error as e:
                print(f"(lỗi SQL: {e})")
                continue
            attachment += f"\n\n<data source=\"sql\">\n{result}\n</data>"
            print(result + "\n(đã đính kèm vào câu hỏi kế tiếp)")
            continue
        if line.startswith("/csv "):
            path = ROOT / "data" / f"{line[5:].strip()}.csv"
            if not path.exists():
                print(f"(không có file {path.name})")
                continue
            attachment += f"\n\n<data source=\"{path.name}\">\n{path.read_text(encoding='utf-8')}</data>"
            print(f"(đã đính kèm {path.name} vào câu hỏi kế tiếp)")
            continue

        messages.append({"role": "user", "content": line + attachment})
        attachment = ""
        print(f"{name}: ", end="", flush=True)
        try:
            reply = ask(client, model, messages)
        except sdk.AuthenticationError as e:
            print(f"\n(proxy từ chối thiết bị: {error_text(e)})")
            messages.pop()
            continue
        except sdk.PermissionDeniedError as e:
            print(f"\n(bị chặn: {error_text(e)})")
            messages.pop()
            continue
        except sdk.APIConnectionError:
            print(f"\n(không kết nối được proxy {args.proxy})")
            messages.pop()
            continue
        except sdk.APIStatusError as e:
            print(f"\n(lỗi {e.status_code}: {error_text(e)})")
            messages.pop()
            continue
        print()
        if reply is None:
            print(f"({name} từ chối trả lời câu này)")
            messages.pop()
            continue
        messages.append(reply)


if __name__ == "__main__":
    main()
