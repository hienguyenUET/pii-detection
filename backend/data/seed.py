#!/usr/bin/env python3
"""Tạo mock data: company.db (SQLite) + customers.csv + contracts.csv, và tài khoản đăng nhập web UI
(accounts.users trong Postgres, cần chạy db/setup.py trước).

    uv run data/seed.py

Toàn bộ là dữ liệu giả. DB và CSV chứa các bản ghi khác nhau để proxy phải học
dữ liệu nhạy cảm từ cả hai nơi. Cột nào nhạy cảm được khai báo trong catalog.json.

Tài khoản web UI: hr1..hr2, it1..it5, sales1..sales4 (theo nhân viên trong mdm/enroll.py),
mật khẩu mặc định "password" (chỉ lưu hash). it1 là admin, còn lại là user.
Chạy lại seed sẽ đặt lại toàn bộ tài khoản và mật khẩu về mặc định (mọi phiên đăng nhập hết hiệu lực vì hash
mật khẩu đổi) và xoá lịch sử chat web (schema chat), vì lịch sử gắn với tài khoản (khoá ngoại).
company.db chỉ có dữ liệu khách hàng: file này được mount vào mọi laptop (/sql), không chứa tài khoản.
"""
import csv
import sqlite3
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path[:0] = [str(HERE.parent), str(HERE.parent / "mdm")]
from web import database  # noqa: E402
from web.auth import hash_password  # noqa: E402
from enroll import STAFF, device_id_for  # noqa: E402

USERNAME_PREFIX = {"HR": "hr", "IT": "it", "Sale": "sales"}
ADMINS = {"it1"}
DEFAULT_PASSWORD = "password"  # demo: mọi tài khoản dùng chung, nên đổi trước khi dùng thật

CUSTOMER_COLS = ["customer_id", "nationality", "full_name", "name_latin", "name_kana", "email",
                 "phone", "national_id", "address", "city", "segment"]
CONTRACT_COLS = ["contract_id", "customer_id", "product", "value_vnd", "bank_account",
                 "tax_code", "signed_date", "status", "sales_owner"]

# --- Nằm trong DB (hệ thống CRM chính) ---
DB_CUSTOMERS = [
    ("KH001", "VN", "Nguyễn Văn An", "", "", "an.nguyen@mail.example", "0912345678", "001089001234",
     "12 Lý Thường Kiệt, Hoàn Kiếm", "Hà Nội", "Doanh nghiệp"),
    ("KH002", "VN", "Trần Thị Bích Ngọc", "", "", "ngoc.tran@mail.example", "0987654321", "079190005678",
     "45 Nguyễn Huệ, Quận 1", "TP. Hồ Chí Minh", "Cá nhân"),
    ("KH003", "VN", "Lê Hoàng Phúc", "", "", "phuc.le@mail.example", "0909112233", "048085009876",
     "78 Bạch Đằng, Hải Châu", "Đà Nẵng", "Doanh nghiệp"),
    ("KH004", "VN", "Phạm Thị Hồng", "", "", "hong.pham@mail.example", "0356789012", "031195004321",
     "9 Trần Phú, Ngô Quyền", "Hải Phòng", "Cá nhân"),
    ("KH005", "VN", "Võ Minh Quân", "", "", "quan.vo@mail.example", "0778899001", "092088007654",
     "23 Hòa Bình, Ninh Kiều", "Cần Thơ", "Doanh nghiệp"),
    ("KH006", "VN", "Đặng Thu Trang", "", "", "trang.dang@mail.example", "0834455667", "001192003456",
     "101 Kim Mã, Ba Đình", "Hà Nội", "Cá nhân"),
    # Khách Nhật: national_id = My Number (12 số), SĐT Nhật, địa chỉ có mã bưu điện 〒
    ("KH011", "JP", "山田 太郎", "Yamada Taro", "ヤマダ タロウ", "taro.yamada@mail.example",
     "090-4821-3307", "482019375610", "〒100-0005 東京都千代田区丸の内2-7-3", "東京", "Doanh nghiệp"),
    ("KH012", "JP", "佐藤 花子", "Sato Hanako", "サトウ ハナコ", "hanako.sato@mail.example",
     "080-6614-2095", "530718264903", "〒530-0001 大阪府大阪市北区梅田3-4-5", "大阪", "Cá nhân"),
    ("KH013", "JP", "鈴木 健一", "Suzuki Kenichi", "スズキ ケンイチ", "kenichi.suzuki@mail.example",
     "070-3388-1452", "617204958331", "〒460-0008 愛知県名古屋市中区栄2-11-8", "名古屋", "Doanh nghiệp"),
]
DB_CONTRACTS = [
    ("HD2026-001", "KH001", "Phần mềm ERP - gói Pro", 1250000000, "0011004567890",
     "0101234567", "2026-02-15", "Đang hiệu lực", "Hoàng Anh Khoa"),
    ("HD2026-002", "KH002", "Bảo hiểm sức khỏe cá nhân", 45000000, "19034567812345",
     "", "2026-03-02", "Đang hiệu lực", "Đỗ Phương Linh"),
    ("HD2026-003", "KH003", "Thuê máy chủ cloud 12 tháng", 360000000, "0451000123456",
     "0401234567", "2026-04-10", "Chờ ký", "Ngô Văn Tài"),
    ("HD2026-004", "KH005", "Phần mềm CRM - gói Basic", 180000000, "3100212345678",
     "1801234567", "2026-05-20", "Đang hiệu lực", "Vũ Hải Yến"),
    ("HD2026-005", "KH006", "Gói tư vấn tài chính", 25000000, "0071005432198",
     "", "2026-06-01", "Đã kết thúc", "Hoàng Anh Khoa"),
    ("HD2026-006", "KH004", "Bảo hiểm xe ô tô", 12500000, "101876543210",
     "", "2026-07-12", "Đang hiệu lực", "Đỗ Phương Linh"),
    ("HD2026-007", "KH011", "Phần mềm ERP - gói Enterprise", 3200000000, "3812045",
     "4010001098765", "2026-08-03", "Đang hiệu lực", "Hoàng Anh Khoa"),
    ("HD2026-008", "KH012", "Bảo hiểm sức khỏe cá nhân", 52000000, "6120398",
     "", "2026-09-18", "Chờ ký", "Vũ Hải Yến"),
]

