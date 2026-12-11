"""Dữ liệu khách hàng giả (schema company trong Postgres): khách hàng, hợp đồng.

Backend (dept_backend) sở hữu schema, data/seed.py ghi; proxy (dept_proxy) chỉ SELECT để dựng bộ từ điển che
(cột nào nhạy cảm: data/catalog.json). Laptop không thấy Postgres: seed.py xuất thêm data/customers.csv +
data/contracts.csv (bản export trên laptop, cho /sql và /csv của client/chat.py).

company.revision tăng mỗi lần customers / contracts đổi (trigger theo câu lệnh, cả TRUNCATE): proxy hỏi số này
để biết khi nào dựng lại từ điển, không phải đọc lại cả bảng.
"""
import csv
from pathlib import Path

SCHEMA = """
CREATE TABLE IF NOT EXISTS company.customers (
    customer_id TEXT PRIMARY KEY,
    nationality TEXT NOT NULL,
    full_name   TEXT NOT NULL,
    name_latin  TEXT NOT NULL DEFAULT '',
    name_kana   TEXT NOT NULL DEFAULT '',
    email       TEXT NOT NULL DEFAULT '',
    phone       TEXT NOT NULL DEFAULT '',
    national_id TEXT NOT NULL DEFAULT '',
    address     TEXT NOT NULL DEFAULT '',
    city        TEXT NOT NULL DEFAULT '',
    segment     TEXT NOT NULL DEFAULT ''
);

CREATE TABLE IF NOT EXISTS company.contracts (
    contract_id  TEXT PRIMARY KEY,
    customer_id  TEXT NOT NULL REFERENCES company.customers (customer_id) ON UPDATE CASCADE ON DELETE CASCADE,
    product      TEXT NOT NULL,
    value_vnd    BIGINT NOT NULL,
    bank_account TEXT NOT NULL DEFAULT '',
    tax_code     TEXT NOT NULL DEFAULT '',
    signed_date  DATE,
    status       TEXT NOT NULL DEFAULT '',
    sales_owner  TEXT NOT NULL DEFAULT ''
);
CREATE INDEX IF NOT EXISTS contracts_by_customer ON company.contracts (customer_id);

CREATE TABLE IF NOT EXISTS company.revision (
    id    BOOLEAN PRIMARY KEY DEFAULT TRUE CHECK (id),  -- đúng một dòng
    value BIGINT NOT NULL DEFAULT 0
);
INSERT INTO company.revision (id) VALUES (TRUE) ON CONFLICT DO NOTHING;

CREATE OR REPLACE FUNCTION company.bump_revision() RETURNS trigger LANGUAGE plpgsql AS $$
BEGIN
    UPDATE company.revision SET value = value + 1;
    RETURN NULL;
END $$;
CREATE OR REPLACE TRIGGER customers_changed AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON company.customers
    FOR EACH STATEMENT EXECUTE FUNCTION company.bump_revision();
CREATE OR REPLACE TRIGGER contracts_changed AFTER INSERT OR UPDATE OR DELETE OR TRUNCATE ON company.contracts
    FOR EACH STATEMENT EXECUTE FUNCTION company.bump_revision();
"""

CUSTOMER_COLS = ["customer_id", "nationality", "full_name", "name_latin", "name_kana", "email",
                 "phone", "national_id", "address", "city", "segment"]
CONTRACT_COLS = ["contract_id", "customer_id", "product", "value_vnd", "bank_account",
                 "tax_code", "signed_date", "status", "sales_owner"]
TABLES = {"customers": CUSTOMER_COLS, "contracts": CONTRACT_COLS}  # thứ tự ghi: khách hàng trước (khoá ngoại)


def is_empty(con) -> bool:
    return con.execute("SELECT 1 FROM company.customers LIMIT 1").fetchone() is None


def replace_all(con, customers: list[tuple], contracts: list[tuple]) -> None:
    """Thay toàn bộ dữ liệu bằng các bản ghi cho sẵn (cùng thứ tự cột với CUSTOMER_COLS / CONTRACT_COLS)."""
    con.execute("TRUNCATE company.customers, company.contracts")
    with con.cursor() as cur:
        for table, rows in (("customers", customers), ("contracts", contracts)):
            cols = TABLES[table]
            cur.executemany(f"INSERT INTO company.{table} ({', '.join(cols)}) "
                            f"VALUES ({', '.join(['%s'] * len(cols))})", rows)


def export_csv(con, directory: Path) -> dict:
    """Ghi <bảng>.csv cho laptop (UTF-8, có dòng tiêu đề). Trả {tên file: số dòng}."""
    written = {}
    for table, cols in TABLES.items():
        rows = con.execute(f"SELECT {', '.join(cols)} FROM company.{table} ORDER BY 1").fetchall()
        path = directory / f"{table}.csv"
        with path.open("w", encoding="utf-8", newline="") as f:
            w = csv.writer(f)
            w.writerow(cols)
            w.writerows([["" if row[c] is None else row[c] for c in cols] for row in rows])
        written[path.name] = len(rows)
    return written
