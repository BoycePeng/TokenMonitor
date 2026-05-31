"""CDP Screencast 服务 — 帧捕获 + 输入事件转发。

Playwright 运行在专用线程中，CDP 操作必须通过 _pw_loop 提交。
帧数据通过线程安全队列从 Playwright 线程传递到主事件循环，
再通过 WebSocket 发送给前端。
"""

from __future__ import annotations

import asyncio
import base64
import queue
import time
from typing import Any

from fastapi import WebSocket, WebSocketDisconnect

from backend.services.browser_service import BrowserService, BrowserState, _pw_loop
from backend.utils.logger import get_logger

logger = get_logger(__name__)

# Screencast 参数
SCREENCAST_FORMAT = "jpeg"
SCREENCAST_QUALITY = 50        # 从 70 降到 50，减少编码开销
SCREENCAST_MAX_WIDTH = 960     # 从 1280 降到 960
SCREENCAST_MAX_HEIGHT = 540    # 从 720 降到 540
SCREENCAST_EVERY_NTH_FRAME = 2 # 每隔 1 帧才捕获，帧率减半

# 常用键的 Windows Virtual Key Code 映射
_VK_MAP: dict[str, int] = {
    "Backspace": 0x08, "Tab": 0x09, "Enter": 0x0D, "Shift": 0x10,
    "Control": 0x11, "Alt": 0x12, "Pause": 0x13, "CapsLock": 0x14,
    "Escape": 0x1B, " ": 0x20, "PageUp": 0x21, "PageDown": 0x22,
    "End": 0x23, "Home": 0x24, "ArrowLeft": 0x25, "ArrowUp": 0x26,
    "ArrowRight": 0x27, "ArrowDown": 0x28, "PrintScreen": 0x2C,
    "Insert": 0x2D, "Delete": 0x2E,
    "0": 0x30, "1": 0x31, "2": 0x32, "3": 0x33, "4": 0x34,
    "5": 0x35, "6": 0x36, "7": 0x37, "8": 0x38, "9": 0x39,
    "a": 0x41, "b": 0x42, "c": 0x43, "d": 0x44, "e": 0x45,
    "f": 0x46, "g": 0x47, "h": 0x48, "i": 0x49, "j": 0x4A,
    "k": 0x4B, "l": 0x4C, "m": 0x4D, "n": 0x4E, "o": 0x4F,
    "p": 0x50, "q": 0x51, "r": 0x52, "s": 0x53, "t": 0x54,
    "u": 0x55, "v": 0x56, "w": 0x57, "x": 0x58, "y": 0x59, "z": 0x5A,
    "Meta": 0x5B, "F1": 0x70, "F2": 0x71, "F3": 0x72, "F4": 0x73,
    "F5": 0x74, "F6": 0x75, "F7": 0x76, "F8": 0x77, "F9": 0x78,
    "F10": 0x79, "F11": 0x7A, "F12": 0x7B,
    "NumLock": 0x90, "ScrollLock": 0x91,
    ";": 0xBA, "=": 0xBB, ",": 0xBC, "-": 0xBD, ".": 0xBE,
    "/": 0xBF, "`": 0xC0, "[": 0xDB, "\\": 0xDC, "]": 0xDD, "'": 0xDE,
}


def _key_to_virtual_keycode(key: str, code: str) -> int | None:
    """将 JS key/code 映射为 Windows Virtual Key Code。"""
    if key in _VK_MAP:
        return _VK_MAP[key]
    # 大写字母
    if len(key) == 1 and key.isalpha():
        return ord(key.upper())
    return None