# --- Nằm trong file CSV (export của phòng Sale / hợp đồng lưu trữ) ---
CSV_CUSTOMERS = [
    ("KH007", "VN", "Bùi Quang Huy", "", "", "huy.bui@mail.example", "0961122334", "036087002345",
     "56 Lê Lợi, TP. Huế", "Huế", "Doanh nghiệp"),
    ("KH008", "VN", "Hồ Ngọc Lan", "", "", "lan.ho@mail.example", "0393344556", "075193006789",
     "14 Võ Văn Tần, Quận 3", "TP. Hồ Chí Minh", "Cá nhân"),
    ("KH009", "VN", "Ngô Đức Thắng", "", "", "thang.ngo@mail.example", "0705566778", "038090001122",
     "33 Quang Trung, Vinh", "Nghệ An", "Doanh nghiệp"),
    ("KH010", "VN", "Lý Mỹ Duyên", "", "", "duyen.ly@mail.example", "0587788990", "080196003344",
     "7 Hùng Vương, Biên Hòa", "Đồng Nai", "Cá nhân"),
    ("KH014", "JP", "高橋 美咲", "Takahashi Misaki", "タカハシ ミサキ", "misaki.takahashi@mail.example",
     "090-7745-0938", "702846193057", "〒810-0001 福岡県福岡市中央区天神4-6-2", "福岡", "Cá nhân"),
    ("KH015", "JP", "田中 翔太", "Tanaka Shota", "タナカ ショウタ", "shota.tanaka@mail.example",
     "03-5512-8840", "815930472618", "〒060-0005 北海道札幌市中央区北5条西6-1", "札幌", "Doanh nghiệp"),
]
CSV_CONTRACTS = [
    ("HD2025-101", "KH007", "Phần mềm ERP - gói Enterprise", 2400000000, "0061001234567",
     "3301234567", "2025-09-01", "Đang hiệu lực", "Hoàng Anh Khoa"),
    ("HD2025-102", "KH008", "Bảo hiểm nhân thọ", 96000000, "1023456789012",
     "", "2025-10-15", "Đang hiệu lực", "Đỗ Phương Linh"),
    ("HD2025-103", "KH009", "Thuê máy chủ cloud 24 tháng", 640000000, "0201000765432",
     "2901234567", "2025-11-20", "Đã kết thúc", "Ngô Văn Tài"),
    ("HD2025-104", "KH010", "Gói tư vấn tài chính", 30000000, "19035550001111",
     "", "2025-12-05", "Đang hiệu lực", "Vũ Hải Yến"),
    ("HD2025-105", "KH015", "Thuê máy chủ cloud 12 tháng", 410000000, "2049183",
     "6430001055512", "2025-12-20", "Đang hiệu lực", "Ngô Văn Tài"),
]


