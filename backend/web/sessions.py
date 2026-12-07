"""Phiên đăng nhập web kiểu AWS: token tự chứa, ký HMAC-SHA256, máy chủ chỉ giữ khoá ký.

Cookie dept_session = v1.<payload>.<chữ ký>, payload (base64url, JSON):
    u    username
    c    dấu mật khẩu: HMAC(khoá, users.password_hash). Đổi / đặt lại mật khẩu (kể cả chạy lại seed) là token cũ
         hết hiệu lực; payload đọc được ở trình duyệt nhưng dấu này không lộ gì về mật khẩu.
    i    id phiên (ngẫu nhiên), dùng khi đăng xuất
    iat  lúc đăng nhập, exp = iat + WEB_SESSION_TTL_HOURS (24) giờ; không gia hạn khi dùng
Backend không lưu phiên nào: khởi động lại hay chạy nhiều backend dùng chung khoá thì phiên vẫn còn.
Thu hồi sớm (bảng trong schema chat của Postgres, xem history.py): đăng xuất chặn đúng id phiên đến khi hết hạn;
đổi tên / xoá tài khoản chặn mọi token của username đó phát hành trước thời điểm ấy (như "Revoke active
sessions" của IAM role, điều kiện aws:TokenIssueTime).

Khoá ký: WEB_SESSION_KEY_FILE (mặc định backend/secrets/session.key), mỗi dòng một khoá 32 byte dạng hex.
Dòng đầu dùng để ký, mọi dòng dùng để kiểm tra, nên đổi khoá không làm ai bị đăng xuất. File được tạo khi chưa có
(quyền 600, thư mục 700), đọc lại khi đổi nội dung (không cần khởi động lại backend), file hỏng hoặc quyền rộng
hơn 600 thì mọi request cần đăng nhập bị từ chối (fail closed). Ai có khoá là tự tạo được phiên cho mọi tài khoản:
không commit, không đóng vào image, chỉ mount vào backend; triển khai thật thì lấy từ Secrets Manager / KMS.

    uv run python -m web.sessions rotate       # thêm khoá mới để ký, giữ khoá đang dùng để kiểm tra phiên cũ
    uv run python -m web.sessions revoke-all   # thay toàn bộ bằng một khoá mới: mọi phiên hết hiệu lực
    uv run python -m web.sessions status       # số khoá, không in khoá
"""
import base64
import binascii
import hashlib
import hmac
import json
import os
import secrets
import stat
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from threading import Lock

ROOT = Path(__file__).resolve().parent.parent  # backend/
KEY_FILE = Path(os.environ.get('WEB_SESSION_KEY_FILE', ROOT / 'secrets' / 'session.key'))
TTL = int(float(os.environ.get('WEB_SESSION_TTL_HOURS', '24')) * 3600)  # giây
VERSION = 'v1'
KEY_BYTES = 32
KEEP_KEYS = 2  # rotate: khoá mới + khoá đang ký
MAX_TOKEN = 1024


class SessionKeyError(Exception):
    pass


@dataclass(frozen=True)
class Session:
    username: str
    id: str
    issued_at: int  # epoch ms
    expires_at: int
    credential: str
    key: bytes

    def matches(self, password_hash: str) -> bool:
        return hmac.compare_digest(self.credential, credential(self.key, password_hash))


def now_ms() -> int:
    return int(time.time() * 1000)


def credential(key: bytes, password_hash: str) -> str:
    return hmac.new(key, b'credential:' + password_hash.encode(), hashlib.sha256).hexdigest()[:32]


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b'=').decode()


def _unb64(text: str) -> bytes:
    return base64.urlsafe_b64decode(text + '=' * (-len(text) % 4))


def _sign(key: bytes, signed: str) -> bytes:
    return hmac.new(key, signed.encode(), hashlib.sha256).digest()


def issue(keys: list[bytes], username: str, password_hash: str, now: int | None = None) -> tuple[str, Session]:
    """Token mới ký bằng khoá đầu."""
    key = keys[0]
    now = now_ms() if now is None else now
    claims = {'u': username, 'c': credential(key, password_hash), 'i': secrets.token_urlsafe(12),
              'iat': now, 'exp': now + TTL * 1000}
    signed = f'{VERSION}.{_b64(json.dumps(claims, separators=(",", ":"), ensure_ascii=False).encode())}'
    session = Session(claims['u'], claims['i'], claims['iat'], claims['exp'], claims['c'], key)
    return f'{signed}.{_b64(_sign(key, signed))}', session


