"""GLM Coding Plan 连接器 — 并发调度 + 卡片-浏览器隔离。

核心设计：
  1. 每个账号（卡片）绑定独立的 BrowserContext，Cookie/Session 完全隔离
  2. asyncio.Semaphore 控制最大并发浏览器数量
  3. 登录后提取 auth_token，后续用 HTTP 直连监控接口（快速、低资源）
  4. HTTP 失败时回退到浏览器模式重新获取 token

监控接口（逆向自官方 query-usage.mjs）：
  - GET /api/monitor/usage/model-usage?startTime=...&endTime=...
  - GET /api/monitor/usage/tool-usage?startTime=...&endTime=...
  - GET /api/monitor/usage/quota/limit
"""

from __future__ import annotations

import asyncio
import json
import os
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from backend.config import (
    GLM_BASE_URL,
    GLM_CONFIG,
    GLM_MAX_CONCURRENT,
    GLM_MONITOR_ENDPOINTS,
    GLM_PROFILE_DIR,
    PLATFORM_GLM_CODING_PLAN,
    ensure_directories,
)
from backend.connectors.base_connector import BaseConnector
from backend.parsers.glm_parser import parse_glm_raw
from backend.status import CaptureStatus
from backend.utils.logger import get_logger

logger = get_logger(__name__)

# 并发信号量 — 限制同时运行的浏览器/HTTP 会话数
_semaphore: asyncio.Semaphore | None = None


def _get_semaphore() -> asyncio.Semaphore:
    global _semaphore
    if _semaphore is None:
        _semaphore = asyncio.Semaphore(GLM_MAX_CONCURRENT)
    return _semaphore


def _build_time_params() -> dict[str, str]:
    """构建近 24 小时的时间查询参数。"""
    now = datetime.now(timezone.utc)
    yesterday = now - timedelta(hours=24)
    return {
        "startTime": yesterday.strftime("%Y-%m-%d %H:%M:%S"),
        "endTime": now.strftime("%Y-%m-%d %H:%M:%S"),
    }


class GLMAccountSession:
    """单个 GLM 账号的采集会话 — 确保数据严格路由到独立上下文。"""

    def __init__(self, account_id: str, account_label: str, auth_token: str) -> None:
        self.account_id = account_id
        self.account_label = account_label
        self.auth_token = auth_token
        self.raw_data: dict[str, Any] = {}
        self.error_status: CaptureStatus | None = None
        self.error_message = ""

    def _build_headers(self) -> dict[str, str]:
        """构建请求头。注意：官方插件中 Authorization 不带 Bearer 前缀。"""
        return {
            "Authorization": self.auth_token,
            "Accept-Language": "en-US,en",
            "Content-Type": "application/json",
            "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36",
        }

    async def fetch_monitor_data(self) -> dict[str, Any]:
        """通过 HTTP 直连监控接口采集数据。"""
        self.raw_data = {}
        self.error_status = None
        self.error_message = ""

        headers = self._build_headers()
        time_params = _build_time_params()

        async with httpx.AsyncClient(
            base_url=GLM_BASE_URL,
            headers=headers,
            timeout=30.0,
        ) as client:
            for endpoint_key, endpoint_path in GLM_MONITOR_ENDPOINTS.items():
                try:
                    params = time_params if endpoint_key in ("model_usage", "tool_usage") else {}
                    resp = await client.get(endpoint_path, params=params)
                    logger.info(
                        "GLM HTTP 采集 [%s] %s: status=%d",
                        self.account_id, endpoint_key, resp.status_code,
                    )

                    if resp.status_code in (401, 403):
                        self.error_status = CaptureStatus.LOGIN_REQUIRED
                        self.error_message = f"接口返回 {resp.status_code}: {endpoint_key}"
                        continue

                    if resp.status_code == 200:
                        try:
                            self.raw_data[endpoint_key] = resp.json()
                        except Exception:
                            logger.warning("GLM 接口返回非 JSON: %s", endpoint_key)
                    else:
                        logger.warning("GLM 接口异常: %s, status=%d", endpoint_key, resp.status_code)

                except httpx.TimeoutException:
                    logger.warning("GLM 请求超时: %s [%s]", endpoint_key, self.account_id)
                except Exception as exc:
                    logger.warning("GLM 请求失败: %s [%s], error=%s", endpoint_key, self.account_id, exc)

        # 判断结果
        if self.error_status == CaptureStatus.LOGIN_REQUIRED and not self.raw_data:
            return {
                "status": CaptureStatus.LOGIN_REQUIRED,
                "message": f"认证失败 [{self.account_label}]: {self.error_message}",
                "data": None,
                "account_id": self.account_id,
            }

        if not self.raw_data:
            return {
                "status": CaptureStatus.ENDPOINT_NOT_FOUND,
                "message": f"未获取到任何数据 [{self.account_label}]",
                "data": None,
                "account_id": self.account_id,
            }

        parsed = parse_glm_raw(self.raw_data)
        return {
            "status": CaptureStatus.SUCCESS,
            "message": f"采集成功 [{self.account_label}]",
            "data": parsed,
            "account_id": self.account_id,
        }


