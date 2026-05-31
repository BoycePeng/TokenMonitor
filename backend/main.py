from __future__ import annotations

import asyncio
import json
import sys
import threading
from pathlib import Path

# Windows 上 uvicorn 默认使用 SelectorEventLoop，不支持 subprocess
# 必须切换到 ProactorEventLoop 才能让 Playwright 正常工作
if sys.platform == "win32":
    asyncio.set_event_loop_policy(asyncio.WindowsProactorEventLoopPolicy())

from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Query, WebSocket, WebSocketDisconnect
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles

from backend.auth import PROVIDERS, create_token, get_provider_config, verify_token
from backend.capture_once import capture_once, capture_glm_once, capture_bailian_once
from backend.config import BAILIAN_CONFIG, GLM_CONFIG, ROOT_DIR
from backend.database.db import (
    get_bailian_quota_trend,
    get_bailian_snapshot_count,
    get_bailian_snapshot_history,
    get_capture_logs,
    get_glm_quota_trend,
    get_glm_snapshot_count,
    get_glm_snapshot_history,
    get_latest_bailian_snapshot,
    get_latest_glm_snapshots,
    get_latest_members,
    get_latest_snapshot,
    get_members_by_snapshot,
    get_quota_trend,
    get_recent_snapshots,
    get_snapshot_count,
    get_snapshot_history,
    init_db,
)
from backend.services.browser_service import BrowserService
from backend.services.screencast_service import ScreencastSession
from backend.status import CaptureStatus
from backend.utils.browser import is_cdp_ready, launch_system_browser
from backend.utils.cookie_manager import (
    clear_cookies,
    extract_cookies_from_profile,
    has_valid_cookies,
    save_cookies,
)
from backend.utils.logger import get_logger

logger = get_logger(__name__)

# 状态常量
STATUS_ALREADY_RUNNING = "already_running"
STATUS_STARTED = "started"
MSG_CAPTURE_RUNNING = "采集任务正在运行中"

FRONTEND_DIR = ROOT_DIR / "frontend"

@asynccontextmanager
async def lifespan(app: FastAPI):  # noqa: ARG001
    init_db()
    yield


app = FastAPI(title="TokenMonitor", version="0.3.0", lifespan=lifespan)

app.add_middleware(
    CORSMiddleware,
    allow_origins=[
        "http://localhost:17210",
        "http://127.0.0.1:17210",
        "http://localhost:3000",
    ],
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)

_bearer = HTTPBearer(auto_error=False)


async def require_auth(
    credentials: HTTPAuthorizationCredentials | None = Depends(_bearer),
) -> dict:
    # 跳过认证，直接放行（前端已移除登录页面）
    return {"sub": "anonymous", "provider": "none"}


def _unauthorized() -> JSONResponse:
    return JSONResponse(status_code=401, content={"detail": "未授权或 token 已过期"})


# ==================== Auth routes (no auth required) ====================


@app.get("/api/providers")
def api_providers() -> dict:
    """Return all available login providers with their status."""
    result = []
    for key, cfg in PROVIDERS.items():
        profile_dir = ROOT_DIR / "storage" / "profiles" / cfg.get("profile_dir", key)
        has_profile = profile_dir.exists() and any(profile_dir.iterdir())
        has_cookies = has_valid_cookies(key)
        result.append({
            "id": key,
            "name": cfg["name"],
            "login_url": cfg.get("login_url", ""),
            "has_profile": has_profile,
            "has_cookies": has_cookies,
            "cdp_ready": is_cdp_ready(),
        })
    return {"data": result}


@app.post("/api/auth/launch/{provider}")
def api_launch_browser(provider: str) -> dict:
    """Launch system browser to the provider's real login page."""
    cfg = get_provider_config(provider)
    if cfg is None:
        return JSONResponse(status_code=404, content={"detail": f"未知平台: {provider}"})

    profile_dir = ROOT_DIR / "storage" / "profiles" / cfg.get("profile_dir", provider)
    login_url = cfg.get("login_url", "")

    try:
        launch_system_browser(profile_dir, login_url)
        return {"status": "launched", "message": f"已启动浏览器，请在浏览器中完成登录"}
    except FileNotFoundError as exc:
        return JSONResponse(status_code=500, content={"detail": str(exc)})
    except Exception as exc:
        return JSONResponse(status_code=500, content={"detail": f"启动浏览器失败: {exc}"})


