"""Tài khoản Admin UI (bảng accounts.users, role dept_admin) và phiên đăng nhập.

Mật khẩu: pbkdf2_sha256$<vòng>$<salt hex>$<hash hex>, salt riêng từng người, so sánh hằng thời gian. Phiên: cookie
ký HMAC-SHA256 (username, hạn, thế hệ mật khẩu) bằng khoá trong secrets/admin-session.key (tạo lần đầu, quyền 600).
Đổi mật khẩu hay khoá tài khoản thì phiên cũ hết hiệu lực ngay (mỗi request đọc lại dòng users).

Chuỗi kết nối: ADMIN_DATABASE_URL hoặc ADMIN_DATABASE_URL_FILE (secrets/admin-database.url, do db/setup.py ghi).
"""
import base64
import hashlib
import hmac
import os
import secrets
import time
from pathlib import Path

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

ROOT = Path(__file__).resolve().parent.parent  # network/
URL_FILE = Path(os.environ.get("ADMIN_DATABASE_URL_FILE", ROOT / "secrets" / "admin-database.url"))
KEY_FILE = Path(os.environ.get("ADMIN_SESSION_KEY_FILE", ROOT / "secrets" / "admin-session.key"))
ROUNDS = 600_000
SESSION_HOURS = 12
USERNAME_MAX = 64
ROLES = ("admin", "viewer")


def hash_password(password: str, rounds: int = ROUNDS) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, rounds)
    return f"pbkdf2_sha256${rounds}${salt.hex()}${digest.hex()}"


def check_password(password: str, stored: str) -> bool:
    try:
        scheme, rounds, salt, digest = stored.split("$")
        if scheme != "pbkdf2_sha256":
            return False
        actual = hashlib.pbkdf2_hmac("sha256", password.encode(), bytes.fromhex(salt), int(rounds))
    except (ValueError, TypeError):
        return False
    return hmac.compare_digest(actual.hex(), digest)


# Hash giả để so khi username không tồn tại: thời gian trả lời như nhau, không lộ tài khoản nào có thật.
DUMMY_HASH = hash_password(secrets.token_hex(16), ROUNDS)


def database_url() -> str:
    if url := os.environ.get("ADMIN_DATABASE_URL"):
        return url
    try:
        return URL_FILE.read_text().strip()
    except FileNotFoundError:
        raise RuntimeError(f"thiếu {URL_FILE}: chạy uv run network/db/setup.py") from None


def session_key(path: Path = KEY_FILE) -> bytes:
    try:
        return base64.b64decode(path.read_text().strip())
    except FileNotFoundError:
        pass
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    key = secrets.token_bytes(32)
    try:
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    except FileExistsError:  # tiến trình khác vừa tạo
        return base64.b64decode(path.read_text().strip())
    with os.fdopen(fd, "w") as file:
        file.write(base64.b64encode(key).decode() + "\n")
    return key


class Accounts:
    def __init__(self, url: str | None = None, key: bytes | None = None):
        self.pool = ConnectionPool(url or database_url(), min_size=1, max_size=4, timeout=10, open=False,
                                   name="admin", kwargs={"row_factory": dict_row},
                                   check=ConnectionPool.check_connection)
        self.key = key if key is not None else session_key()

    def open(self) -> "Accounts":
        self.pool.open(wait=True, timeout=10)
        return self

    def close(self) -> None:
        self.pool.close()

    # --- tài khoản ---------------------------------------------------------------------------------------------
    def user(self, username: str) -> dict | None:
        with self.pool.connection() as con:
            return con.execute("SELECT * FROM accounts.users WHERE username = %s", (username,)).fetchone()

    def users(self) -> list[dict]:
        with self.pool.connection() as con:
            return con.execute("SELECT username, role, disabled, created_at, last_login_at FROM accounts.users "
                               "ORDER BY username").fetchall()

    def add(self, username: str, password: str, role: str) -> None:
        self._check(username, password, role)
        try:
            with self.pool.connection() as con:
                con.execute("INSERT INTO accounts.users (username, password_hash, role) VALUES (%s, %s, %s)",
                            (username, hash_password(password), role))
        except psycopg.errors.UniqueViolation:
            raise ValueError(f"đã có tài khoản {username}") from None

    def set_password(self, username: str, password: str) -> None:
        self._check(username, password, "viewer")
        self._update(username, "password_hash = %s", hash_password(password))

    def set_role(self, username: str, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"role chỉ nhận {', '.join(ROLES)}")
        self._update(username, "role = %s", role)

    def set_disabled(self, username: str, disabled: bool) -> None:
        self._update(username, "disabled = %s", disabled)

    def _update(self, username: str, assignment: str, value) -> None:
        with self.pool.connection() as con:
            if con.execute(f"UPDATE accounts.users SET {assignment} WHERE username = %s",
                           (value, username)).rowcount != 1:
                raise ValueError(f"không có tài khoản {username}")

    @staticmethod
    def _check(username: str, password: str, role: str) -> None:
        if not username or len(username) > USERNAME_MAX or not username.isprintable() or username != username.strip():
            raise ValueError(f"username 1..{USERNAME_MAX} ký tự in được, không có khoảng trắng đầu / cuối")
        if len(password) < 12:
            raise ValueError("mật khẩu tối thiểu 12 ký tự")
        if role not in ROLES:
            raise ValueError(f"role chỉ nhận {', '.join(ROLES)}")

    # --- đăng nhập / phiên -------------------------------------------------------------------------------------
    def login(self, username: str, password: str) -> dict | None:
        user = self.user(username) if isinstance(username, str) and 0 < len(username) <= USERNAME_MAX else None
        ok = check_password(password if isinstance(password, str) else "",
                            user["password_hash"] if user else DUMMY_HASH)
        if not ok or user is None or user["disabled"]:
            return None
        with self.pool.connection() as con:
            con.execute("UPDATE accounts.users SET last_login_at = now() WHERE username = %s", (username,))
        return user

    def _sign(self, payload: str) -> str:
        return hmac.new(self.key, payload.encode(), hashlib.sha256).hexdigest()

    @staticmethod
    def _generation(user: dict) -> str:
        """Đổi khi mật khẩu đổi: phiên ký với hash cũ không còn dùng được."""
        return hashlib.sha256(user["password_hash"].encode()).hexdigest()[:16]

    def issue(self, user: dict, now: float | None = None) -> str:
        expires = int((now or time.time()) + SESSION_HOURS * 3600)
        name = base64.urlsafe_b64encode(user["username"].encode()).decode()
        payload = f"{name}.{expires}.{self._generation(user)}"
        return f"{payload}.{self._sign(payload)}"

    def verify(self, token: str | None, now: float | None = None) -> dict | None:
        """User của phiên còn hạn, tài khoản còn mở và mật khẩu chưa đổi; None nếu không."""
        try:
            name, expires, generation, signature = (token or "").split(".")
            if not hmac.compare_digest(self._sign(f"{name}.{expires}.{generation}"), signature):
                return None
            if int(expires) < (now or time.time()):
                return None
            user = self.user(base64.urlsafe_b64decode(name.encode()).decode())
        except (ValueError, UnicodeDecodeError):
            return None
        if user is None or user["disabled"] or not hmac.compare_digest(self._generation(user), generation):
            return None
        return user
