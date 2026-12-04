# Một image dùng chung cho init (seed + enroll), web backend và các laptop giả lập. Proxy có image riêng (network/).
# Dữ liệu, token và policy được mount từ host (xem docker-compose.yml ở gốc repo),
# token và .env không bao giờ nằm trong image (.dockerignore).
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.2 /uv /bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project
COPY . .

CMD ["python", "-m", "web.app"]
