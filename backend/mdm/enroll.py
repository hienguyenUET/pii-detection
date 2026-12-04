#!/usr/bin/env python3
"""Giả lập MDM: đăng ký 11 laptop (HR 2, IT 5, Sale 4) và cấp device token.

    uv run mdm/enroll.py            # tạo nếu chưa có
    uv run mdm/enroll.py --force    # cấp lại toàn bộ token

- devices.json       : inventory mà proxy đọc. Chỉ lưu sha256 của token.
- tokens.local.json  : token gốc. Thực tế MDM đẩy từng token xuống đúng máy đó
                       (keychain / file chỉ root đọc được); file này chỉ để demo.
- tokens/<máy>.token : token gốc tách riêng từng máy, để mỗi container client trong
                       docker-compose.yml chỉ được mount token của chính nó.
                       Chạy lại không --force thì chỉ tạo lại các file này từ tokens.local.json.
"""
import hashlib
import json
import secrets
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
DEVICES = HERE / "devices.json"
TOKENS = HERE / "tokens.local.json"
TOKEN_DIR = HERE / "tokens"

STAFF = {
    "HR": ["Nguyễn Thu Hà", "Trần Minh Thư"],
    "IT": ["Lê Quốc Huy", "Phạm Đức Long", "Võ Thanh Tùng", "Đặng Ngọc Mai", "Bùi Gia Bảo"],
    "Sale": ["Hoàng Anh Khoa", "Đỗ Phương Linh", "Ngô Văn Tài", "Vũ Hải Yến"],
}


def device_id_for(dept: str, i: int) -> str:
    return f"LT-{dept.upper()}-{i:02d}"


def write_token_files(tokens: dict[str, str]) -> None:
    TOKEN_DIR.mkdir(mode=0o700, exist_ok=True)
    for device_id, token in tokens.items():
        path = TOKEN_DIR / f"{device_id}.token"
        path.write_text(token + "\n", encoding="utf-8")
        path.chmod(0o600)


def main() -> None:
    if DEVICES.exists() and "--force" not in sys.argv:
        print(f"{DEVICES} đã tồn tại, giữ nguyên (dùng --force để cấp lại).")
        if TOKENS.exists():
            write_token_files(json.loads(TOKENS.read_text(encoding="utf-8")))
        return
    devices, tokens = [], {}
    for dept, people in STAFF.items():
        for i, name in enumerate(people, 1):
            device_id = device_id_for(dept, i)
            token = f"mdm-{device_id.lower()}-{secrets.token_hex(16)}"
            tokens[device_id] = token
            devices.append({
                "device_id": device_id,
                "user": name,
                "department": dept,
                "managed": True,
                "status": "active",  # đổi thành "revoked" để thu hồi máy
                "token_sha256": hashlib.sha256(token.encode()).hexdigest(),
            })
    DEVICES.write_text(json.dumps({"devices": devices}, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    TOKENS.write_text(json.dumps(tokens, indent=2) + "\n", encoding="utf-8")
    TOKENS.chmod(0o600)
    write_token_files(tokens)
    for d in devices:
        print(f"{d['device_id']:<12} {d['department']:<5} {d['user']}")
    print(f"\nĐã ghi {DEVICES}, {TOKENS} và {TOKEN_DIR}/")


if __name__ == "__main__":
    main()
