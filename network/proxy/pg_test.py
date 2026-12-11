"""Postgres tạm cho test của proxy: database + role tên ngẫu nhiên do network/db/setup.py dựng, xoá khi xong.

Cần Postgres local (mặc định postgresql://localhost/postgres với quyền tạo database / role; đổi bằng
DEPT_TEST_ADMIN_URL). Không có thì test báo lỗi rõ ràng, không bỏ qua.
"""
import importlib.util
from pathlib import Path

SETUP = Path(__file__).resolve().parents[1] / "db" / "setup.py"


def _setup_module():
    spec = importlib.util.spec_from_file_location("dept_db_setup", SETUP)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def temporary_database():
    """Context manager: {'proxy', 'admin', 'superuser'} (chuỗi kết nối)."""
    return _setup_module().temporary_database()
