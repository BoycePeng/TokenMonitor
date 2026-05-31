from __future__ import annotations

from typing import Any

from backend.config import KEYWORDS
from backend.parsers.json_path import get_json_path


FIELD_TYPES = (
    ("credit", ("credit", "credits")),
    ("usage", ("usage", "used")),
    ("remain", ("remain", "remaining", "available")),
    ("quota", ("quota", "limit", "total")),
    ("subscription", ("subscription", "package", "plan")),
    ("license", ("license",)),
    ("member", ("member", "user", "email", "name")),
    ("expire", ("expire", "expiration")),
    ("reset", ("reset", "cycle", "period")),
)


def _infer_field_type(path: str) -> str | None:
    lower_path = path.lower()
    for field_type, keywords in FIELD_TYPES:
        if any(keyword in lower_path for keyword in keywords):
            return field_type
    return None


def find_field_hits(data: Any) -> list[dict[str, Any]]:
    hits: list[dict[str, Any]] = []

    def walk(value: Any, path: str) -> None:
        field_type = _infer_field_type(path)
        if field_type is not None and not isinstance(value, (dict, list)):
            hits.append({"type": field_type, "path": path, "value": value})
            return

        if isinstance(value, dict):
            for key, item in value.items():
                next_path = f"{path}.{key}" if path else key
                walk(item, next_path)
            return

        if isinstance(value, list):
            for index, item in enumerate(value):
                next_path = f"{path}[{index}]" if path else f"[{index}]"
                walk(item, next_path)

    walk(data, "")
    return hits


def collect_keyword_hits(url: str, data: Any) -> list[dict[str, Any]]:
    hits = find_field_hits(data)
    lower_url = url.lower()
    matched_keywords = [keyword for keyword in KEYWORDS if keyword in lower_url]
    for keyword in matched_keywords:
        hits.append({"type": "url_keyword", "path": url, "value": keyword})
    return hits


def extract_sample_values(data: Any, paths: list[str]) -> dict[str, Any]:
    extracted: dict[str, Any] = {}
    for path in paths:
        extracted[path] = get_json_path(data, path)
    return extracted
