"""Params của version policy cho trang Monitoring (kiểu "params" của run trong MLflow): tóm tắt từng version và diff
giữa các version. Số liệu (metrics) nằm ở proxy/traces.py (bảng metrics); module này chỉ đọc nội dung version từ kho
policy (Postgres) mà Admin UI đã có quyền đọc.

Giá trị từ điển (dictionary.json "values") là từ khoá admin tự thêm, có thể nhạy cảm, mà viewer cũng xem Monitoring:
chỉ hiện số lượng, không hiện giá trị; tên khoá của rule theo khoá (keys.json "keys") cũng chỉ hiện số lượng. Bỏ qua mọi
khoá "_comment".
"""
import json

MAX_DIFF = 300
LIST_KEYS = ("id", "rule", "host", "label")  # phần tử của danh sách object được gọi theo khoá này (không theo vị trí)


def flatten(value, path: str = "", out: dict | None = None) -> dict:
    """Nội dung version -> {đường dẫn: giá trị} (giá trị là số / chuỗi / bool / null hoặc danh sách chuỗi đã sắp xếp)."""
    out = {} if out is None else out
    if isinstance(value, dict):
        for key, item in value.items():
            if key == "_comment":
                continue
            child = f"{path}.{key}" if path else key
            if key == "values" and path.startswith("dictionary."):
                out[child] = f"{len(item) if isinstance(item, list) else 0} giá trị"
                continue
            if key == "keys" and path.startswith("keys."):
                out[child] = f"{len(item) if isinstance(item, list) else 0} khoá"
                continue
            flatten(item, child, out)
    elif isinstance(value, list):
        if all(isinstance(item, (str, int, float)) for item in value):
            out[path] = sorted(str(item) for item in value)
        else:
            for index, item in enumerate(value):
                name = next((str(item[k]) for k in LIST_KEYS if isinstance(item, dict) and item.get(k) is not None),
                            str(index))
                flatten(item, f"{path}[{name}]", out)
    else:
        out[path] = value
    return out


def diff(contents: dict[int, dict]) -> dict:
    """[{path, values: {version: giá trị | None (không có)}}] các đường dẫn có giá trị khác nhau giữa các version."""
    flat = {version: flatten(content) for version, content in contents.items()}
    paths = sorted(set().union(*(f.keys() for f in flat.values()))) if flat else []
    rows = []
    for path in paths:
        values = {version: f.get(path) for version, f in flat.items()}
        if len({json.dumps(v, sort_keys=True) for v in values.values()}) > 1:
            rows.append({"path": path, "values": values})
    return {"rows": rows[:MAX_DIFF], "truncated": len(rows) > MAX_DIFF, "total": len(rows)}


def params(content: dict) -> dict:
    """Tóm tắt một bản sửa rule: ngưỡng detection, policy mặc định, số rule (bảng endpoint không thuộc bản sửa)."""
    policy = content.get("policy") or {}
    detection = policy.get("detection") or {}
    default = policy.get("default") or {}
    dictionary = content.get("dictionary") or {}
    names = content.get("names") or {}
    return {
        "ner_min_score": detection.get("ner_min_score"), "ocr_min_score": detection.get("ocr_min_score"),
        "allow_labels": default.get("allow_labels") or [], "block_labels": default.get("block_labels") or [],
        "allow_unscanned_files": default.get("allow_unscanned_files"),
        "departments": sorted((policy.get("departments") or {}).keys()),
        "regex_rules": len((content.get("regex") or {}).get("patterns") or []),
        "dictionary_terms": sum(len(t.get("values") or []) for t in dictionary.get("terms") or []
                                if isinstance(t, dict)),
        "key_rules": len([r for r in (content.get("keys") or {}).get("rules") or []
                          if isinstance(r, dict) and r.get("enabled", True)]),
        "key_names": sum(len(r.get("keys") or []) for r in (content.get("keys") or {}).get("rules") or []
                         if isinstance(r, dict) and r.get("enabled", True)),
        "name_words": sum(len(v.get("words") or []) for v in names.values() if isinstance(v, dict)),
    }
