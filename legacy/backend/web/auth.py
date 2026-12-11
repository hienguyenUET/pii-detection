"""Tài khoản đăng nhập web: bảng accounts.users trong Postgres (web/database.py), tạo bởi data/seed.py.

Mật khẩu chỉ lưu dạng PBKDF2-SHA256 với salt riêng từng người, không bao giờ lưu nguyên văn.
Laptop chỉ có bản export CSV của schema company (data/*.csv, cho /sql), không thấy bảng này nên không thấy hash;
role của proxy chỉ được SELECT (phòng ban, quyền admin, tài khoản của laptop). Phần băm mật khẩu chỉ dùng thư viện chuẩn.
"""
import hashlib
import hmac
import secrets

ITERATIONS = 600_000
ROLES = ("user", "admin")

USERS_SCHEMA = """
CREATE TABLE IF NOT EXISTS accounts.users (
    username      TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('user', 'admin')),
    department    TEXT NOT NULL,   -- trùng khoá phòng ban của policy masking đang kích hoạt (proxy)
    full_name     TEXT NOT NULL,
    device_id     TEXT             -- laptop MDM của người đó (mdm/devices.json)
);
CREATE INDEX IF NOT EXISTS users_by_device ON accounts.users (device_id);
"""


def hash_password(password: str, iterations: int = ITERATIONS) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, iterations)
    return f"pbkdf2_sha256${iterations}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, iterations, salt, digest = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        got = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(iterations))
    except ValueError:
        return False
    return hmac.compare_digest(got.hex(), digest)
