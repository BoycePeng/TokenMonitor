from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from playwright.async_api import Response

from backend.config import (
    CAPTURE_REFRESH_SECONDS,
    DEFAULT_DISCOVERY_SECONDS,
    KEYWORDS,
    PROFILE_DIR,
    RAW_DIR,
    TARGET_URL,
    ensure_directories,
)
from backend.utils.browser import BrowserNotReadyError, connect_to_system_browser, random_delay
from backend.utils.logger import get_logger
from backend.utils.time_utils import bj_now_iso

logger = get_logger(__name__)


def _is_interesting_url(url: str) -> bool:
    lower_url = url.lower()
    return any(keyword in lower_url for keyword in KEYWORDS)


def _looks_like_json(headers: dict[str, str]) -> bool:
    content_type = headers.get("content-type", "").lower()
    return "application/json" in content_type or "+json" in content_type


def _write_records(records: list[dict[str, Any]], output_file: Path) -> None:
    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


async def record_codebuddy_network(
    duration_seconds: int = DEFAULT_DISCOVERY_SECONDS,
    output_file: str | Path | None = None,
) -> Path:
    ensure_directories()
    output_path = Path(output_file) if output_file else RAW_DIR / f"codebuddy_raw_{bj_now_iso().replace(':', '-')}.json"
    records: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    try:
        context, _browser, pw = await connect_to_system_browser(

            user_data_dir=PROFILE_DIR,
            target_url=TARGET_URL,
            launch_if_needed=False,
        )
    except BrowserNotReadyError as exc:
        logger.error(str(exc))
        raise SystemExit(str(exc)) from exc

    try:
        page = context.pages[0] if context.pages else await context.new_page()

        async def on_response(response: Response) -> None:
            try:
                if not _looks_like_json(response.headers):
                    return
                url = response.url
                if not _is_interesting_url(url):
                    return
                data = await response.json()
                request = response.request
                key = f"{request.method}:{url}:{response.status}:{json.dumps(data, ensure_ascii=False, sort_keys=True)[:500]}"
                if key in seen_keys:
                    return
                seen_keys.add(key)
                records.append(
                    {
                        "url": url,
                        "method": request.method,
                        "status": response.status,
                        "headers": dict(response.headers),
                        "data": data,
                        "captured_at": bj_now_iso(),
                    }
                )
            except Exception as exc:
                logger.debug("跳过无法解析的 response: %s", exc)

        page.on("response", on_response)
        logger.info("正在连接已登录浏览器页面: %s", TARGET_URL)
        await random_delay(0.5, 1.5)
        await page.goto(TARGET_URL, wait_until="domcontentloaded")

        elapsed = 0
        while elapsed < duration_seconds:
            await asyncio.sleep(CAPTURE_REFRESH_SECONDS)
            elapsed += CAPTURE_REFRESH_SECONDS
            _write_records(records, output_path)
            logger.info(
                "接口发现进度: %ss/%ss, 已捕获 %s 条候选 JSON，已更新 %s",
                min(elapsed, duration_seconds),
                duration_seconds,
                len(records),
                output_path,
            )

        _write_records(records, output_path)
        logger.info("接口发现完成: %s 条记录，文件: %s", len(records), output_path)
        return output_path
    finally:
        # 只断开 Playwright 控制连接，不关闭已人工认证的系统浏览器窗口。
        await pw.stop()



if __name__ == "__main__":
    import sys

    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else DEFAULT_DISCOVERY_SECONDS
    asyncio.run(record_codebuddy_network(duration_seconds=seconds))
