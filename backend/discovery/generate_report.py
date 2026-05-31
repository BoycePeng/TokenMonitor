from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from backend.config import CODEBUDDY_CANDIDATES_REPORT, ensure_directories
from backend.discovery.endpoint_ranker import score_endpoint
from backend.utils.logger import get_logger

logger = get_logger(__name__)


def load_raw_records(raw_file: str | Path) -> list[dict[str, Any]]:
    path = Path(raw_file)
    if not path.exists():
        return []
    return json.loads(path.read_text(encoding="utf-8"))


def generate_candidates_report(raw_file: str | Path, output_file: str | Path | None = None) -> Path:
    ensure_directories()
    records = load_raw_records(raw_file)
    candidates: list[dict[str, Any]] = []

    for record in records:
        url = str(record.get("url", ""))
        data = record.get("data", {})
        status_code = record.get("status")
        scored = score_endpoint(url, data, status_code=status_code)
        candidates.append(
            {
                "score": scored["score"],
                "url": url,
                "status": status_code,
                "hits": scored["hits"],
                "sample": data,
                "captured_at": record.get("captured_at"),
                "method": record.get("method"),
            }
        )

    candidates.sort(key=lambda item: item["score"], reverse=True)
    target = Path(output_file or CODEBUDDY_CANDIDATES_REPORT)
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("候选接口报告已生成: %s", target)
    return target


if __name__ == "__main__":
    import sys

    if len(sys.argv) < 2:
        raise SystemExit("用法: python -m backend.discovery.generate_report <raw_json_file>")
    generate_candidates_report(sys.argv[1])
