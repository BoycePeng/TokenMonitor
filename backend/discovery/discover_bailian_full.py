"""百炼全量接口抓取脚本 - 不做URL过滤，捕获所有JSON响应。
用于查找被常规过滤规则遗漏的接口（如用量消耗百分比等）。

使用方式:
  1. 确保系统浏览器已打开并登录了百炼
  2. 运行: python -m backend.discovery.discover_bailian_full
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from playwright.async_api import Response

from backend.config import RAW_DIR, ensure_directories
from backend.utils.browser import connect_to_system_browser, BrowserNotReadyError
from backend.utils.logger import get_logger
from backend.utils.time_utils import bj_now_iso

logger = get_logger(__name__)

# 要访问的页面
PAGES = [
    {
        "name": "Coding Plan",
        "url": "https://bailian.console.aliyun.com/cn-beijing?tab=plan#/efm/subscription/coding-plan",
    },
]

# 静态资源扩展名（仍然跳过）
SKIP_EXTENSIONS = (
    ".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico",
    ".woff", ".woff2", ".ttf", ".eot", ".map", ".html",
)


def _is_static(url: str) -> bool:
    lower = url.lower()
    return any(lower.endswith(ext) for ext in SKIP_EXTENSIONS)


async def discover_bailian_full(duration: int = 30) -> Path:
    ensure_directories()
    timestamp = bj_now_iso().replace(":", "-")
    output_path = RAW_DIR / f"bailian_raw_full_{timestamp}.json"
    records: list[dict[str, Any]] = []
    seen: set[str] = set()

    # 连接系统浏览器
    try:
        context, _browser, pw = await connect_to_system_browser(
            user_data_dir=Path("storage/profiles/aliyun_bailian"),
            target_url=PAGES[0]["url"],
            launch_if_needed=True,
        )
    except BrowserNotReadyError as exc:
        raise SystemExit(str(exc)) from exc

    page = context.pages[0] if context.pages else await context.new_page()

    async def on_response(response: Response) -> None:
        try:
            url = response.url
            if _is_static(url):
                return

            ct = response.headers.get("content-type", "").lower()
            is_json = "application/json" in ct or "+json" in ct or ".json" in url

            data = None
            if is_json:
                try:
                    data = await response.json()
                except Exception:
                    pass

            # 去重
            data_key = json.dumps(data, ensure_ascii=False, sort_keys=True)[:300] if data else ""
            key = f"{response.request.method}:{url}:{response.status}:{data_key}"
            if key in seen:
                return
            seen.add(key)

            record = {
                "url": url,
                "method": response.request.method,
                "status": response.status,
                "content_type": response.headers.get("content-type", ""),
                "data": data,
                "captured_at": bj_now_iso(),
            }
            records.append(record)

            tag = "[JSON]" if is_json else "[OTHER]"
            short_url = url.split("?")[0][:100]
            logger.info("%s [%s] %s %s (size=%d)", tag, response.request.method, short_url,
                        "" if len(short_url) <= 100 else "...", len(str(data)) if data else 0)

        except Exception as exc:
            pass

    page.on("response", on_response)

    try:
        for pinfo in PAGES:
            logger.info("=" * 60)
            logger.info("访问: %s -> %s (等待%ds)", pinfo["name"], pinfo["url"], duration)
            logger.info("=" * 60)

            try:
                # 先去空白页，再导航到目标页，确保触发完整的页面加载和API调用
                await page.goto("about:blank", wait_until="domcontentloaded", timeout=10000)
                await asyncio.sleep(0.5)
                await page.goto(pinfo["url"], wait_until="domcontentloaded", timeout=30000)
            except Exception as exc:
                logger.warning("导航失败: %s", exc)

            elapsed = 0
            while elapsed < duration:
                await asyncio.sleep(3)
                elapsed += 3
                output_path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
                logger.info("[%ds/%ds] 已捕获 %d 条记录", elapsed, duration, len(records))
    finally:
        page.remove_listener("response", on_response)
        await pw.stop()

    output_path.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("完成! 共 %d 条记录 -> %s", len(records), output_path)

    # 打印摘要
    print("\n" + "=" * 70)
    print(f"共捕获 {len(records)} 条响应")
    print("=" * 70)
    for i, r in enumerate(records):
        d = r.get("data")
        has_data = "有数据" if d else "无数据"
        print(f"\n#{i} [{r['method']}] {r['status']} ({has_data})")
        print(f"   {r['url'][:150]}")
        if isinstance(d, dict):
            keys = list(d.keys())[:8]
            print(f"   顶层keys: {keys}")
        elif isinstance(d, str):
            print(f"   内容: {d[:100]}")

    return output_path


if __name__ == "__main__":
    secs = int(sys.argv[1]) if len(sys.argv) > 1 else 45
    asyncio.run(discover_bailian_full(duration=secs))