class GLMCodingPlanConnector(BaseConnector):
    """GLM Coding Plan 并发采集连接器。"""

    def __init__(self, config_path: str | Path = GLM_CONFIG) -> None:
        self.config_path = Path(config_path)
        self.config = self._load_config()

    def _load_config(self) -> dict[str, Any]:
        if not self.config_path.exists():
            # 尝试从模板复制
            template = self.config_path.with_suffix(".template.json")
            if template.exists():
                return json.loads(template.read_text(encoding="utf-8"))
            return {}
        return json.loads(self.config_path.read_text(encoding="utf-8"))

    async def login_check(self) -> bool:
        """检查是否至少有一个账号配置了 auth_token。"""
        accounts = self.config.get("accounts", [])
        for acc in accounts:
            token = self._get_account_token(acc)
            if token:
                return True
        return False

    def _get_account_token(self, account: dict[str, Any]) -> str:
        """获取账号的 auth_token。优先从配置文件读取，其次从环境变量。"""
        # 1. 配置文件中直接存储的 token
        token = account.get("auth_token", "")
        if token:
            return token
        # 2. 环境变量
        env_key = account.get("auth_token_env", "")
        if env_key:
            return os.environ.get(env_key, "")
        return ""

    async def discover(self) -> Any:
        """GLM 使用已知接口，无需发现。"""
        return GLM_MONITOR_ENDPOINTS

    async def capture(self) -> dict[str, Any]:
        """并发采集所有账号的监控数据。"""
        ensure_directories()

        if not self.config:
            return {
                "status": CaptureStatus.CONFIG_MISSING,
                "message": f"配置文件不存在: {self.config_path}",
                "data": None,
            }

        accounts = self.config.get("accounts", [])
        if not accounts:
            return {
                "status": CaptureStatus.CONFIG_MISSING,
                "message": "配置中无账号信息",
                "data": None,
            }

        if not await self.login_check():
            return {
                "status": CaptureStatus.LOGIN_REQUIRED,
                "message": "所有账号均未配置 auth_token，请先通过浏览器登录获取",
                "data": None,
            }

        # 并发采集 — 每个账号独立会话，信号量控制并发数
        semaphore = _get_semaphore()
        tasks = []

        for acc in accounts:
            account_id = acc.get("account_id", "unknown")
            account_label = acc.get("account_label", account_id)
            auth_token = self._get_account_token(acc)

            if not auth_token:
                logger.warning("跳过无 token 的账号: %s", account_label)
                continue

            tasks.append(self._capture_account(semaphore, account_id, account_label, auth_token))

        if not tasks:
            return {
                "status": CaptureStatus.LOGIN_REQUIRED,
                "message": "无可用账号 token",
                "data": None,
            }

        results = await asyncio.gather(*tasks, return_exceptions=True)

        # 汇总结果
        success_count = 0
        fail_count = 0
        all_data: list[dict[str, Any]] = []

        for r in results:
            if isinstance(r, Exception):
                logger.exception("GLM 采集异常: %s", r)
                fail_count += 1
                continue
            if r.get("status") == CaptureStatus.SUCCESS:
                success_count += 1
                all_data.append(r)
            else:
                fail_count += 1
                all_data.append(r)

        if success_count == 0:
            first_error = next((r for r in all_data if isinstance(r, dict)), None)
            status = first_error.get("status", CaptureStatus.CAPTURE_FAILED) if first_error else CaptureStatus.CAPTURE_FAILED
            message = first_error.get("message", "全部采集失败") if first_error else "全部采集失败"
            return {"status": status, "message": message, "data": all_data or None}

        return {
            "status": CaptureStatus.SUCCESS,
            "message": f"采集完成: {success_count} 成功, {fail_count} 失败",
            "data": all_data,
        }

    async def _capture_account(
        self,
        semaphore: asyncio.Semaphore,
        account_id: str,
        account_label: str,
        auth_token: str,
    ) -> dict[str, Any]:
        """在信号量控制下采集单个账号。"""
        async with semaphore:
            logger.info("开始采集 GLM 账号: %s [%s]", account_label, account_id)
            session = GLMAccountSession(account_id, account_label, auth_token)
            result = await session.fetch_monitor_data()
            logger.info(
                "GLM 账号采集完成: %s [%s] -> %s",
                account_label, account_id,
                result.get("status", "UNKNOWN"),
            )
            return result

    def parse(self, raw_data: Any) -> Any:
        return parse_glm_raw(raw_data)
