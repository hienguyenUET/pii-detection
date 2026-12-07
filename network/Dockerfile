# Image dùng chung cho reverse proxy (mặc định) và firewall (docker-compose.yml đổi command). Proxy dùng thêm psycopg
# (Postgres: kho policy, đọc accounts.users), cài bằng uv từ uv.lock; firewall chỉ dùng thư viện chuẩn.
# Key tổ chức (network/.env), chuỗi kết nối Postgres (secrets/database.url), dữ liệu của backend (data/,
# mdm/devices.json), luật firewall và log được mount lúc chạy (docker-compose.yml), không nằm trong image.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.2 /uv /bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project
COPY proxy/ proxy/
COPY firewall/ firewall/
CMD ["python", "proxy/reverse_proxy.py"]