def user_rows() -> list[tuple]:
    rows = []
    for dept, people in STAFF.items():
        for i, name in enumerate(people, 1):
            username = f"{USERNAME_PREFIX[dept]}{i}"
            role = "admin" if username in ADMINS else "user"
            rows.append((username, hash_password(DEFAULT_PASSWORD), role, dept, name, device_id_for(dept, i)))
    return rows


def write_db(path: Path) -> None:
    path.unlink(missing_ok=True)
    con = sqlite3.connect(path)
    con.execute(f"CREATE TABLE customers ({', '.join(CUSTOMER_COLS)}, PRIMARY KEY(customer_id))")
    con.execute(f"CREATE TABLE contracts ({', '.join(CONTRACT_COLS)}, PRIMARY KEY(contract_id))")
    con.executemany(f"INSERT INTO customers VALUES ({','.join('?' * len(CUSTOMER_COLS))})", DB_CUSTOMERS)
    con.executemany(f"INSERT INTO contracts VALUES ({','.join('?' * len(CONTRACT_COLS))})", DB_CONTRACTS)
    con.commit()
    con.close()


def write_csv(path: Path, cols, rows) -> None:
    with path.open("w", encoding="utf-8", newline="") as f:
        w = csv.writer(f)
        w.writerow(cols)
        w.writerows(rows)


def write_accounts(if_empty: bool = False) -> bool:
    """Đặt lại accounts.users về tài khoản mẫu; lịch sử chat đi theo (TRUNCATE ... CASCADE), phiên thu hồi xoá
    luôn. if_empty: chỉ ghi khi bảng còn trống. Trả True nếu đã ghi."""
    with database.connect() as con:
        database.ensure_schema(con)
        if if_empty and con.execute("SELECT 1 FROM accounts.users LIMIT 1").fetchone():
            return False
        con.execute("TRUNCATE accounts.users, chat.revoked_sessions, chat.session_epochs CASCADE")
        with con.cursor() as cur:
            cur.executemany("INSERT INTO accounts.users (username, password_hash, role, department, full_name, "
                            "device_id) VALUES (%s, %s, %s, %s, %s, %s)", user_rows())
    return True


if __name__ == "__main__":
    # --if-empty (init của Docker): giữ dữ liệu đã có, chỉ tạo phần còn thiếu.
    if_empty = "--if-empty" in sys.argv[1:]
    if not (if_empty and (HERE / "company.db").exists()):
        write_db(HERE / "company.db")
        write_csv(HERE / "customers.csv", CUSTOMER_COLS, CSV_CUSTOMERS)
        write_csv(HERE / "contracts.csv", CONTRACT_COLS, CSV_CONTRACTS)
        print(f"DB : {HERE / 'company.db'} ({len(DB_CUSTOMERS)} khách hàng, {len(DB_CONTRACTS)} hợp đồng)")
        print(f"CSV: {HERE / 'customers.csv'} ({len(CSV_CUSTOMERS)} khách hàng)")
        print(f"CSV: {HERE / 'contracts.csv'} ({len(CSV_CONTRACTS)} hợp đồng)")
    try:
        written = write_accounts(if_empty)
    except (RuntimeError, database.Error) as error:
        sys.exit(f"Không ghi được tài khoản vào Postgres: {error}")
    if written:
        print(f"Users: {sum(map(len, STAFF.values()))} tài khoản trong accounts.users (Postgres), admin: "
              f"{', '.join(sorted(ADMINS))}, mật khẩu mặc định \"{DEFAULT_PASSWORD}\"; lịch sử chat web đã làm trống")
