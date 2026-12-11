# Service NER (server.py) cho proxy. Model được tải lúc build và nằm sẵn trong image: lúc chạy container chỉ
# nằm trên mạng nội bộ "ner" (docker-compose.yml), không ra được internet, không tải gì thêm.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.2 /uv /bin/uv

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HF_HOME=/models \
    HF_HUB_DISABLE_TELEMETRY=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

ARG NER_MODEL=fastino/gliner2.5-multi-v1
ENV NER_MODEL=$NER_MODEL
RUN python -c "import os; from huggingface_hub import snapshot_download; snapshot_download(os.environ['NER_MODEL'])"
ENV HF_HUB_OFFLINE=1

COPY server.py servicelog.py ./
# Log chỉ có số liệu (servicelog.py); docker-compose mount thư mục log riêng của service vào đây.
ENV NER_LOG_DIR=/app/logs
CMD ["python", "server.py"]
