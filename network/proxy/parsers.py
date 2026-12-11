"""Parser theo định dạng body của từng loại client: chọn các trường chữ cần che và kiểu thông báo lỗi.

Thuần, không phụ thuộc mitmproxy. Tên parser được chọn trong bảng endpoint (rules/endpoints.json, sửa qua Admin UI);
tên lạ bị từ chối lúc import / lưu. Parser không nhận ra request (path / cấu trúc lạ) -> ValueError -> chặn.
"""
import re

# Định dạng lỗi trả về client khi chặn: đúng kiểu API để SDK / CLI hiện được thông báo.
ERROR_STYLES = ("anthropic", "openai", "plain")


def _anthropic_messages(path: str, body: dict) -> tuple[str, ...]:
    return ("system", "messages")


OPENAI_CHAT = re.compile(r".*/chat/completions")
OPENAI_RESPONSES = re.compile(r".*/responses(/input_tokens)?")


def _openai_api(path: str, body: dict) -> tuple[str, ...]:
    """Chat Completions (messages) hoặc Responses (instructions / input / prompt), kể cả Codex đăng nhập ChatGPT."""
    if OPENAI_CHAT.fullmatch(path):
        return ("messages",)
    if OPENAI_RESPONSES.fullmatch(path):
        return ("instructions", "input", "prompt")
    raise ValueError(f"parser openai_api không biết path {path}")


# tên: (hàm chọn trường, kiểu lỗi, mô tả cho Admin UI)
PARSERS = {
    "anthropic_messages": (_anthropic_messages, "anthropic",
                           "Anthropic Messages API (/v1/messages): Claude Code, SDK. Che system + messages."),
    "openai_api": (_openai_api, "openai",
                   "OpenAI Chat Completions / Responses: SDK, Codex CLI. Che messages hoặc instructions + input + prompt."),
}


def fields_for(parser: str, path: str, body: dict) -> tuple[str, ...]:
    if parser not in PARSERS:
        raise ValueError(f"không có parser {parser}")
    return PARSERS[parser][0](path, body)


def error_style(parser: str | None) -> str:
    return PARSERS[parser][1] if parser in PARSERS else "plain"


def describe() -> list[dict]:
    return [{"name": name, "description": text} for name, (_, _, text) in PARSERS.items()]


def error_body(style: str, kind: str, message: str) -> dict:
    """Body JSON của lỗi chặn theo kiểu API."""
    if style == "openai":
        return {"error": {"message": message, "type": kind, "param": None, "code": None}}
    if style == "anthropic":
        return {"type": "error", "error": {"type": kind, "message": message}}
    return {"error": {"type": kind, "message": message}}