def verify(keys: list[bytes], token: str, now: int | None = None) -> Session | None:
    """Session nếu chữ ký đúng (bất kỳ khoá nào) và chưa hết hạn, None nếu không. Chưa xét thu hồi / mật khẩu."""
    if not token or len(token) > MAX_TOKEN:
        return None
    parts = token.split('.')
    if len(parts) != 3 or parts[0] != VERSION:
        return None
    try:
        signature = _unb64(parts[2])
    except (ValueError, binascii.Error):
        return None
    signed = f'{parts[0]}.{parts[1]}'
    key = next((key for key in keys if hmac.compare_digest(_sign(key, signed), signature)), None)
    if key is None:
        return None
    try:
        claims = json.loads(_unb64(parts[1]))
    except (ValueError, binascii.Error):
        return None
    if not (isinstance(claims, dict) and all(isinstance(claims.get(name), str) for name in ('u', 'c', 'i'))
            and all(type(claims.get(name)) is int for name in ('iat', 'exp'))):
        return None
    if claims['exp'] <= (now_ms() if now is None else now):
        return None
    return Session(claims['u'], claims['i'], claims['iat'], claims['exp'], claims['c'], key)


def _write(path: Path, keys: list[bytes]) -> None:
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    tmp = path.with_name(f'.{path.name}.{secrets.token_hex(4)}.tmp')
    fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as file:
        file.write(''.join(key.hex() + '\n' for key in keys))
    os.replace(tmp, path)


def read_keys(path: Path) -> list[bytes]:
    if os.name == 'posix' and stat.S_IMODE(path.stat().st_mode) & 0o077:
        raise SessionKeyError(f'{path}: quyền phải là 600 (chmod 600 {path})')
    try:
        keys = [bytes.fromhex(line.strip()) for line in path.read_text().splitlines() if line.strip()]
    except ValueError as error:
        raise SessionKeyError(f'{path}: mỗi dòng phải là một khoá hex') from error
    if not keys or any(len(key) != KEY_BYTES for key in keys):
        raise SessionKeyError(f'{path}: cần ít nhất một khoá, mỗi khoá {KEY_BYTES} byte ({KEY_BYTES * 2} ký tự hex)')
    return keys


class Keyring:
    """Khoá ký đọc từ file, đọc lại khi file đổi (mtime / size / inode). Lỗi thì raise ở mọi lần gọi."""

    def __init__(self, path: Path):
        self.path = path
        self._lock = Lock()
        self._stamp = None
        self._keys = None

    def keys(self) -> list[bytes]:
        with self._lock:
            try:
                info = self.path.stat()
            except FileNotFoundError:
                try:
                    _write_new(self.path)
                except FileExistsError:
                    pass  # tiến trình khác vừa tạo
                info = self.path.stat()
            stamp = (info.st_mtime_ns, info.st_size, info.st_ino, info.st_mode)
            if stamp != self._stamp:
                self._keys, self._stamp = None, None
                self._keys = read_keys(self.path)
                self._stamp = stamp
            return self._keys


def _write_new(path: Path) -> None:
    """Tạo file khoá khi chưa có; không ghi đè file đã có."""
    path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
    with os.fdopen(fd, 'w') as file:
        file.write(secrets.token_bytes(KEY_BYTES).hex() + '\n')


def main(argv: list[str]) -> None:
    command = argv[0] if len(argv) == 1 else ''
    if command not in ('rotate', 'revoke-all', 'status'):
        sys.exit('Dùng: python -m web.sessions rotate | revoke-all | status')
    keys = Keyring(KEY_FILE).keys()
    if command == 'rotate':
        _write(KEY_FILE, [secrets.token_bytes(KEY_BYTES), *keys][:KEEP_KEYS])
        print(f'{KEY_FILE}: đã thêm khoá mới để ký; phiên ký bằng khoá cũ vẫn dùng được đến khi hết hạn.')
    elif command == 'revoke-all':
        _write(KEY_FILE, [secrets.token_bytes(KEY_BYTES)])
        print(f'{KEY_FILE}: đã thay toàn bộ khoá; mọi phiên đăng nhập hết hiệu lực.')
    else:
        print(f'{KEY_FILE}: {len(keys)} khoá (dòng đầu dùng để ký), phiên hết hạn sau {TTL // 3600} giờ.')


if __name__ == '__main__':
    main(sys.argv[1:])
