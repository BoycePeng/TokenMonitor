"""阿里云百炼 (Aliyun Bailian) CDP 连接器。

通过 CDP 连接到已登录的百炼控制台浏览器，捕获订阅/配额 API 响应。
"""
from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from playwright.async_api import Response

from backend.config import (
    BAILIAN_CONFIG,
    BAILIAN_PROFILE_DIR,
    BAILIAN_TARGET_URL,
    CAPTURE_REFRESH_SECONDS,
    DEFAULT_CAPTURE_SECONDS,
    ensure_directories,
)
from backend.connectors.base_connector import BaseConnector
from backend.parsers.bailian_parser import parse_bailian_raw
from backend.status import CaptureStatus
from backend.utils.browser import BrowserNotReadyError, connect_to_system_browser, random_delay
from backend.utils.logger import get_logger

logger = get_logger(__name__)


class BailianConnector(BaseConnector):
    def __init__(self, config_path: str | Path = BAILIAN_CONFIG) -> None:
        self.config_path = Path(config_path)
        self.raw_data: dict[str, Any] = {}
        self.error_status: CaptureStatus | None = None
        self.error_message = ""
        self.config = self._load_config()
        self.target_url = self.config.get("target_url", BAILIAN_TARGET_URL)

    def _load_config(self) -> dict[str, Any]:
        if not self.config_path.exists():
            self.error_status = CaptureStatus.CONFIG_MISSING
            self.error_message = f"配置文件不存在: {self.config_path}"
            return {}
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    async def login_check(self) -> bool:
        if not BAILIAN_PROFILE_DIR.exists() or not any(BAILIAN_PROFILE_DIR.iterdir()):
            self.error_status = CaptureStatus.LOGIN_REQUIRED
            self.error_message = "浏览器 Profile 不存在，请先运行登录脚本"
            return False
        return True

    async def discover(self) -> Any:
        from backend.discovery.discover_bailian import discover_bailian_endpoints
        return await discover_bailian_endpoints()

    def _match_endpoint_type(self, url: str) -> str | None:
        endpoints = self.config.get("endpoints", {})
        lower_url = url.lower()
        for endpoint_type, endpoint_config in endpoints.items():
            pattern = str(endpoint_config.get("pattern", "")).lower()
            if pattern and pattern in lower_url:
                return endpoint_type
        return None

    async def _handle_response(self, response: Response) -> None:
        try:
            endpoint_type = self._match_endpoint_type(response.url)
            if endpoint_type is None:
                return
            if response.status in (401, 403):
                self.error_status = CaptureStatus.LOGIN_REQUIRED
                self.error_message = f"接口返回 {response.status}: {response.url}"
                return
            content_type = response.headers.get("content-type", "").lower()
            if "json" not in content_type:
                return
            body = await response.json()

            # GetSubscriptionSummary 会被调用两次（主订阅 + 附加包），需要收集为列表
            if endpoint_type == "token_plan_summary":
                if "token_plan_summary" not in self.raw_data:
                    self.raw_data["token_plan_summary"] = []
                self.raw_data["token_plan_summary"].append(body)
                logger.info("已捕获 Token Plan 概要 [%d]: %s", len(self.raw_data["token_plan_summary"]), response.url)
            else:
                self.raw_data[endpoint_type] = body
                logger.info("已捕获接口: %s -> %s", endpoint_type, response.url)
        except Exception as exc:
            logger.debug("接口解析失败: %s", exc)

    async def capture(self, duration_seconds: int = DEFAULT_CAPTURE_SECONDS) -> dict[str, Any]:
        ensure_directories()
        if not self.config:
            return {"status": CaptureStatus.CONFIG_MISSING, "message": self.error_message, "data": None}
        if not await self.login_check():
            return {"status": CaptureStatus.LOGIN_REQUIRED, "message": self.error_message, "data": None}

        try:
            context, _browser, pw = await connect_to_system_browser(
                user_data_dir=BAILIAN_PROFILE_DIR,
                target_url=self.target_url,
                launch_if_needed=False,
            )
        except BrowserNotReadyError as exc:
            return {"status": CaptureStatus.LOGIN_REQUIRED, "message": str(exc), "data": None}

        try:
            page = context.pages[0] if context.pages else await context.new_page()
            page.on("response", self._handle_response)
            await random_delay(0.5, 1.5)

            # 依次导航到 Coding Plan 和 Token Plan 页面
            navigate_urls = self.config.get("navigate_urls", [self.target_url])
            for nav_url in navigate_urls:
                try:
                    await page.goto(nav_url, wait_until="domcontentloaded", timeout=30000)
                    logger.info("已导航到: %s", nav_url)
                except Exception as exc:
                    logger.warning("导航失败: %s - %s", nav_url, exc)
                await random_delay(1.0, 2.0)

            # 检查登录状态
            current_url = page.url.lower()
            try:
                page_text = (await page.locator("body").inner_text(timeout=5000)).lower()
            except Exception:
                page_text = ""
            if "login" in current_url or "登录" in page_text or "sign in" in page_text:
                return {"status": CaptureStatus.LOGIN_REQUIRED, "message": "登录态失效，请重新登录", "data": None}

            # 等待数据采集
            elapsed = 0
            while elapsed < duration_seconds:
                await asyncio.sleep(CAPTURE_REFRESH_SECONDS)
                elapsed += CAPTURE_REFRESH_SECONDS
                logger.info(
                    "百炼采集进度: %ss/%ss, 已捕获接口: %s",
                    min(elapsed, duration_seconds),
                    duration_seconds,
                    sorted(self.raw_data.keys()),
                )
                # 检查是否已收集到所有关键接口（含 Coding Plan）
                expected = {"seat_subscription", "token_plan_summary", "auto_renewal", "coding_plan_info"}
                if expected.issubset(self.raw_data.keys()):
                    break
        finally:
            await pw.stop()

        if self.error_status == CaptureStatus.LOGIN_REQUIRED:
            return {"status": CaptureStatus.LOGIN_REQUIRED, "message": self.error_message, "data": None}
        if not self.raw_data:
            return {"status": CaptureStatus.ENDPOINT_NOT_FOUND, "message": "未捕获到任何已确认接口", "data": None}

        parsed = self.parse(self.raw_data)
        # 检查核心字段
        core_values = (
            parsed.get("total_quota"),
            parsed.get("remaining_quota"),
            parsed.get("token_total_value"),
            parsed.get("token_surplus_value"),
        )
        if all(value is None for value in core_values):
            return {"status": CaptureStatus.PARSER_FAILED, "message": "配额关键字段全部为空，请检查字段映射", "data": parsed}

        return {"status": CaptureStatus.SUCCESS, "message": "采集成功", "data": parsed}

    def parse(self, raw_data: Any) -> dict[str, Any]:
        return parse_bailian_raw(raw_data, self.config)
