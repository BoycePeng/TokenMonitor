"""基于 Cookie 的 HTTP 直接采集 — 无需浏览器保持打开。

登录成功后，Cookie 已持久化到本地 JSON 文件。
本模块用 httpx 携带这些 Cookie 直接请求 CodeBuddy API，
速度快、资源占用低，且不依赖浏览器进程。
"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx

from backend.config import CODEBUDDY_CONFIG, ensure_directories
from backend.parsers.codebuddy_parser import parse_codebuddy_raw
from backend.status import CaptureStatus
from backend.utils.cookie_manager import load_cookies
from backend.utils.logger import get_logger

logger = get_logger(__name__)

# CodeBuddy API 基础 URL
BASE_URL = "https://www.codebuddy.cn"

# 请求头模拟浏览器
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36",
    "Accept": "application/json, text/plain, */*",
    "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
    "Referer": "https://www.codebuddy.cn/admin/usage/subscription",
    "Origin": "https://www.codebuddy.cn",
}


async def http_capture(provider: str = "codebuddy") -> dict[str, Any]:
    """使用持久化 Cookie 直接 HTTP 请求 CodeBuddy API。

    返回格式与 connector.capture() 一致:
    {"status": CaptureStatus, "message": str, "data": dict | None}
    """
    ensure_directories()

    # 加载配置
    config_path = Path(CODEBUDDY_CONFIG)
    if not config_path.exists():
        return {
            "status": CaptureStatus.CONFIG_MISSING,
            "message": f"配置文件不存在: {config_path}",
            "data": None,
        }
    config = json.loads(config_path.read_text(encoding="utf-8"))

    # 加载 Cookie
    cookies = load_cookies(provider)
    if not cookies:
        return {
            "status": CaptureStatus.LOGIN_REQUIRED,
            "message": "无可用 Cookie，请先通过浏览器登录",
            "data": None,
        }

    # 构建 API URL 列表
    endpoints = config.get("endpoints", {})
    enterprise_id = config.get("enterprise_id", "")

    api_urls: dict[str, str] = {}
    for endpoint_type, endpoint_config in endpoints.items():
        pattern = endpoint_config.get("pattern", "")
        if pattern:
            # pattern 形如 /console/enterprises/xxx/info
            api_urls[endpoint_type] = f"{BASE_URL}{pattern}"

    if not api_urls:
        return {
            "status": CaptureStatus.CONFIG_MISSING,
            "message": "配置中未找到任何 API endpoint",
            "data": None,
        }

    # 发起 HTTP 请求
    raw_data: dict[str, Any] = {}
    login_required = False

    async with httpx.AsyncClient(
        cookies=cookies,
        headers=_HEADERS,
        timeout=30.0,
        follow_redirects=True,
    ) as client:
        for endpoint_type, url in api_urls.items():
            try:
                resp = await client.get(url)
                logger.info("HTTP 采集 %s: status=%d, url=%s", endpoint_type, resp.status_code, url)

                if resp.status_code in (401, 403):
                    login_required = True
                    logger.warning("Cookie 已过期: %s 返回 %d", endpoint_type, resp.status_code)
                    continue

                if resp.status_code == 200:
                    content_type = resp.headers.get("content-type", "")
                    if "json" in content_type:
                        raw_data[endpoint_type] = resp.json()
                        logger.info("HTTP 采集成功: %s", endpoint_type)
                    else:
                        logger.warning("非 JSON 响应: %s, content-type=%s", endpoint_type, content_type)
                else:
                    logger.warning("HTTP 采集异常: %s, status=%d", endpoint_type, resp.status_code)

            except httpx.TimeoutException:
                logger.warning("HTTP 请求超时: %s", endpoint_type)
            except Exception as exc:
                logger.warning("HTTP 请求失败: %s, error=%s", endpoint_type, exc)

    # 判断结果
    if login_required and not raw_data:
        return {
            "status": CaptureStatus.LOGIN_REQUIRED,
            "message": "Cookie 已过期，请重新通过浏览器登录",
            "data": None,
        }

    if not raw_data:
        return {
            "status": CaptureStatus.CAPTURE_FAILED,
            "message": "HTTP 采集未获取到任何数据",
            "data": None,
        }

    # 解析
    parsed = parse_codebuddy_raw(raw_data, config)
    core_values = (parsed.get("total_quota"), parsed.get("used_quota"), parsed.get("remaining_quota"))
    if all(v is None for v in core_values):
        return {
            "status": CaptureStatus.PARSER_FAILED,
            "message": "配额关键字段全部为空，请检查字段映射",
            "data": parsed,
        }

    return {
        "status": CaptureStatus.SUCCESS,
        "message": f"HTTP 采集成功 ({len(raw_data)} 个接口)",
        "data": parsed,
    }
