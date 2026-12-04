# Image dùng chung cho reverse proxy (mặc định) và firewall (docker-compose.yml đổi command), chỉ dùng
# thư viện chuẩn. Key tổ chức (network/.env), dữ liệu của backend (data/, mdm/devices.json), luật firewall
# và log được mount lúc chạy (docker-compose.yml), không nằm trong image.
FROM python:3.12-slim
ENV PYTHONUNBUFFERED=1
WORKDIR /app
COPY proxy/ proxy/
COPY firewall/ firewall/
CMD ["python", "proxy/reverse_proxy.py"]
