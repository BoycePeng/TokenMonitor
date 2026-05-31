from __future__ import annotations

from typing import Any
from urllib.parse import urlparse

from backend.discovery.field_finder import find_field_hits

URL_WEIGHTS = {
    "usage": 15,
    "subscription": 15,
    "credit": 15,
    "member": 10,
}

FIELD_WEIGHTS = {
    "credit": 30,
    "remain": 25,
    "used": 20,
    "total": 20,
    "subscription": 20,
    "member": 15,
    "expire": 10,
    "reset": 10,
}


def score_endpoint(url: str, data: Any, status_code: int | None = None) -> dict[str, Any]:
    parsed_url = urlparse(url)
    lower_text = f"{parsed_url.path} {parsed_url.query} {url}".lower()
    score = 0

    for keyword, weight in URL_WEIGHTS.items():
        if keyword in lower_text:
            score += weight

    hits = find_field_hits(data)
    for hit in hits:
        hit_type = str(hit.get("type", "")).lower()
        for keyword, weight in FIELD_WEIGHTS.items():
            if keyword in hit_type or keyword in str(hit.get("path", "")).lower():
                score += weight
                break

    if status_code == 200:
        score += 5
    elif status_code in (401, 403):
        score -= 20

    return {
        "score": score,
        "url": url,
        "status_code": status_code,
        "hits": hits,
    }
