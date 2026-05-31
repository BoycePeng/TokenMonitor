from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from playwright.async_api import Response

from backend.config import (
    CAPTURE_REFRESH_SECONDS,
    CODEBUDDY_CONFIG,
    DEFAULT_CAPTURE_SECONDS,
    PROFILE_DIR,
    TARGET_URL,
    ensure_directories,
)
from backend.connectors.base_connector import BaseConnector
from backend.parsers.codebuddy_parser import parse_codebuddy_raw
from backend.status import CaptureStatus
from backend.utils.browser import BrowserNotReadyError, connect_to_system_browser, random_delay
from backend.utils.logger import get_logger

logger = get_logger(__name__)


class CodeBuddyEnterpriseConnector(BaseConnector):
    def __init__(self, config_path: str | Path = CODEBUDDY_CONFIG) -> None:
        self.config_path = Path(config_path)
        self.raw_data: dict[str, Any] = {}
        self.error_status: CaptureStatus | None = None
        self.error_message = ""
        self.config = self._load_config()
        self.target_url = self.config.get("target_url", TARGET_URL)

    def _load_config(self) -> dict[str, Any]:
        if not self.config_path.exists():
            self.error_status = CaptureStatus.CONFIG_MISSING
            self.error_message = f"配置文件不存在: {self.config_path}"
            return {}
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    async def login_check(self) -> bool:
        if not PROFILE_DIR.exists() or not any(PROFILE_DIR.iterdir()):
            self.error_status = CaptureStatus.LOGIN_REQUIRED
            self.error_message = "浏览器 Profile 不存在，请先运行登录脚本"
            return False
        return True

    async def discover(self) -> Any:
        from backend.discovery.network_recorder import record_codebuddy_network

        return await record_codebuddy_network()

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
            self.raw_data[endpoint_type] = await response.json()
            logger.info("已捕获确认接口: %s -> %s", endpoint_type, response.url)
        except Exception as exc:
            logger.debug("确认接口解析失败: %s", exc)

    async def capture(self, duration_seconds: int = DEFAULT_CAPTURE_SECONDS) -> dict[str, Any]:
        ensure_directories()
        if not self.config:
            return {"status": CaptureStatus.CONFIG_MISSING, "message": self.error_message, "data": None}
        if not await self.login_check():
            return {"status": CaptureStatus.LOGIN_REQUIRED, "message": self.error_message, "data": None}

        try:
            context, _browser, pw = await connect_to_system_browser(

                user_data_dir=PROFILE_DIR,
                target_url=self.target_url,
                launch_if_needed=False,
            )
        except BrowserNotReadyError as exc:
            return {"status": CaptureStatus.LOGIN_REQUIRED, "message": str(exc), "data": None}

        try:
            page = context.pages[0] if context.pages else await context.new_page()
            page.on("response", self._handle_response)
            await random_delay(0.5, 1.5)
            await page.goto(self.target_url, wait_until="domcontentloaded")

            current_url = page.url.lower()
            page_text = (await page.locator("body").inner_text(timeout=5000)).lower()
            if "login" in current_url or "登录" in page_text or "sign in" in page_text:
                return {"status": CaptureStatus.LOGIN_REQUIRED, "message": "登录态失效，请重新登录", "data": None}

            elapsed = 0
            while elapsed < duration_seconds:
                await asyncio.sleep(CAPTURE_REFRESH_SECONDS)
                elapsed += CAPTURE_REFRESH_SECONDS
                logger.info(
                    "稳定采集进度: %ss/%ss, 已捕获接口类型: %s",
                    min(elapsed, duration_seconds),
                    duration_seconds,
                    sorted(self.raw_data.keys()),
                )
                expected = set(self.config.get("endpoints", {}).keys())
                if expected and expected.issubset(self.raw_data.keys()):
                    break
        finally:
            # 只断开 Playwright 控制连接，不关闭已人工认证的系统浏览器窗口。
            await pw.stop()


        if self.error_status == CaptureStatus.LOGIN_REQUIRED:
            return {"status": CaptureStatus.LOGIN_REQUIRED, "message": self.error_message, "data": None}
        if not self.raw_data:
            return {"status": CaptureStatus.ENDPOINT_NOT_FOUND, "message": "未捕获到任何已确认接口", "data": None}

        parsed = self.parse(self.raw_data)
        core_values = (parsed.get("total_quota"), parsed.get("used_quota"), parsed.get("remaining_quota"))
        if all(value is None for value in core_values):
            return {"status": CaptureStatus.PARSER_FAILED, "message": "配额关键字段全部为空，请检查字段映射", "data": parsed}

        return {"status": CaptureStatus.SUCCESS, "message": "采集成功", "data": parsed}

    def parse(self, raw_data: Any) -> dict[str, Any]:
        return parse_codebuddy_raw(raw_data, self.config)