class ScreencastSession:
    """管理单个 WebSocket 连接的 Screencast 会话。"""

    def __init__(self, provider: str, websocket: WebSocket) -> None:
        self.provider = provider
        self.ws = websocket
        self._cdp_session: Any = None
        self._running = False
        self._frame_count = 0
        self._fps = 0.0
        self._last_fps_time = time.time()
        self._last_fps_count = 0
        self._frame_queue: queue.Queue[tuple[bytes, int] | None] = queue.Queue()

    async def start(self) -> None:
        """启动 Screencast 帧流。"""
        inst = BrowserService.get_instance(self.provider)
        if inst is None or inst.state != BrowserState.RUNNING or inst.page is None:
            await self.ws.send_json({"type": "error", "message": "浏览器未运行"})
            return

        self._running = True
        self._last_session_state = None

        try:
            # 在 Playwright 线程中设置 CDP Screencast
            loop = asyncio.get_event_loop()
            await loop.run_in_executor(None, self._setup_screencast_sync, inst)

            logger.info("Screencast 已启动: provider=%s", self.provider)

            # 主循环：发送帧 + 接收输入
            while self._running:
                # 从队列取帧并发送
                self._drain_frame_queue()

                # 检查会话守卫状态并通知前端
                await self._check_session_guard(inst)

                # 接收 WebSocket 输入事件
                try:
                    data = await asyncio.wait_for(self.ws.receive_json(), timeout=0.05)
                    await self._handle_input(data)
                except asyncio.TimeoutError:
                    continue
                except WebSocketDisconnect:
                    break
                except Exception as exc:
                    logger.debug("WebSocket 接收异常: %s", exc)
                    break

        except Exception as exc:
            logger.exception("Screencast 启动失败: %s", exc)
            try:
                await self.ws.send_json({"type": "error", "message": str(exc)})
            except Exception:
                pass
        finally:
            await self.stop()

    def _setup_screencast_sync(self, inst: Any) -> None:
        """在 Playwright 线程中设置 CDP Screencast（同步等待）。"""
        async def _setup() -> None:
            self._cdp_session = await inst.page.context.new_cdp_session(inst.page)
            self._cdp_session.on("Page.screencastFrame", self._on_frame_sync)
            await self._cdp_session.send("Page.startScreencast", {
                "format": SCREENCAST_FORMAT,
                "quality": SCREENCAST_QUALITY,
                "maxWidth": SCREENCAST_MAX_WIDTH,
                "maxHeight": SCREENCAST_MAX_HEIGHT,
                "everyNthFrame": SCREENCAST_EVERY_NTH_FRAME,
            })

        _pw_loop.submit(_setup())

    def _on_frame_sync(self, event: dict) -> None:
        """帧回调 — 在 Playwright 线程中执行，将帧数据放入队列。"""
        if not self._running:
            return
        try:
            frame_data = base64.b64decode(event["data"])
            session_id = event["sessionId"]
            self._frame_queue.put((frame_data, session_id))
        except Exception as exc:
            logger.debug("帧解码失败: %s", exc)
            self._running = False

    def _drain_frame_queue(self) -> None:
        """从队列中取出所有帧，通过 WebSocket 发送，并确认帧。"""
        ack_session_ids: list[int] = []

        while not self._frame_queue.empty():
            item = self._frame_queue.get_nowait()
            if item is None:
                self._running = False
                return

            frame_data, session_id = item

            try:
                # WebSocket send_bytes 是同步的（在主事件循环中）
                asyncio.get_event_loop().create_task(self.ws.send_bytes(frame_data))
                ack_session_ids.append(session_id)
                self._frame_count += 1
            except Exception as exc:
                logger.debug("帧发送失败: %s", exc)
                self._running = False
                return

        # 在 Playwright 线程中确认所有帧
        if ack_session_ids and self._cdp_session:
            for sid in ack_session_ids:
                try:
                    _pw_loop.submit(self._ack_frame(sid))
                except Exception:
                    pass

            # 更新 FPS
            now = time.time()
            elapsed = now - self._last_fps_time
            if elapsed >= 2.0:
                self._fps = (self._frame_count - self._last_fps_count) / elapsed
                self._last_fps_time = now
                self._last_fps_count = self._frame_count

    async def _check_session_guard(self, inst: Any) -> None:
        """检查会话守卫状态变化并通知前端。"""
        if not inst.session_guard:
            return
        try:
            guard_status = inst.session_guard.get_status()
            current_state = guard_status.get("state")
            if current_state != self._last_session_state:
                self._last_session_state = current_state
                if current_state == "expired":
                    await self.ws.send_json({"type": "session_expired", "message": "登录态已失效"})
                elif current_state == "recovered":
                    await self.ws.send_json({"type": "session_recovered", "message": "登录态已恢复"})
                elif current_state == "failed":
                    await self.ws.send_json({"type": "session_failed", "message": "登录态恢复失败"})
        except Exception:
            pass

    async def _ack_frame(self, session_id: int) -> None:
        """确认帧已处理。"""
        if self._cdp_session:
            await self._cdp_session.send("Page.screencastFrameAck", {
                "sessionId": session_id,
            })

    async def stop(self) -> None:
        """停止 Screencast。"""
        self._running = False
        self._frame_queue.put(None)  # sentinel

        if self._cdp_session:
            try:
                loop = asyncio.get_event_loop()
                await loop.run_in_executor(None, self._stop_screencast_sync)
            except Exception:
                pass

        logger.info("Screencast 已停止: provider=%s, frames=%d", self.provider, self._frame_count)

    def _stop_screencast_sync(self) -> None:
        """在 Playwright 线程中停止 Screencast。"""
        async def _stop() -> None:
            if self._cdp_session:
                try:
                    await self._cdp_session.send("Page.stopScreencast")
                except Exception:
                    pass
                try:
                    await self._cdp_session.detach()
                except Exception:
                    pass
                self._cdp_session = None

        try:
            _pw_loop.submit(_stop())
        except Exception:
            pass

    async def _handle_input(self, data: dict) -> None:
        """转发前端输入事件到浏览器。"""
        if not self._cdp_session:
            return

        event_type = data.get("type", "")

        try:
            if event_type == "click":
                await self._submit_cdp(self._handle_click(data))
            elif event_type == "mousemove":
                await self._submit_cdp(self._handle_mouse_move(data))
            elif event_type == "mousedown":
                await self._submit_cdp(self._handle_mouse_down(data))
            elif event_type == "mouseup":
                await self._submit_cdp(self._handle_mouse_up(data))
            elif event_type == "wheel":
                await self._submit_cdp(self._handle_wheel(data))
            elif event_type == "keydown":
                await self._submit_cdp(self._handle_key_down(data))
            elif event_type == "keyup":
                await self._submit_cdp(self._handle_key_up(data))
            elif event_type == "type":
                await self._submit_cdp(self._handle_type(data))
            elif event_type == "scroll":
                await self._submit_cdp(self._handle_scroll(data))
            elif event_type == "paste":
                await self._submit_cdp(self._handle_paste(data))
        except Exception as exc:
            logger.debug("输入事件转发失败: %s", exc)

    async def _submit_cdp(self, coro: Any) -> None:
        """将 CDP 操作提交到 Playwright 线程执行。"""
        loop = asyncio.get_event_loop()
        await loop.run_in_executor(None, lambda: _pw_loop.submit(coro))

    # ---- CDP 输入事件（在 Playwright 线程中执行）----

    async def _handle_click(self, data: dict) -> None:
        x, y = float(data.get("x", 0)), float(data.get("y", 0))
        button = data.get("button", "left")
        click_count = data.get("clickCount", 1)
        await self._cdp_session.send("Input.dispatchMouseEvent", {
            "type": "mousePressed", "x": x, "y": y,
            "button": button, "clickCount": click_count,
        })
        await self._cdp_session.send("Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": x, "y": y,
            "button": button, "clickCount": click_count,
        })

    async def _handle_mouse_move(self, data: dict) -> None:
        x, y = float(data.get("x", 0)), float(data.get("y", 0))
        await self._cdp_session.send("Input.dispatchMouseEvent", {
            "type": "mouseMoved", "x": x, "y": y,
        })

    async def _handle_mouse_down(self, data: dict) -> None:
        x, y = float(data.get("x", 0)), float(data.get("y", 0))
        button = data.get("button", "left")
        await self._cdp_session.send("Input.dispatchMouseEvent", {
            "type": "mousePressed", "x": x, "y": y,
            "button": button, "clickCount": 1,
        })

    async def _handle_mouse_up(self, data: dict) -> None:
        x, y = float(data.get("x", 0)), float(data.get("y", 0))
        button = data.get("button", "left")
        await self._cdp_session.send("Input.dispatchMouseEvent", {
            "type": "mouseReleased", "x": x, "y": y,
            "button": button, "clickCount": 1,
        })

    async def _handle_wheel(self, data: dict) -> None:
        x, y = float(data.get("x", 0)), float(data.get("y", 0))
        delta_x = int(data.get("deltaX", 0))
        delta_y = int(data.get("deltaY", 0))
        await self._cdp_session.send("Input.dispatchMouseEvent", {
            "type": "mouseWheel", "x": x, "y": y,
            "deltaX": delta_x, "deltaY": delta_y,
        })

    async def _handle_key_down(self, data: dict) -> None:
        key = data.get("key", "")
        code = data.get("code", "")
        text = data.get("text", "")
        modifiers = _parse_modifiers(data.get("modifiers", []))
        params: dict[str, Any] = {
            "type": "keyDown", "key": key, "code": code, "modifiers": modifiers,
        }
        if text and len(key) == 1:
            params["text"] = text
        # Windows 需要 windowsVirtualKeyCode 才能正确处理特殊键
        vk = _key_to_virtual_keycode(key, code)
        if vk:
            params["windowsVirtualKeyCode"] = vk
        await self._cdp_session.send("Input.dispatchKeyEvent", params)

    async def _handle_key_up(self, data: dict) -> None:
        key = data.get("key", "")
        code = data.get("code", "")
        modifiers = _parse_modifiers(data.get("modifiers", []))
        params: dict[str, Any] = {
            "type": "keyUp", "key": key, "code": code, "modifiers": modifiers,
        }
        vk = _key_to_virtual_keycode(key, code)
        if vk:
            params["windowsVirtualKeyCode"] = vk
        await self._cdp_session.send("Input.dispatchKeyEvent", params)

    async def _handle_type(self, data: dict) -> None:
        text = data.get("text", "")
        for char in text:
            await self._cdp_session.send("Input.dispatchKeyEvent", {
                "type": "keyDown", "key": char,
                "code": f"Key{char.upper()}", "text": char,
            })
            await self._cdp_session.send("Input.dispatchKeyEvent", {
                "type": "keyUp", "key": char, "code": f"Key{char.upper()}",
            })

    async def _handle_scroll(self, data: dict) -> None:
        x, y = float(data.get("x", 0)), float(data.get("y", 0))
        delta_y = int(data.get("deltaY", 0))
        await self._cdp_session.send("Input.dispatchMouseEvent", {
            "type": "mouseWheel", "x": x, "y": y,
            "deltaX": 0, "deltaY": delta_y,
        })

    async def _handle_paste(self, data: dict) -> None:
        """处理前端粘贴事件：将剪贴板文本逐字符发送到远端浏览器。"""
        text = data.get("text", "")
        if not text:
            return
        # Use CDP Input.insertText for reliable text insertion
        await self._cdp_session.send("Input.insertText", {
            "text": text,
        })


def _parse_modifiers(modifiers: list | int) -> int:
    """解析修饰键。"""
    if isinstance(modifiers, int):
        return modifiers
    result = 0
    mod_map = {"alt": 1, "ctrl": 2, "meta": 4, "shift": 8}
    for m in modifiers:
        result |= mod_map.get(m.lower(), 0)
    return result
