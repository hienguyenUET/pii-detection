#!/usr/bin/env python3
"""Chatbot cài trên mỗi laptop. Chỉ nói chuyện với reverse proxy của công ty.

    python3 client/chat.py --device LT-SALE-01

Lệnh trong chat:
    /sql <câu SQL>      chạy trên data/company.db, kết quả được đính vào câu hỏi kế tiếp
    /csv <customers|contracts>   đính kèm file CSV vào câu hỏi kế tiếp
    /reset              xoá lịch sử hội thoại
    /quit               thoát

Máy không giữ API key nào của Anthropic: thứ duy nhất nó có là device token do MDM
cấp (ở demo này đọc từ mdm/tokens.local.json theo --device).
"""
import argparse
import json
import sqlite3
from pathlib import Path

import anthropic

ROOT = Path(__file__).resolve().parent.parent
MODEL = "claude-opus-5-5"


def run_sql(query: str) -> str:
    con = sqlite3.connect(f"file:{ROOT / 'data' / 'company.db'}?mode=ro", uri=True)
    try:
        cur = con.execute(query)
        cols = [c[0] for c in cur.description or []]
        rows = cur.fetchall()
    finally:
        con.close()
    return "\n".join([",".join(cols)] + [",".join(str(v) for v in r) for r in rows])


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--device", required=True, help="ví dụ LT-HR-01, LT-IT-03, LT-SALE-02")
    ap.add_argument("--proxy", default="http://127.0.0.1:8080")
    args = ap.parse_args()

    token = json.loads((ROOT / "mdm" / "tokens.local.json").read_text())[args.device]
    client = anthropic.Anthropic(api_key=token, base_url=args.proxy)
    messages, attachment = [], ""
    print(f"Thiết bị {args.device} -> {args.proxy}. Gõ /quit để thoát.")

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
            attachment += f"\n\n<data source=\"company.db\">\n{result}\n</data>"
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
        print("Claude: ", end="", flush=True)
        try:
            with client.beta.messages.stream(
                model=MODEL,
                max_tokens=16000,
                output_config={"effort": "medium"},
                betas=["server-side-fallback-2026-07-01"],
                fallbacks="default",
                system="Bạn là trợ lý nội bộ của công ty. Các chuỗi dạng [EMAIL_1], [CUSTOMER_NAME_2]... "
                       "là dữ liệu đã được che; giữ nguyên chúng trong câu trả lời, không đoán giá trị thật.",
                messages=messages,
            ) as stream:
                for text in stream.text_stream:
                    print(text, end="", flush=True)
                final = stream.get_final_message()
        except anthropic.AuthenticationError as e:
            print(f"\n(proxy từ chối thiết bị: {e.message})")
            messages.pop()
            continue
        except anthropic.PermissionDeniedError as e:
            print(f"\n(bị chặn: {e.message})")
            messages.pop()
            continue
        except anthropic.APIConnectionError:
            print(f"\n(không kết nối được proxy {args.proxy})")
            messages.pop()
            continue
        except anthropic.APIStatusError as e:
            print(f"\n(lỗi {e.status_code}: {e.message})")
            messages.pop()
            continue
        print()
        if final.stop_reason == "refusal":
            print("(Claude từ chối trả lời câu này)")
            messages.pop()
            continue
        messages.append({"role": "assistant", "content": final.content})


if __name__ == "__main__":
    main()
