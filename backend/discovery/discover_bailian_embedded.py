"""阿里云百炼控制台接口发现脚本（内嵌浏览器版）。

使用已启动的内嵌浏览器（前端页面中启动的），导航到百炼控制台页面，
监听所有网络请求，抓取包含配额/用量相关关键词的 API 响应。

使用方式：
  1. 在前端页面启动百炼内嵌浏览器并完成登录
  2. 运行: python -m backend.discovery.discover_bailian_embedded
"""
from __future__ import annotations

import asyncio
import json
import sys
from pathlib import Path
from typing import Any

from playwright.async_api import Response

from backend.config import (
    BAILIAN_CANDIDATES_REPORT,
    CAPTURE_REFRESH_SECONDS,
    RAW_DIR,
    ensure_directories,
)
from backend.discovery.endpoint_ranker import score_endpoint
from backend.services.browser_service import BrowserService, BrowserState, _pw_loop
from backend.utils.logger import get_logger
from backend.utils.time_utils import bj_now_iso

logger = get_logger(__name__)

# 百炼控制台要访问的页面列表
BAILIAN_PAGES = [
    {
        "name": "Coding Plan",
        "url": "https://bailian.console.aliyun.com/cn-beijing?tab=plan#/efm/subscription/coding-plan",
    },
    {
        "name": "Token Plan",
        "url": "https://bailian.console.aliyun.com/cn-beijing?tab=plan#/efm/subscription/token-plan",
    },
]

# 百炼相关 URL 关键词
BAILIAN_URL_KEYWORDS = (
    "subscription", "usage", "credit", "credits", "quota", "balance",
    "plan", "efm", "coding", "token", "seat", "remain", "consume",
    "billing", "order", "package", "member", "account", "dashscope",
    "bailian", "maas",
)


def _is_interesting_url(url: str) -> bool:
    """判断 URL 是否值得关注。"""
    lower_url = url.lower()
    skip_extensions = (
        ".js", ".css", ".png", ".jpg", ".jpeg", ".gif", ".svg", ".ico",
        ".woff", ".woff2", ".ttf", ".eot", ".map", ".html",
    )
    if any(lower_url.endswith(ext) for ext in skip_extensions):
        return False

    api_indicators = (
        "/api/", "/v1/", "/v2/", "/graphql",
        ".json", "action=", "method=",
        "aliyuncs.com", "dashscope", "bailian",
    )
    has_api = any(indicator in lower_url for indicator in api_indicators)
    has_keyword = any(keyword in lower_url for keyword in BAILIAN_URL_KEYWORDS)

    return has_api or has_keyword


def _looks_like_json(headers: dict[str, str]) -> bool:
    content_type = headers.get("content-type", "").lower()
    return "application/json" in content_type or "+json" in content_type


def _write_records(records: list[dict[str, Any]], output_file: Path) -> None:
    output_file.parent.mkdir(parents=True, exist_ok=True)
    output_file.write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")