@app.get("/api/auth/check/{provider}")
def api_check_login(provider: str) -> dict:
    """Check if the provider's browser is logged in (CDP available + has profile)."""
    cfg = get_provider_config(provider)
    if cfg is None:
        return JSONResponse(status_code=404, content={"detail": f"未知平台: {provider}"})

    profile_dir = ROOT_DIR / "storage" / "profiles" / cfg.get("profile_dir", provider)
    has_profile = profile_dir.exists() and any(profile_dir.iterdir())
    cdp_ok = is_cdp_ready()

    if cdp_ok and has_profile:
        # 登录成功时自动提取并保存 Cookie
        if not has_valid_cookies(provider):
            try:
                cookies = extract_cookies_from_profile(profile_dir)
                if cookies:
                    save_cookies(provider, cookies)
            except Exception:
                pass  # Cookie 提取失败不阻塞登录流程
        token = create_token(provider)
        return {"status": "logged_in", "token": token}

    if has_profile and not cdp_ok:
        # 浏览器已关闭但有 Profile — 如果有 Cookie 仍可使用
        if has_valid_cookies(provider):
            token = create_token(provider)
            return {"status": "logged_in", "token": token, "mode": "cookie"}
        return {"status": "browser_closed", "message": "浏览器已关闭，Cookie 不可用。请重新启动浏览器登录。"}

    return {"status": "not_logged_in", "message": "尚未登录，请点击卡片启动浏览器完成登录"}


@app.post("/api/auth/confirm/{provider}")
def api_confirm_login(provider: str) -> dict:
    """User confirms they've logged in. Issue JWT token."""
    cfg = get_provider_config(provider)
    if cfg is None:
        return JSONResponse(status_code=404, content={"detail": f"未知平台: {provider}"})

    profile_dir = ROOT_DIR / "storage" / "profiles" / cfg.get("profile_dir", provider)
    has_profile = profile_dir.exists() and any(profile_dir.iterdir())

    if not has_profile:
        return JSONResponse(
            status_code=400,
            content={"detail": "未检测到登录状态，请先在浏览器中完成登录"},
        )

    # 确认登录时自动提取 Cookie
    try:
        cookies = extract_cookies_from_profile(profile_dir)
        if cookies:
            save_cookies(provider, cookies)
    except Exception:
        pass

    token = create_token(provider)
    return {"token": token, "provider": provider}


@app.get("/api/auth/verify")
def api_verify_auth(payload: dict = Depends(require_auth)) -> dict:
    """验证当前 JWT token 是否有效。"""
    return {"valid": True, "provider": payload.get("provider")}


# ==================== Public routes ====================


@app.get("/health")
def health() -> dict[str, str]:
    """健康检查端点。"""
    return {"status": "ok"}


# ==================== Protected API routes ====================


@app.get("/api/snapshots/latest")
def api_latest_snapshot(_payload: dict = Depends(require_auth)) -> dict[str, object | None]:
    """获取最新的 CodeBuddy 企业版快照。"""
    return {"data": get_latest_snapshot()}


