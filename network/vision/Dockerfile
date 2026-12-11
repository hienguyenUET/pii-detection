# Service quét ảnh (server.py) cho proxy. Model OCR và VLM được tải lúc build và nằm sẵn trong image: lúc chạy
# container chỉ nằm trên mạng nội bộ "vision" (docker-compose.yml), không ra được internet, không tải gì thêm.
FROM python:3.12-slim

COPY --from=ghcr.io/astral-sh/uv:0.11.2 /uv /bin/uv

# Paddle cần OpenMP; OpenCV (phụ thuộc của PaddleOCR) cần libGL / glib.
RUN apt-get update && apt-get install -y --no-install-recommends libgomp1 libgl1 libglib2.0-0 \
    && rm -rf /var/lib/apt/lists/*

ENV PYTHONUNBUFFERED=1 \
    UV_COMPILE_BYTECODE=1 \
    UV_LINK_MODE=copy \
    HF_HOME=/models/hf \
    PADDLE_PDX_CACHE_HOME=/models/paddlex \
    HF_HUB_DISABLE_TELEMETRY=1 \
    PATH="/app/.venv/bin:$PATH"

WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --frozen --no-install-project

COPY server.py servicelog.py ./
ARG VISION_VLM_MODEL=Qwen/Qwen3.5-2B
ENV VISION_VLM_MODEL=$VISION_VLM_MODEL
# OCR: khởi tạo PaddleOCR một lần để tải small_det + small_rec. VLM: chỉ tải file (không nạp vào RAM lúc build).
RUN VISION_VLM_MODEL= python -c "import server; server.load_models()" \
    && if [ -n "$VISION_VLM_MODEL" ]; then python -c "import os; from huggingface_hub import snapshot_download; snapshot_download(os.environ['VISION_VLM_MODEL'])"; fi
ENV HF_HUB_OFFLINE=1 \
    PADDLE_PDX_DISABLE_MODEL_SOURCE_CHECK=True

# Log chỉ có số liệu (servicelog.py); docker-compose mount thư mục log riêng của service vào đây.
ENV VISION_LOG_DIR=/app/logs
CMD ["python", "server.py"]
