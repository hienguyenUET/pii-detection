"""request_id của request inspector đang xử lý, để client NER / vision gửi kèm header X-Request-Id: log của service
(logs/ner/, logs/vision/) nối được với audit / trace của cùng request. Inspector đặt giá trị cho mỗi request; ngoài
inspector (test gọi thẳng pipeline) không có giá trị thì không gửi header."""
from contextvars import ContextVar

CURRENT: ContextVar[str | None] = ContextVar("request_id", default=None)


def headers() -> dict:
    value = CURRENT.get()
    return {"x-request-id": value} if value else {}
