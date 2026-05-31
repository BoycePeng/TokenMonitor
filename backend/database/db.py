from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Any

from backend.config import DB_PATH, PLATFORM_ALIYUN_BAILIAN, PLATFORM_CODEBUDDY_ENTERPRISE, PLATFORM_GLM_CODING_PLAN, ensure_directories
from backend.status import CaptureStatus
from backend.utils.time_utils import bj_now_iso

SCHEMA_PATH = Path(__file__).with_name("schema.sql")


def get_connection(db_path: Path = DB_PATH) -> sqlite3.Connection:
    ensure_directories()
    conn = sqlite3.connect(db_path)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    return conn


def init_db(db_path: Path = DB_PATH) -> None:
    with get_connection(db_path) as conn:
        conn.executescript(SCHEMA_PATH.read_text(encoding="utf-8"))
    # 迁移已有表，添加新增列
    _migrate_bailian_schema()
    _migrate_glm_schema()


def save_capture_log(platform: str, status: str, message: str) -> None:
    with get_connection() as conn:
        conn.execute(
            "INSERT INTO capture_log (platform, status, message, captured_at) VALUES (?, ?, ?, ?)",
            (platform, status, message, bj_now_iso()),
        )


def save_snapshot(snapshot: dict[str, Any]) -> int:
    captured_at = bj_now_iso()
    raw_json = json.dumps(snapshot.get("raw_json", {}), ensure_ascii=False)
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO enterprise_snapshot (
                enterprise_name, enterprise_type, enterprise_created_at,
                seat_size, seat_used, plugin_enabled_num, license_expire_at,
                total_license, used_license, remaining_license, license_expiration_date,
                total_quota, used_quota, remaining_quota, quota_reset_time, quota_per_license,
                boost_total, boost_used, boost_remaining,
                cycle_start_time, cycle_end_time, limit_cycle_start, limit_cycle_end, renew_flag,
                captured_at, raw_json
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot.get("enterprise_name"),
                snapshot.get("enterprise_type"),
                snapshot.get("enterprise_created_at"),
                snapshot.get("seat_size"),
                snapshot.get("seat_used"),
                snapshot.get("plugin_enabled_num"),
                snapshot.get("license_expire_at"),
                snapshot.get("total_license"),
                snapshot.get("used_license"),
                snapshot.get("remaining_license"),
                snapshot.get("license_expiration_date"),
                snapshot.get("total_quota"),
                snapshot.get("used_quota"),
                snapshot.get("remaining_quota"),
                snapshot.get("quota_reset_time"),
                snapshot.get("quota_per_license"),
                snapshot.get("boost_total"),
                snapshot.get("boost_used"),
                snapshot.get("boost_remaining"),
                snapshot.get("cycle_start_time"),
                snapshot.get("cycle_end_time"),
                snapshot.get("limit_cycle_start"),
                snapshot.get("limit_cycle_end"),
                int(bool(snapshot.get("renew_flag"))) if snapshot.get("renew_flag") is not None else None,
                captured_at,
                raw_json,
            ),
        )
        enterprise_snapshot_id = int(cursor.lastrowid)
        for member in snapshot.get("members", []):
            conn.execute(
                """
                INSERT INTO member_usage_snapshot (
                    enterprise_snapshot_id, member_name, member_email,
                    used_credits, limit_credits, remain_credits,
                    captured_at, raw_json
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    enterprise_snapshot_id,
                    member.get("member_name"),
                    member.get("member_email"),
                    member.get("used_credits"),
                    member.get("limit_credits"),
                    member.get("remain_credits"),
                    captured_at,
                    json.dumps(member, ensure_ascii=False),
                ),
            )
        return enterprise_snapshot_id


def save_discovered_endpoint(candidate: dict[str, Any], platform: str = PLATFORM_CODEBUDDY_ENTERPRISE) -> None:
    with get_connection() as conn:
        conn.execute(
            """
            INSERT INTO discovered_endpoint (
                platform, url, status_code, score, matched_fields,
                sample_json, is_confirmed, endpoint_type, discovered_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                platform,
                candidate.get("url"),
                candidate.get("status"),
                candidate.get("score"),
                json.dumps(candidate.get("hits", []), ensure_ascii=False),
                json.dumps(candidate.get("sample", {}), ensure_ascii=False),
                0,
                None,
                bj_now_iso(),
            ),
        )