@app.get("/api/snapshots/history")
def api_snapshot_history(
    _payload: dict = Depends(require_auth),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict[str, object]:
    """获取 CodeBuddy 快照历史（分页）。"""
    rows = get_snapshot_history(limit=limit, offset=offset)
    total = get_snapshot_count()
    return {"data": rows, "total": total, "limit": limit, "offset": offset}


@app.get("/api/snapshots/{snapshot_id}/members")
def api_snapshot_members(
    snapshot_id: int,
    _payload: dict = Depends(require_auth),
) -> dict[str, object]:
    """获取指定快照的成员用量列表。"""
    return {"data": get_members_by_snapshot(snapshot_id)}


@app.get("/api/members/latest")
def api_latest_members(_payload: dict = Depends(require_auth)) -> dict[str, object]:
    """获取最新快照的成员用量列表。"""
    return {"data": get_latest_members()}


@app.get("/api/capture/logs")
def api_capture_logs(
    _payload: dict = Depends(require_auth),
    limit: int = Query(50, ge=1, le=200),
) -> dict[str, object]:
    """获取采集日志（最近 N 条）。"""
    return {"data": get_capture_logs(limit=limit)}


@app.get("/api/snapshots/recent")
def api_recent_snapshots(
    _payload: dict = Depends(require_auth),
    limit: int = Query(20, ge=1, le=100),
) -> dict[str, object]:
    """获取所有平台最近的快照摘要。"""
    return {"data": get_recent_snapshots(limit=limit)}


@app.get("/api/quota/trend")
def api_quota_trend(
    _payload: dict = Depends(require_auth),
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, object]:
    """获取 CodeBuddy 配额趋势。"""
    return {"data": get_quota_trend(limit=limit)}


# ==================== Capture trigger ====================

_capture_lock = threading.Lock()
_capture_status: dict = {"running": False, "result": None, "message": "", "platforms": {}}


def _detect_configured_platforms() -> list[str]:
    """检测已配置的平台列表。"""
    platforms = []

    # CodeBuddy: 检查是否有配置文件、cookie 或 profile
    from backend.config import CODEBUDDY_CONFIG, PROFILE_DIR as _cb_profile
    cb_configured = False
    if has_valid_cookies("codebuddy"):
        cb_configured = True
    elif CODEBUDDY_CONFIG.exists():
        cb_configured = True
    elif _cb_profile.exists() and any(_cb_profile.iterdir()):
        cb_configured = True
    if cb_configured:
        platforms.append("codebuddy")

    # GLM: 检查配置文件中是否有账号
    if GLM_CONFIG.exists():
        try:
            cfg = json.loads(GLM_CONFIG.read_text(encoding="utf-8"))
            accounts = cfg.get("accounts", [])
            if any(a.get("auth_token", "").strip() for a in accounts):
                platforms.append("glm")
        except Exception:
            pass

    # Bailian: 检查配置文件和 profile
    from backend.config import BAILIAN_PROFILE_DIR as _bl_profile
    bl_configured = False
    if has_valid_cookies("bailian"):
        bl_configured = True
    elif BAILIAN_CONFIG.exists():
        bl_configured = True
    elif _bl_profile.exists() and any(_bl_profile.iterdir()):
        bl_configured = True
    if bl_configured:
        platforms.append("bailian")

    return platforms


def _cleanup_old_data() -> None:
    """清理超过保留期的旧数据。"""
    try:
        from backend.database.db import cleanup_old_data
        settings = _load_settings()
        retention_days = settings.get("data_retention", 90)
        deleted = cleanup_old_data(retention_days)
        total_deleted = sum(deleted.values())
        if total_deleted > 0:
            logger.info("数据清理完成 (保留 %d 天): %s", retention_days, deleted)
    except Exception as exc:
        logger.warning("数据清理失败: %s", exc)


def _run_all_capture_sync() -> None:
    """依次采集所有已配置的平台。"""
    platforms = _detect_configured_platforms()
    results: dict[str, str] = {}

    if not platforms:
        with _capture_lock:
            _capture_status["result"] = "NO_PLATFORM"
            _capture_status["message"] = "没有已配置的平台，请先配置至少一个平台"
            _capture_status["running"] = False
        return

    for p in platforms:
        try:
            loop = asyncio.new_event_loop()
            try:
                if p == "codebuddy":
                    status = loop.run_until_complete(capture_once())
                elif p == "glm":
                    status = loop.run_until_complete(capture_glm_once())
                elif p == "bailian":
                    status = loop.run_until_complete(capture_bailian_once())
                else:
                    continue
            finally:
                loop.close()
            results[p] = status.value
            with _capture_lock:
                _capture_status["platforms"][p] = status.value
        except Exception as exc:
            results[p] = "ERROR"
            with _capture_lock:
                _capture_status["platforms"][p] = f"ERROR: {exc}"

    with _capture_lock:
        _capture_status["result"] = "DONE"
        _capture_status["message"] = f"采集完成: {', '.join(f'{p}={v}' for p, v in results.items())}"

    _cleanup_old_data()

    with _capture_lock:
        _capture_status["running"] = False


@app.post("/api/capture/trigger")
def api_trigger_capture(
    _payload: dict = Depends(require_auth),
) -> dict:
    """Trigger capture for all configured platforms. Returns immediately."""
    with _capture_lock:
        if _capture_status["running"]:
            return {"status": STATUS_ALREADY_RUNNING, "message": MSG_CAPTURE_RUNNING}

    platforms = _detect_configured_platforms()
    if not platforms:
        return {"status": "no_platform", "message": "没有已配置的平台，请先配置至少一个平台"}

    with _capture_lock:
        _capture_status["running"] = True
        _capture_status["result"] = None
        _capture_status["message"] = f"采集已启动: {', '.join(platforms)}"
        _capture_status["platforms"] = {}

    t = threading.Thread(target=_run_all_capture_sync, daemon=True)
    t.start()

    return {"status": STATUS_STARTED, "message": f"采集任务已启动: {', '.join(platforms)}", "platforms": platforms}


@app.get("/api/capture/status")
def api_capture_status(_payload: dict = Depends(require_auth)) -> dict:
    """Check current capture status."""
    with _capture_lock:
        return {
            "running": _capture_status["running"],
            "result": _capture_status["result"],
            "message": _capture_status["message"],
            "platforms": _capture_status["platforms"],
        }


# ==================== Embedded Browser API ====================


@app.post("/api/browser/{provider}/launch")
async def api_browser_launch(
    provider: str,
    _payload: dict = Depends(require_auth),
    headless: bool = Query(False),
) -> dict:
    """Launch an embedded browser instance."""
    cfg = get_provider_config(provider)
    if cfg is None:
        return JSONResponse(status_code=404, content={"detail": f"未知平台: {provider}"})

    try:
        inst = await BrowserService.launch(
            provider,
            headless=headless,
            target_url=cfg.get("login_url", ""),
        )
        return {"status": "launched", "message": f"浏览器已启动: {provider}", "state": inst.state.value}
    except Exception as exc:
        return JSONResponse(status_code=500, content={"detail": f"启动浏览器失败: {exc}"})


@app.post("/api/browser/{provider}/close")
async def api_browser_close(
    provider: str,
    _payload: dict = Depends(require_auth),
) -> dict:
    """Close an embedded browser instance."""
    await BrowserService.close(provider)
    return {"status": "closed", "message": f"浏览器已关闭: {provider}"}


@app.get("/api/browser/{provider}/status")
async def api_browser_status(
    provider: str,
    _payload: dict = Depends(require_auth),
) -> dict:
    """Get embedded browser status."""
    return {"data": BrowserService.get_status(provider)}


@app.post("/api/browser/{provider}/navigate")
async def api_browser_navigate(
    provider: str,
    body: dict,
    _payload: dict = Depends(require_auth),
) -> dict:
    """Navigate the embedded browser."""
    action = body.get("action", "goto")
    url = body.get("url", "")

    try:
        inst = BrowserService.get_instance(provider)
        if inst is None or inst.page is None:
            return JSONResponse(status_code=400, content={"detail": "浏览器未运行"})

        if action == "goto" and url:
            await BrowserService.navigate(provider, url)
        elif action == "back":
            await inst.page.go_back()
        elif action == "forward":
            await inst.page.go_forward()
        elif action == "refresh":
            await inst.page.reload()

        current_url = inst.page.url if inst.page else ""
        return {"status": "ok", "url": current_url}
    except Exception as exc:
        return JSONResponse(status_code=500, content={"detail": str(exc)})


@app.websocket("/ws/browser/{provider}/stream")
async def ws_browser_stream(websocket: WebSocket, provider: str) -> None:
    """WebSocket endpoint for browser screencast stream."""
    # 跳过认证（前端已移除登录页面）
    await websocket.accept()
    session = ScreencastSession(provider, websocket)
    try:
        await session.start()
    except WebSocketDisconnect:
        pass
    except Exception as exc:
        logger.error("Screencast session error: %s", exc)
    finally:
        await session.stop()


# ==================== GLM Coding Plan API ====================


@app.get("/api/glm/snapshots/latest")
def api_glm_latest_snapshots(_payload: dict = Depends(require_auth)) -> dict[str, object]:
    """获取每个 GLM 账号的最新快照。"""
    return {"data": get_latest_glm_snapshots()}


@app.get("/api/glm/snapshots/history")
def api_glm_snapshot_history(
    _payload: dict = Depends(require_auth),
    account_id: str | None = Query(None),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict[str, object]:
    """获取 GLM 快照历史。"""
    rows = get_glm_snapshot_history(account_id=account_id, limit=limit, offset=offset)
    total = get_glm_snapshot_count(account_id=account_id)
    return {"data": rows, "total": total, "limit": limit, "offset": offset}


@app.get("/api/glm/quota/trend")
def api_glm_quota_trend(
    _payload: dict = Depends(require_auth),
    account_id: str | None = Query(None),
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, object]:
    """获取 GLM 配额趋势。"""
    return {"data": get_glm_quota_trend(account_id=account_id, limit=limit)}


@app.post("/api/glm/capture/trigger")
async def api_glm_trigger_capture(
    _payload: dict = Depends(require_auth),
) -> dict:
    """触发 GLM Coding Plan 采集。"""
    with _capture_lock:
        if _capture_status["running"]:
            return {"status": STATUS_ALREADY_RUNNING, "message": MSG_CAPTURE_RUNNING}
        _capture_status["running"] = True
        _capture_status["result"] = None
        _capture_status["message"] = "GLM 采集已启动"

    def _run_glm() -> None:
        try:
            loop = asyncio.new_event_loop()
            try:
                status = loop.run_until_complete(capture_glm_once())
            finally:
                loop.close()
            with _capture_lock:
                _capture_status["result"] = status.value
                _capture_status["message"] = f"GLM 采集完成: {status.value}"
        except Exception as exc:
            with _capture_lock:
                _capture_status["result"] = "ERROR"
                _capture_status["message"] = f"GLM 采集异常: {exc}"
        finally:
            with _capture_lock:
                _capture_status["running"] = False

    t = threading.Thread(target=_run_glm, daemon=True)
    t.start()

    return {"status": STATUS_STARTED, "message": "GLM 采集任务已启动"}


# ==================== GLM Config API ====================


@app.get("/api/glm/config")
def api_glm_get_config(_payload: dict = Depends(require_auth)) -> dict:
    """获取 GLM 配置（脱敏 auth_token）。"""
    import copy

    if not GLM_CONFIG.exists():
        return {"data": {"accounts": []}}

    try:
        cfg = json.loads(GLM_CONFIG.read_text(encoding="utf-8"))
    except Exception:
        return {"data": {"accounts": []}}

    # 深拷贝避免修改原始配置对象
    cfg_safe = copy.deepcopy(cfg)

    # 脱敏：auth_token 只显示前8位 + ***
    for acc in cfg_safe.get("accounts", []):
        token = acc.get("auth_token", "")
        if token and len(token) > 8:
            acc["auth_token_masked"] = token[:8] + "***" + token[-4:]
        elif token:
            acc["auth_token_masked"] = "***"
        else:
            acc["auth_token_masked"] = ""
        acc.pop("auth_token", None)

    return {"data": cfg_safe}


def _build_glm_config(accounts: list[dict]) -> dict | JSONResponse:
    """构建 GLM 配置对象。返回配置 dict，或 JSONResponse 表示校验失败。"""
    config = {
        "platform": "glm_coding_plan",
        "base_url": "https://open.bigmodel.cn",
        "description": "GLM Coding Plan 用量监控配置",
        "accounts": [],
        "endpoints": {
            "model_usage": {
                "path": "/api/monitor/usage/model-usage",
                "method": "GET",
                "params": {"startTime": "auto_yesterday", "endTime": "auto_now"},
                "description": "模型调用量（近24h）",
            },
            "tool_usage": {
                "path": "/api/monitor/usage/tool-usage",
                "method": "GET",
                "params": {"startTime": "auto_yesterday", "endTime": "auto_now"},
                "description": "工具调用量（近24h）",
            },
            "quota_limit": {
                "path": "/api/monitor/usage/quota/limit",
                "method": "GET",
                "params": {},
                "description": "配额上限与已用百分比",
            },
        },
        "capture_settings": {
            "max_concurrent": 5,
            "timeout_seconds": 30,
            "retry_count": 2,
        },
    }

    for i, acc in enumerate(accounts):
        account_id = acc.get("account_id", f"account_{i + 1}").strip()
        account_label = acc.get("account_label", f"GLM账号{i + 1}").strip()
        auth_token = acc.get("auth_token", "").strip()

        if not auth_token:
            return JSONResponse(
                status_code=400,
                content={"detail": f"账号 {account_label} 的 auth_token 不能为空"},
            )

        config["accounts"].append({
            "account_id": account_id,
            "account_label": account_label,
            "auth_token": auth_token,
        })

    return config


@app.post("/api/glm/config")
def api_glm_save_config(
    body: dict,
    _payload: dict = Depends(require_auth),
) -> dict:
    """保存 GLM 配置。body.accounts 中每个账号需包含 account_id, account_label, auth_token。"""
    accounts = body.get("accounts", [])
    if not accounts:
        return JSONResponse(status_code=400, content={"detail": "至少需要一个账号"})

    config = _build_glm_config(accounts)
    if isinstance(config, JSONResponse):
        return config

    GLM_CONFIG.parent.mkdir(parents=True, exist_ok=True)
    GLM_CONFIG.write_text(json.dumps(config, ensure_ascii=False, indent=2), encoding="utf-8")

    return {"status": "saved", "message": f"已保存 {len(config['accounts'])} 个账号配置"}


# ==================== Settings API ====================

_SETTINGS_FILE = ROOT_DIR / "storage" / "configs" / "app_settings.json"


def _load_settings() -> dict:
    """加载应用设置。"""
    if _SETTINGS_FILE.exists():
        try:
            return json.loads(_SETTINGS_FILE.read_text(encoding="utf-8"))
        except Exception:
            pass
    return {"capture_interval": 15, "browser_mode": "headless", "data_retention": 90}


def _save_settings_file(settings: dict) -> None:
    """保存应用设置。"""
    _SETTINGS_FILE.parent.mkdir(parents=True, exist_ok=True)
    _SETTINGS_FILE.write_text(json.dumps(settings, ensure_ascii=False, indent=2), encoding="utf-8")


@app.get("/api/settings")
def api_get_settings(_payload: dict = Depends(require_auth)) -> dict:
    """获取应用设置。"""
    return {"data": _load_settings()}


@app.post("/api/settings")
def api_save_settings(body: dict, _payload: dict = Depends(require_auth)) -> dict:
    """保存应用设置。"""
    current = _load_settings()
    if "capture_interval" in body:
        val = int(body["capture_interval"])
        if val < 5:
            val = 5
        if val > 3600:
            val = 3600
        current["capture_interval"] = val
    if "browser_mode" in body:
        current["browser_mode"] = body["browser_mode"]
    if "data_retention" in body:
        val = int(body["data_retention"])
        if val < 7:
            val = 7
        if val > 365:
            val = 365
        current["data_retention"] = val
    _save_settings_file(current)
    return {"status": "saved", "data": current}


# ==================== Bailian API ====================


@app.get("/api/bailian/snapshots/latest")
def api_bailian_latest_snapshot(_payload: dict = Depends(require_auth)) -> dict[str, object]:
    """获取最新的百炼快照。"""
    return {"data": get_latest_bailian_snapshot()}


@app.get("/api/bailian/snapshots/history")
def api_bailian_snapshot_history(
    _payload: dict = Depends(require_auth),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
) -> dict[str, object]:
    """获取百炼快照历史。"""
    rows = get_bailian_snapshot_history(limit=limit, offset=offset)
    total = get_bailian_snapshot_count()
    return {"data": rows, "total": total, "limit": limit, "offset": offset}


@app.get("/api/bailian/quota/trend")
def api_bailian_quota_trend(
    _payload: dict = Depends(require_auth),
    limit: int = Query(100, ge=1, le=500),
) -> dict[str, object]:
    """获取百炼配额趋势。"""
    return {"data": get_bailian_quota_trend(limit=limit)}


@app.post("/api/bailian/capture/trigger")
async def api_bailian_trigger_capture(
    _payload: dict = Depends(require_auth),
) -> dict:
    """触发百炼采集。"""
    with _capture_lock:
        if _capture_status["running"]:
            return {"status": STATUS_ALREADY_RUNNING, "message": MSG_CAPTURE_RUNNING}
        _capture_status["running"] = True
        _capture_status["result"] = None
        _capture_status["message"] = "百炼采集已启动"

    def _run_bailian() -> None:
        try:
            loop = asyncio.new_event_loop()
            try:
                status = loop.run_until_complete(capture_bailian_once())
            finally:
                loop.close()
            with _capture_lock:
                _capture_status["result"] = status.value
                _capture_status["message"] = f"百炼采集完成: {status.value}"
        except Exception as exc:
            with _capture_lock:
                _capture_status["result"] = "ERROR"
                _capture_status["message"] = f"百炼采集异常: {exc}"
        finally:
            with _capture_lock:
                _capture_status["running"] = False

    t = threading.Thread(target=_run_bailian, daemon=True)
    t.start()

    return {"status": STATUS_STARTED, "message": "百炼采集任务已启动"}


# ==================== Static files (must be last) ====================


@app.get("/")
def serve_index() -> FileResponse:
    """提供前端首页。"""
    return FileResponse(FRONTEND_DIR / "index.html", media_type="text/html")


app.mount("/assets", StaticFiles(directory=str(FRONTEND_DIR)), name="assets")
