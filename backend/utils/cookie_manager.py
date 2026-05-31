"""从浏览器 Profile 中提取 Cookie 并持久化，供后续 HTTP 采集使用。"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from typing import Any

from backend.config import PROFILE_DIR, STORAGE_DIR
from backend.utils.logger import get_logger

logger = get_logger(__name__)

# 持久化 Cookie 文件路径
COOKIE_STORE = STORAGE_DIR / "cookies"
COOKIE_STORE.mkdir(parents=True, exist_ok=True)


def _chrome_cookie_db(profile_dir: Path) -> Path | None:
    """定位 Chrome/Edge Profile 中的 Cookies SQLite 数据库。"""
    candidates = [
        profile_dir / "Default" / "Cookies",
        profile_dir / "Cookies",
        profile_dir / "Profile 1" / "Cookies",
    ]
    for c in candidates:
        if c.exists():
            return c
    return None


def extract_cookies_from_profile(
    profile_dir: Path = PROFILE_DIR,
    domain: str = ".codebuddy.cn",
) -> dict[str, str]:
    """从 Chrome Profile 的 Cookies SQLite 中提取指定域名的 Cookie。

    返回 {name: value} 字典。
    注意: Chrome 在 Windows 上使用 DPAPI 加密 Cookie 值，
    这里只提取未加密的 Cookie（如 session cookie 通常不加密）。
    """
    db_path = _chrome_cookie_db(profile_dir)
    if db_path is None:
        logger.warning("未找到 Chrome Cookie 数据库: %s", profile_dir)
        return {}

    # Chrome 锁定 Cookie 文件时，复制到临时文件读取
    tmp_fd, tmp_path = tempfile.mkstemp(suffix=".db")
    os.close(tmp_fd)
    try:
        shutil.copy2(str(db_path), tmp_path)
        # 同时复制 WAL/SHM 文件（如果存在）
        for ext in ("-wal", "-shm"):
            src = Path(str(db_path) + ext)
            if src.exists():
                shutil.copy2(str(src), tmp_path + ext)

        conn = sqlite3.connect(tmp_path)
        conn.row_factory = sqlite3.Row
        cursor = conn.cursor()

        # 查询指定域名的 Cookie（包括子域名匹配）
        cursor.execute(
            """
            SELECT name, value, host_key, encrypted_value
            FROM cookies
            WHERE host_key LIKE ?
            ORDER BY LENGTH(path) DESC
            """,
            (f"%{domain.lstrip('.')}",),
        )

        cookies: dict[str, str] = {}
        for row in cursor.fetchall():
            name = row["name"]
            value = row["value"]
            encrypted = row["encrypted_value"]

            # Chrome 在 Windows 上用 DPAPI 加密，value 为空时使用 encrypted_value
            # 这里只处理未加密的（value 非空）
            if value:
                cookies[name] = value
            elif encrypted and len(encrypted) > 0:
                # 尝试解密（Windows DPAPI）
                decrypted = _decrypt_windows_dpapi(encrypted)
                if decrypted:
                    cookies[name] = decrypted

        conn.close()
        logger.info("从 Profile 提取到 %d 个 Cookie (domain=%s)", len(cookies), domain)
        return cookies

    except Exception as exc:
        logger.warning("提取 Cookie 失败: %s", exc)
        return {}
    finally:
        # 清理临时文件
        for ext in ("", "-wal", "-shm"):
            try:
                os.unlink(tmp_path + ext)
            except OSError:
                pass


def _decrypt_windows_dpapi(encrypted_value: bytes) -> str | None:
    """尝试使用 Windows DPAPI 解密 Chrome Cookie 值。"""
    try:
        # Chrome v80+ 使用 AES-GCM，前缀为 b'v10' 或 b'v20'
        if encrypted_value[:3] in (b"v10", b"v20"):
            return _decrypt_chrome_v80(encrypted_value)

        # 旧版 Chrome 使用 DPAPI 直接加密
        import ctypes
        import ctypes.wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [
                ("cbData", ctypes.wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char)),
            ]

        blob_in = DATA_BLOB(len(encrypted_value), ctypes.create_string_buffer(encrypted_value, len(encrypted_value)))
        blob_out = DATA_BLOB()

        if ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        ):
            result = ctypes.string_at(blob_out.pbData, blob_out.cbData).decode("utf-8", errors="replace")
            ctypes.windll.kernel32.LocalFree(blob_out.pbData)
            return result
    except Exception as exc:
        logger.debug("DPAPI 解密失败: %s", exc)
    return None


def _decrypt_chrome_v80(encrypted_value: bytes) -> str | None:
    """解密 Chrome v80+ 的 AES-GCM 加密 Cookie（需要 Local State 中的密钥）。"""
    try:
        # 从 Chrome Local State 获取密钥
        local_state_path = PROFILE_DIR.parent / "Local State"
        if not local_state_path.exists():
            # 也尝试在 profile_dir 本身查找
            local_state_path = PROFILE_DIR / "Local State"
        if not local_state_path.exists():
            logger.debug("未找到 Chrome Local State 文件，无法解密 v80+ Cookie")
            return None

        import base64
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM

        local_state = json.loads(local_state_path.read_text(encoding="utf-8"))
        encrypted_key_b64 = local_state.get("os_crypt", {}).get("encrypted_key", "")
        if not encrypted_key_b64:
            return None

        encrypted_key = base64.b64decode(encrypted_key_b64)
        # 去掉 "DPAPI" 前缀 (5 bytes)
        encrypted_key = encrypted_key[5:]

        # 用 DPAPI 解密 AES 密钥
        import ctypes
        import ctypes.wintypes

        class DATA_BLOB(ctypes.Structure):
            _fields_ = [
                ("cbData", ctypes.wintypes.DWORD),
                ("pbData", ctypes.POINTER(ctypes.c_char)),
            ]

        blob_in = DATA_BLOB(len(encrypted_key), ctypes.create_string_buffer(encrypted_key, len(encrypted_key)))
        blob_out = DATA_BLOB()

        if not ctypes.windll.crypt32.CryptUnprotectData(
            ctypes.byref(blob_in), None, None, None, None, 0, ctypes.byref(blob_out)
        ):
            return None

        aes_key = ctypes.string_at(blob_out.pbData, blob_out.cbData)
        ctypes.windll.kernel32.LocalFree(blob_out.pbData)

        # 解密 Cookie: v10/v20 前缀(3) + nonce(12) + ciphertext
        nonce = encrypted_value[3:15]
        ciphertext = encrypted_value[15:]

        aesgcm = AESGCM(aes_key)
        decrypted = aesgcm.decrypt(nonce, ciphertext, None)
        return decrypted.decode("utf-8", errors="replace")

    except ImportError:
        logger.debug("cryptography 库未安装，无法解密 v80+ Cookie。请运行: pip install cryptography")
        return None
    except Exception as exc:
        logger.debug("Chrome v80+ Cookie 解密失败: %s", exc)
        return None


def save_cookies(provider: str, cookies: dict[str, str]) -> Path:
    """将 Cookie 持久化到 JSON 文件。"""
    cookie_file = COOKIE_STORE / f"{provider}_cookies.json"
    cookie_file.write_text(json.dumps(cookies, ensure_ascii=False, indent=2), encoding="utf-8")
    logger.info("Cookie 已保存: %s (%d 个)", cookie_file, len(cookies))
    return cookie_file


def load_cookies(provider: str) -> dict[str, str]:
    """从 JSON 文件加载 Cookie。"""
    cookie_file = COOKIE_STORE / f"{provider}_cookies.json"
    if not cookie_file.exists():
        return {}
    try:
        return json.loads(cookie_file.read_text(encoding="utf-8"))
    except Exception:
        return {}


def has_valid_cookies(provider: str) -> bool:
    """检查是否存在已保存的 Cookie。"""
    cookies = load_cookies(provider)
    return len(cookies) > 0


def clear_cookies(provider: str) -> None:
    """清除已保存的 Cookie。"""
    cookie_file = COOKIE_STORE / f"{provider}_cookies.json"
    if cookie_file.exists():
        cookie_file.unlink()
        logger.info("已清除 Cookie: %s", cookie_file)
