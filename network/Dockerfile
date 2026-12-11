# Image dùng chung cho proxy (mitmproxy), inspector, Admin UI, control (giám sát / restart) và công cụ khởi tạo Postgres.
# CA của mitmproxy, credential DB, CSV/catalog và log chỉ mount lúc chạy, không nhúng vào image.
FROM node:24-alpine AS admin-ui
WORKDIR /ui
COPY admin/ui/package.json admin/ui/package-lock.json ./
RUN npm ci --no-audit --no-fund
COPY admin/ui/ ./
RUN npm run build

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
COPY db/ db/
COPY admin/ admin/
COPY control/ control/
COPY --from=admin-ui /static/ admin/static/
CMD ["python", "proxy/interceptor.py"]