async def discover_bailian_embedded(
    duration_per_page: int = 30,
    output_file: str | Path | None = None,
) -> Path:
    """使用内嵌浏览器发现百炼接口。

    Args:
        duration_per_page: 每个页面停留等待的秒数
        output_file: 原始数据输出路径
    """
    ensure_directories()

    # 检查内嵌浏览器是否可用
    inst = BrowserService.get_instance("bailian")
    if inst is None or inst.state != BrowserState.RUNNING or inst.page is None:
        logger.error("百炼内嵌浏览器未运行。请先在前端页面启动百炼浏览器并完成登录。")
        raise SystemExit("百炼内嵌浏览器未运行")

    timestamp = bj_now_iso().replace(":", "-")
    output_path = Path(output_file) if output_file else RAW_DIR / f"bailian_raw_{timestamp}.json"
    records: list[dict[str, Any]] = []
    seen_keys: set[str] = set()

    async def _do_discover() -> Path:
        page = inst.page

        async def on_response(response: Response) -> None:
            try:
                url = response.url

                if not _is_interesting_url(url):
                    return

                status = response.status
                request = response.request

                # 尝试解析 JSON
                data = None
                try:
                    data = await response.json()
                except Exception:
                    pass

                # 去重
                data_str = json.dumps(data, ensure_ascii=False, sort_keys=True)[:500] if data else ""
                key = f"{request.method}:{url}:{status}:{data_str}"
                if key in seen_keys:
                    return
                seen_keys.add(key)

                record = {
                    "url": url,
                    "method": request.method,
                    "status": status,
                    "request_headers": dict(request.headers),
                    "response_headers": dict(response.headers),
                    "data": data,
                    "captured_at": bj_now_iso(),
                }
                records.append(record)

                url_path = url.split("?")[0]
                logger.info(
                    "发现接口: [%s] %s %s (status=%d)",
                    request.method, url_path[:80],
                    "..." if len(url_path) > 80 else "",
                    status,
                )

            except Exception as exc:
                logger.debug("跳过无法解析的 response: %s", exc)

        page.on("response", on_response)

        try:
            # 依次访问每个页面
            for page_info in BAILIAN_PAGES:
                logger.info("=" * 60)
                logger.info("正在访问: %s -> %s", page_info["name"], page_info["url"])
                logger.info("=" * 60)

                await asyncio.sleep(1)
                try:
                    await page.goto(page_info["url"], wait_until="domcontentloaded", timeout=30000)
                except Exception as exc:
                    logger.warning("导航失败: %s - %s", page_info["url"], exc)

                # 等待页面加载和数据请求
                elapsed = 0
                while elapsed < duration_per_page:
                    await asyncio.sleep(CAPTURE_REFRESH_SECONDS)
                    elapsed += CAPTURE_REFRESH_SECONDS
                    _write_records(records, output_path)
                    logger.info(
                        "  [%s] 等待进度: %ds/%ds, 已捕获 %d 条",
                        page_info["name"], elapsed, duration_per_page, len(records),
                    )
        finally:
            page.remove_listener("response", on_response)

        # 最终保存
        _write_records(records, output_path)
        logger.info("原始数据已保存: %s (%d 条记录)", output_path, len(records))
        return output_path

    # 在 Playwright 线程中执行
    result_path = await asyncio.get_event_loop().run_in_executor(
        None, lambda: _pw_loop.submit(_do_discover())
    )

    # 生成候选接口报告
    report_path = _generate_report(records, result_path)
    return report_path


def _generate_report(records: list[dict[str, Any]], raw_file: Path) -> Path:
    """对抓取到的接口进行评分和排序，生成候选报告。"""
    candidates: list[dict[str, Any]] = []

    for record in records:
        url = str(record.get("url", ""))
        data = record.get("data")
        status_code = record.get("status")

        scored = score_endpoint(url, data, status_code=status_code)
        candidates.append({
            "score": scored["score"],
            "url": url,
            "method": record.get("method"),
            "status": status_code,
            "hits": scored["hits"],
            "response_headers": record.get("response_headers", {}),
            "sample": data,
            "captured_at": record.get("captured_at"),
        })

    candidates.sort(key=lambda item: item["score"], reverse=True)

    BAILIAN_CANDIDATES_REPORT.parent.mkdir(parents=True, exist_ok=True)
    BAILIAN_CANDIDATES_REPORT.write_text(
        json.dumps(candidates, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    logger.info("候选接口报告已生成: %s", BAILIAN_CANDIDATES_REPORT)

    # 打印 Top 10
    print("\n" + "=" * 60)
    print("百炼接口发现结果 Top 10")
    print("=" * 60)
    for i, c in enumerate(candidates[:10], 1):
        print(f"\n#{i} [score={c['score']}] {c['method']} {c['url'][:100]}")
        print(f"   status={c['status']}")
        if c.get("hits"):
            for hit in c["hits"][:5]:
                print(f"   字段: {hit.get('type')} -> {hit.get('path')} = {str(hit.get('value'))[:60]}")
    print("\n" + "=" * 60)
    print(f"完整报告: {BAILIAN_CANDIDATES_REPORT}")
    print(f"原始数据: {raw_file}")
    print("=" * 60)

    return BAILIAN_CANDIDATES_REPORT


if __name__ == "__main__":
    seconds = int(sys.argv[1]) if len(sys.argv) > 1 else 30
    asyncio.run(discover_bailian_embedded(duration_per_page=seconds))
