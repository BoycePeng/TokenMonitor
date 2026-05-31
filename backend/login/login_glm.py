"""GLM Coding Plan 登录脚本。

启动系统浏览器到智谱AI开放平台，用户手动完成登录后，
脚本从浏览器中提取 ANTHROPIC_AUTH_TOKEN（即 Coding Plan 的认证令牌），
保存到环境变量配置文件中供后续 HTTP 采集使用。

使用方式：
  python -m backend.login.login_glm
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

from backend.config import (
    GLM_CONFIG,
    GLM_PROFILE_DIR,
    PLATFORM_GLM_CODING_PLAN,
    ensure_directories,
)
from backend.utils.browser import DEBUG_PORT, launch_system_browser
from backend.utils.logger import get_logger

logger = get_logger(__name__)

GLM_LOGIN_URL = "https://open.bigmodel.cn"
TOKEN_STORAGE_DIR = Path(__file__).resolve().parent.parent.parent / "storage" / "glm_tokens"


def login_glm() -> None:
    """启动浏览器让用户登录 GLM Coding Plan。"""
    ensure_directories()
    TOKEN_STORAGE_DIR.mkdir(parents=True, exist_ok=True)

    process = launch_system_browser(GLM_PROFILE_DIR, GLM_LOGIN_URL)

    logger.info("已启动系统浏览器，Profile: %s", GLM_PROFILE_DIR)
    print("=" * 60)
    print("GLM Coding Plan 登录")
    print("=" * 60)
    print(f"已使用系统 Chrome/Edge 打开智谱AI开放平台。")
    print(f"调试端口: {DEBUG_PORT}")
    print()
    print("请在浏览器中完成以下操作：")
    print("  1. 登录你的智谱AI账号")
    print("  2. 进入 Coding Plan 管理页面")
    print("  3. 打开浏览器开发者工具 (F12)")
    print("  4. 在 Network 标签中找到任意 API 请求")
    print("  5. 复制请求头中的 Authorization 值")
    print()
    print("或者，脚本可以自动从浏览器中提取 token。")
    print()
    input("完成登录后，按 Enter 自动提取 token...")

    # 尝试自动提取 token
    token = asyncio.run(_extract_token_from_browser())

    if token:
        _save_token(token)
        print(f"\n✓ Token 已提取并保存!")
        print(f"  Token: {token[:20]}...{token[-10:]}")
    else:
        print("\n自动提取失败，请手动输入 Authorization token:")
        token = input("Token: ").strip()
        if token:
            _save_token(token)
            print("Token 已保存!")
        else:
            print("未提供 token，退出。")
            return

    if process.poll() is None:
        print("\n登录态已保存。可以关闭浏览器窗口。")
    logger.info("GLM 登录完成, token 已保存")


async def _extract_token_from_browser() -> str | None:
    """从已登录的浏览器中自动提取 auth_token。

    通过 CDP 连接浏览器，拦截网络请求获取 Authorization 头。
    """
    from backend.utils.browser import connect_to_system_browser

    try:
        context, browser, pw = await connect_to_system_browser(
            user_data_dir=GLM_PROFILE_DIR,
            target_url=GLM_LOGIN_URL,
            launch_if_needed=False,
        )
    except Exception as exc:
        logger.warning("连接浏览器失败: %s", exc)
        return None

    extracted_token: str | None = None

    async def _handle_request(request: Any) -> None:
        nonlocal extracted_token
        headers = request.headers
        auth = headers.get("authorization", "")
        if auth and not extracted_token:
            # 去掉可能的 Bearer 前缀
            token = auth.replace("Bearer ", "").strip()
            if token:
                extracted_token = token
                logger.info("从浏览器请求中提取到 token: %s...", token[:20])

    try:
        page = context.pages[0] if context.pages else await context.new_page()
        page.on("request", _handle_request)

        # 刷新页面触发请求
        await page.reload(wait_until="domcontentloaded", timeout=15000)

        # 等待捕获 token
        for _ in range(12):
            if extracted_token:
                break
            await asyncio.sleep(1)

        page.remove_listener("request", _handle_request)
    except Exception as exc:
        logger.warning("提取 token 过程异常: %s", exc)
    finally:
        await pw.stop()

    return extracted_token


def _save_token(token: str, account_id: str = "account_1") -> None:
    """将 token 保存到配置文件中。"""
    config_path = GLM_CONFIG
    config: dict[str, Any] = {}

    if config_path.exists():
        try:
            config = json.loads(config_path.read_text(encoding="utf-8"))
        except Exception:
            config = {}

    # 确保模板结构
    if "accounts" not in config:
        config["accounts"] = []

    # 更新或添加账号
    found = False
    for acc in config["accounts"]:
        if acc.get("account_id") == account_id:
            acc["auth_token"] = token
            found = True
            break

    if not found:
        config["accounts"].append({
            "account_id": account_id,
            "account_label": f"GLM账号{len(config['accounts']) + 1}",
            "auth_token": token,
        })

    config_path.parent.mkdir(parents=True, exist_ok=True)
    config_path.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Token 已保存到: %s", config_path)


if __name__ == "__main__":
    login_glm()