# 索引: enterprise_snapshot(id) 主键，ORDER BY id DESC
def get_latest_snapshot() -> dict[str, Any] | None:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM enterprise_snapshot ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


# 索引: enterprise_snapshot(id) 主键，ORDER BY id DESC LIMIT/OFFSET
def get_snapshot_history(limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, enterprise_name, seat_size, seat_used,
                   total_quota, used_quota, remaining_quota,
                   boost_total, boost_used, boost_remaining,
                   cycle_start_time, cycle_end_time, captured_at
            FROM enterprise_snapshot
            ORDER BY id DESC LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()
    return [dict(r) for r in rows]


def get_snapshot_count() -> int:
    with get_connection() as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM enterprise_snapshot").fetchone()
    return int(row["cnt"]) if row else 0


# 索引: member_usage_snapshot(enterprise_snapshot_id) 用于按快照 ID 查询成员
def get_members_by_snapshot(snapshot_id: int) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, member_name, member_email,
                   used_credits, limit_credits, remain_credits, captured_at
            FROM member_usage_snapshot
            WHERE enterprise_snapshot_id = ?
            ORDER BY used_credits DESC
            """,
            (snapshot_id,),
        ).fetchall()
    return [dict(r) for r in rows]


def get_latest_members() -> list[dict[str, Any]]:
    with get_connection() as conn:
        row = conn.execute(
            "SELECT id FROM enterprise_snapshot ORDER BY id DESC LIMIT 1"
        ).fetchone()
    if not row:
        return []
    return get_members_by_snapshot(int(row["id"]))


# 索引: capture_log(id) 主键，ORDER BY id DESC
def get_capture_logs(limit: int = 50) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, platform, status, message, captured_at
            FROM capture_log
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# 索引: enterprise_snapshot(id) 主键，ORDER BY id DESC；glm_snapshot(id) 主键；bailian_snapshot(id) 主键
def get_recent_snapshots(limit: int = 20) -> list[dict[str, Any]]:
    """获取所有平台最近的快照摘要，按时间倒序合并返回。

    每条记录包含: id, platform, summary, captured_at
    """
    rows: list[dict[str, Any]] = []

    with get_connection() as conn:
        # CodeBuddy 快照
        cb_rows = conn.execute(
            """
            SELECT id, enterprise_name, used_quota, total_quota,
                   boost_used, boost_total, captured_at
            FROM enterprise_snapshot
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        for r in cb_rows:
            d = dict(r)
            used = d.get("used_quota")
            total = d.get("total_quota")
            pct = f"{(used / total * 100):.1f}%" if used is not None and total and total > 0 else "--"
            boost_used = d.get("boost_used")
            boost_total = d.get("boost_total")
            boost_pct = f"{(boost_used / boost_total * 100):.1f}%" if boost_used is not None and boost_total and boost_total > 0 else "--"
            rows.append({
                "id": d["id"],
                "platform": "CodeBuddy",
                "summary": f"配额 {pct}" + (f" | 加速包 {boost_pct}" if boost_pct != "--" else ""),
                "captured_at": d["captured_at"],
            })

        # GLM 快照
        glm_rows = conn.execute(
            """
            SELECT id, account_label, token_usage_percentage,
                   weekly_usage_percentage, mcp_usage_percentage, captured_at
            FROM glm_snapshot
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        for r in glm_rows:
            d = dict(r)
            parts = []
            tp = d.get("token_usage_percentage")
            if tp is not None:
                parts.append(f"5h {tp:.1f}%")
            wp = d.get("weekly_usage_percentage")
            if wp is not None:
                parts.append(f"周 {wp:.1f}%")
            mp = d.get("mcp_usage_percentage")
            if mp is not None:
                parts.append(f"MCP {mp:.1f}%")
            label = d.get("account_label") or ""
            rows.append({
                "id": d["id"],
                "platform": "GLM",
                "summary": (label + ": " if label else "") + (" | ".join(parts) if parts else "无数据"),
                "captured_at": d["captured_at"],
            })

        # 百炼快照
        bl_rows = conn.execute(
            """
            SELECT id, remaining_days, total_quota, remaining_quota,
                   token_total_value, token_surplus_value,
                   per_5h_pct, per_week_pct, per_month_pct, captured_at
            FROM bailian_snapshot
            ORDER BY id DESC LIMIT ?
            """,
            (limit,),
        ).fetchall()
        for r in bl_rows:
            d = dict(r)
            parts = []
            p5 = d.get("per_5h_pct")
            if p5 is not None:
                parts.append(f"5h {p5:.1f}%")
            pw = d.get("per_week_pct")
            if pw is not None:
                parts.append(f"周 {pw:.1f}%")
            pm = d.get("per_month_pct")
            if pm is not None:
                parts.append(f"月 {pm:.1f}%")
            tp_val = d.get("token_total_value")
            if tp_val is not None and tp_val > 0:
                ts = d.get("token_surplus_value", 0)
                parts.append(f"Token {ts:.0f}/{tp_val:.0f}")
            rd = d.get("remaining_days")
            if rd is not None:
                parts.append(f"剩余{rd}天")
            rows.append({
                "id": d["id"],
                "platform": "百炼",
                "summary": " | ".join(parts) if parts else "无数据",
                "captured_at": d["captured_at"],
            })

    # 按时间倒序排列
    rows.sort(key=lambda x: x.get("captured_at") or "", reverse=True)
    return rows[:limit]


# 索引: enterprise_snapshot(id) 主键，ORDER BY id ASC
def get_quota_trend(limit: int = 100) -> list[dict[str, Any]]:
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT captured_at, used_quota, remaining_quota, total_quota,
                   boost_used, boost_remaining, boost_total
            FROM enterprise_snapshot
            ORDER BY id ASC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ==================== GLM Snapshot ====================


def save_glm_snapshot(snapshot: dict[str, Any]) -> int:
    """保存 GLM Coding Plan 快照。"""
    captured_at = bj_now_iso()
    with get_connection() as conn:
        cursor = conn.execute(
            """
            INSERT INTO glm_snapshot (
                account_id, account_label,
                token_usage_percentage, token_current_usage, token_total_limit,
                token_usage_reset_at,
                weekly_usage_percentage, weekly_usage_reset_at,
                mcp_usage_percentage, mcp_current_usage, mcp_total_limit,
                mcp_usage_reset_at,
                mcp_usage_details,
                model_usage_json, tool_usage_json,
                raw_json, captured_at
            ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
            """,
            (
                snapshot.get("account_id", "unknown"),
                snapshot.get("account_label"),
                snapshot.get("token_usage_percentage"),
                snapshot.get("token_current_usage"),
                snapshot.get("token_total_limit"),
                snapshot.get("token_usage_reset_at"),
                snapshot.get("weekly_usage_percentage"),
                snapshot.get("weekly_usage_reset_at"),
                snapshot.get("mcp_usage_percentage"),
                snapshot.get("mcp_current_usage"),
                snapshot.get("mcp_total_limit"),
                snapshot.get("mcp_usage_reset_at"),
                snapshot.get("mcp_usage_details"),
                snapshot.get("model_usage_json"),
                snapshot.get("tool_usage_json"),
                json.dumps(snapshot.get("raw_json", {}), ensure_ascii=False),
                captured_at,
            ),
        )
        return int(cursor.lastrowid)


def save_glm_snapshots_batch(results: list[dict[str, Any]]) -> list[int]:
    """批量保存 GLM 采集结果（多账号并发采集后一次性入库）。"""
    ids = []
    for r in results:
        if r.get("status") != CaptureStatus.SUCCESS if hasattr(r.get("status"), "value") else r.get("status") != "SUCCESS":
            continue
        data = r.get("data")
        if data is None:
            continue
        # 补充账号信息
        data["account_id"] = r.get("account_id", data.get("account_id", "unknown"))
        data["account_label"] = r.get("account_label", data.get("account_label"))
        snapshot_id = save_glm_snapshot(data)
        ids.append(snapshot_id)
    return ids


# 索引: idx_glm_snapshot_account(account_id, captured_at DESC) 用于按账号分组取最新
def get_latest_glm_snapshots() -> list[dict[str, Any]]:
    """获取每个账号的最新快照。"""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT gs.*
            FROM glm_snapshot gs
            INNER JOIN (
                SELECT account_id, MAX(id) as max_id
                FROM glm_snapshot
                GROUP BY account_id
            ) latest ON gs.id = latest.max_id
            ORDER BY gs.account_id
            """
        ).fetchall()
    return [dict(r) for r in rows]


# 索引: idx_glm_snapshot_account(account_id, captured_at DESC) 用于按账号筛选+分页
def get_glm_snapshot_history(
    account_id: str | None = None,
    limit: int = 50,
    offset: int = 0,
) -> list[dict[str, Any]]:
    """获取 GLM 快照历史。"""
    with get_connection() as conn:
        if account_id:
            rows = conn.execute(
                """
                SELECT id, account_id, account_label,
                       token_usage_percentage, token_current_usage, token_total_limit,
                       weekly_usage_percentage,
                       mcp_usage_percentage, mcp_current_usage, mcp_total_limit,
                       captured_at
                FROM glm_snapshot
                WHERE account_id = ?
                ORDER BY id DESC LIMIT ? OFFSET ?
                """,
                (account_id, limit, offset),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT id, account_id, account_label,
                       token_usage_percentage, token_current_usage, token_total_limit,
                       weekly_usage_percentage,
                       mcp_usage_percentage, mcp_current_usage, mcp_total_limit,
                       captured_at
                FROM glm_snapshot
                ORDER BY id DESC LIMIT ? OFFSET ?
                """,
                (limit, offset),
            ).fetchall()
    return [dict(r) for r in rows]


# 索引: idx_glm_snapshot_account(account_id, captured_at DESC) 用于按账号筛选计数
def get_glm_snapshot_count(account_id: str | None = None) -> int:
    """获取 GLM 快照总数。"""
    with get_connection() as conn:
        if account_id:
            row = conn.execute(
                "SELECT COUNT(*) AS cnt FROM glm_snapshot WHERE account_id = ?",
                (account_id,),
            ).fetchone()
        else:
            row = conn.execute("SELECT COUNT(*) AS cnt FROM glm_snapshot").fetchone()
    return int(row["cnt"]) if row else 0


# 索引: idx_glm_snapshot_account(account_id, captured_at DESC) 用于按账号筛选趋势
def get_glm_quota_trend(account_id: str | None = None, limit: int = 100) -> list[dict[str, Any]]:
    """获取 GLM 配额趋势。"""
    with get_connection() as conn:
        if account_id:
            rows = conn.execute(
                """
                SELECT captured_at, account_id, account_label,
                       token_usage_percentage, mcp_usage_percentage
                FROM glm_snapshot
                WHERE account_id = ?
                ORDER BY id ASC LIMIT ?
                """,
                (account_id, limit),
            ).fetchall()
        else:
            rows = conn.execute(
                """
                SELECT captured_at, account_id, account_label,
                       token_usage_percentage, mcp_usage_percentage
                FROM glm_snapshot
                ORDER BY id ASC LIMIT ?
                """,
                (limit,),
            ).fetchall()
    return [dict(r) for r in rows]


# ==================== Bailian Snapshot ====================


# Coding Plan 新增列（用于迁移）
_BAILIAN_CP_COLUMNS = [
    ("instance_name", "TEXT"),
    ("instance_type", "TEXT"),
    ("instance_status", "TEXT"),
    ("remaining_days_cp", "TEXT"),
    ("charge_type", "TEXT"),
    ("charge_amount", "REAL"),
    ("auto_renew_flag", "TEXT"),
    ("instance_start_time", "TEXT"),
    ("instance_end_time", "TEXT"),
    ("cp_instance_id", "TEXT"),
    ("per_5h_used", "REAL"),
    ("per_5h_total", "REAL"),
    ("per_week_used", "REAL"),
    ("per_week_total", "REAL"),
    ("per_month_used", "REAL"),
    ("per_month_total", "REAL"),
    ("per_5h_pct", "REAL"),
    ("per_week_pct", "REAL"),
    ("per_month_pct", "REAL"),
    ("per_5h_next_refresh", "TEXT"),
    ("per_week_next_refresh", "TEXT"),
    ("per_month_next_refresh", "TEXT"),
]


def _migrate_bailian_schema() -> None:
    """为已有的 bailian_snapshot 表添加 Coding Plan 列。"""
    with get_connection() as conn:
        # 获取现有列
        existing = set(
            r[1] for r in conn.execute("PRAGMA table_info(bailian_snapshot)").fetchall()
        )
        for col_name, col_type in _BAILIAN_CP_COLUMNS:
            if col_name not in existing:
                conn.execute(f"ALTER TABLE bailian_snapshot ADD COLUMN {_validate_col_name(col_name)} {_validate_col_type(col_type)}")


# GLM 新增列（用于迁移）
_GLM_NEW_COLUMNS = [
    ("token_usage_reset_at", "TEXT"),
    ("weekly_usage_percentage", "REAL"),
    ("weekly_usage_reset_at", "TEXT"),
    ("mcp_usage_reset_at", "TEXT"),
]

# 允许在 SQL DDL/DML 中通过 f-string 插入的列名白名单
_ALLOWED_COL_NAMES: set[str] = {
    c[0] for c in _BAILIAN_CP_COLUMNS
} | {
    c[0] for c in _GLM_NEW_COLUMNS
} | {
    "remaining_days", "seat_assigned", "seat_total", "spec_type",
    "total_quota", "remaining_quota", "used_quota",
    "equity_type", "equity_code", "next_flush_time",
    "subscription_start", "subscription_end", "product_code",
    "token_total_value", "token_surplus_value", "token_used_value",
    "token_total_count", "token_nearest_expire", "token_product_code",
    "addon_total_value", "addon_surplus_value", "addon_total_count", "addon_product_code",
    "auto_renewal", "renewal_period", "renewal_period_unit",
    "raw_json", "captured_at",
}

_ALLOWED_COL_TYPES: set[str] = {"TEXT", "REAL", "INTEGER", "BLOB"}


def _validate_col_name(name: str) -> str:
    """校验列名是否在白名单中，防止 SQL 注入。"""
    if name not in _ALLOWED_COL_NAMES:
        raise ValueError(f"不允许的列名: {name!r}")
    return name


def _validate_col_type(col_type: str) -> str:
    """校验列类型是否合法。"""
    if col_type not in _ALLOWED_COL_TYPES:
        raise ValueError(f"不允许的列类型: {col_type!r}")
    return col_type


def _migrate_glm_schema() -> None:
    """为已有的 glm_snapshot 表添加新列。"""
    with get_connection() as conn:
        existing = set(
            r[1] for r in conn.execute("PRAGMA table_info(glm_snapshot)").fetchall()
        )
        for col_name, col_type in _GLM_NEW_COLUMNS:
            if col_name not in existing:
                conn.execute(f"ALTER TABLE glm_snapshot ADD COLUMN {_validate_col_name(col_name)} {_validate_col_type(col_type)}")


def save_bailian_snapshot(snapshot: dict[str, Any]) -> int:
    """保存阿里云百炼快照。"""
    captured_at = bj_now_iso()
    # --- 原始字段 (26) ---
    cols = [
        "remaining_days", "seat_assigned", "seat_total", "spec_type",
        "total_quota", "remaining_quota", "used_quota",
        "equity_type", "equity_code", "next_flush_time",
        "subscription_start", "subscription_end", "product_code",
        "token_total_value", "token_surplus_value", "token_used_value",
        "token_total_count", "token_nearest_expire", "token_product_code",
        "addon_total_value", "addon_surplus_value", "addon_total_count", "addon_product_code",
        "auto_renewal", "renewal_period", "renewal_period_unit",
    ]
    # --- Coding Plan 字段 (22) ---
    cp_cols = [c[0] for c in _BAILIAN_CP_COLUMNS]
    # --- 尾部 (2) ---
    tail_cols = ["raw_json", "captured_at"]
    all_cols = cols + cp_cols + tail_cols

    vals: list[Any] = []
    for c in cols:
        if c == "auto_renewal":
            v = snapshot.get(c)
            vals.append(int(bool(v)) if v is not None else None)
        else:
            vals.append(snapshot.get(c))
    for c in cp_cols:
        vals.append(snapshot.get(c))
    # raw_json + captured_at
    vals.append(json.dumps(snapshot.get("raw_json", {}), ensure_ascii=False))
    vals.append(captured_at)

    placeholders = ", ".join(["?"] * len(all_cols))
    col_list = ", ".join(_validate_col_name(c) for c in all_cols)
    with get_connection() as conn:
        cursor = conn.execute(
            f"INSERT INTO bailian_snapshot ({col_list}) VALUES ({placeholders})",
            vals,
        )
        return int(cursor.lastrowid)


# 索引: bailian_snapshot(id) 主键，ORDER BY id DESC
def get_latest_bailian_snapshot() -> dict[str, Any] | None:
    """获取最新的百炼快照。"""
    with get_connection() as conn:
        row = conn.execute(
            "SELECT * FROM bailian_snapshot ORDER BY id DESC LIMIT 1"
        ).fetchone()
    return dict(row) if row else None


# 索引: idx_bailian_snapshot_captured(captured_at DESC) 用于分页查询
def get_bailian_snapshot_history(limit: int = 50, offset: int = 0) -> list[dict[str, Any]]:
    """获取百炼快照历史。"""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT id, remaining_days, seat_assigned, seat_total, spec_type,
                   total_quota, remaining_quota, used_quota,
                   token_total_value, token_surplus_value, token_used_value,
                   addon_total_value, addon_surplus_value,
                   instance_name, instance_status, remaining_days_cp,
                   per_5h_pct, per_week_pct, per_month_pct,
                   auto_renewal, renewal_period, renewal_period_unit,
                   subscription_end, next_flush_time, captured_at
            FROM bailian_snapshot
            ORDER BY id DESC LIMIT ? OFFSET ?
            """,
            (limit, offset),
        ).fetchall()
    return [dict(r) for r in rows]


def get_bailian_snapshot_count() -> int:
    """获取百炼快照总数。"""
    with get_connection() as conn:
        row = conn.execute("SELECT COUNT(*) AS cnt FROM bailian_snapshot").fetchone()
    return int(row["cnt"]) if row else 0


# 索引: idx_bailian_snapshot_captured(captured_at DESC) 用于按时间清理
def get_bailian_quota_trend(limit: int = 100) -> list[dict[str, Any]]:
    """获取百炼配额趋势。"""
    with get_connection() as conn:
        rows = conn.execute(
            """
            SELECT captured_at, total_quota, remaining_quota, used_quota,
                   token_total_value, token_surplus_value, token_used_value,
                   addon_total_value, addon_surplus_value
            FROM bailian_snapshot
            ORDER BY id ASC LIMIT ?
            """,
            (limit,),
        ).fetchall()
    return [dict(r) for r in rows]


# ==================== Data Cleanup ====================


# 索引: idx_enterprise_snapshot_captured(captured_at DESC), idx_bailian_snapshot_captured(captured_at DESC),
#        idx_capture_log_captured(captured_at DESC) 用于按时间清理旧数据
def cleanup_old_data(retention_days: int = 90) -> dict[str, int]:
    """清理超过 retention_days 天的采集快照和采集日志。

    只清理采集到的数据（snapshot 表 + capture_log 表），
    不影响登录数据、配置文件、Cookie 等。

    Returns:
        各表删除的行数。
    """
    from datetime import datetime, timedelta, timezone

    cutoff = (datetime.now(timezone.utc) - timedelta(days=retention_days)).isoformat()
    result: dict[str, int] = {}

    with get_connection() as conn:
        # 清理 enterprise_snapshot（CodeBuddy）
        cur = conn.execute(
            "DELETE FROM enterprise_snapshot WHERE captured_at < ?", (cutoff,)
        )
        result["enterprise_snapshot"] = cur.rowcount

        # 清理关联的 member_usage_snapshot（已无对应 enterprise_snapshot 的孤儿记录）
        cur = conn.execute(
            """DELETE FROM member_usage_snapshot
               WHERE enterprise_snapshot_id NOT IN (
                   SELECT id FROM enterprise_snapshot
               )"""
        )
        result["member_usage_snapshot"] = cur.rowcount

        # 清理 glm_snapshot
        cur = conn.execute(
            "DELETE FROM glm_snapshot WHERE captured_at < ?", (cutoff,)
        )
        result["glm_snapshot"] = cur.rowcount

        # 清理 bailian_snapshot
        cur = conn.execute(
            "DELETE FROM bailian_snapshot WHERE captured_at < ?", (cutoff,)
        )
        result["bailian_snapshot"] = cur.rowcount

        # 清理 capture_log
        cur = conn.execute(
            "DELETE FROM capture_log WHERE captured_at < ?", (cutoff,)
        )
        result["capture_log"] = cur.rowcount

    return result
