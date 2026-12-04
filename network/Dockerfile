# Proxy: service riêng, chỉ dùng thư viện chuẩn. Key tổ chức (network/.env), dữ liệu của backend
# (data/, mdm/devices.json) và audit log được mount lúc chạy (docker-compose.yml), không nằm trong image.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY proxy/ proxy/
CMD ["python", "proxy/reverse_proxy.py"]
