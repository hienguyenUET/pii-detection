"""Tài khoản đăng nhập (cho web UI sau này): bảng `users` trong data/company.db, tạo bởi data/seed.py.

Mật khẩu chỉ lưu dạng PBKDF2-SHA256 với salt riêng từng người, không bao giờ lưu nguyên văn.
Bảng này không nằm trong data/catalog.json nên detector không đọc, và client/chat.py chặn
/sql đọc bảng này để hash mật khẩu không bị gửi lên AI.
Chỉ dùng thư viện chuẩn.
"""
import hashlib
import hmac
import secrets

ITERATIONS = 600_000
ROLES = ("user", "admin")

USERS_SCHEMA = """CREATE TABLE users (
    username      TEXT PRIMARY KEY,
    password_hash TEXT NOT NULL,
    role          TEXT NOT NULL CHECK (role IN ('user', 'admin')),
    department    TEXT NOT NULL,   -- trùng khoá phòng ban trong proxy/policy.json
    full_name     TEXT NOT NULL,
    device_id     TEXT             -- laptop MDM của người đó (mdm/devices.json)
)"""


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
