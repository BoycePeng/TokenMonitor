CREATE TABLE IF NOT EXISTS enterprise_snapshot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    -- 企业信息
    enterprise_name TEXT,
    enterprise_type TEXT,
    enterprise_created_at TEXT,

    -- 许可证/席位
    seat_size INTEGER,
    seat_used INTEGER,
    plugin_enabled_num INTEGER,
    license_expire_at TEXT,

    -- License 用量
    total_license INTEGER,
    used_license INTEGER,
    remaining_license INTEGER,
    license_expiration_date TEXT,

    -- 月度配额
    total_quota REAL,
    used_quota REAL,
    remaining_quota REAL,
    quota_reset_time TEXT,
    quota_per_license REAL,

    -- 加速包
    boost_total REAL,
    boost_used REAL,
    boost_remaining REAL,

    -- 计费周期
    cycle_start_time TEXT,
    cycle_end_time TEXT,
    limit_cycle_start TEXT,
    limit_cycle_end TEXT,
    renew_flag INTEGER,

    captured_at TEXT,

    raw_json TEXT
);

CREATE TABLE IF NOT EXISTS member_usage_snapshot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    enterprise_snapshot_id INTEGER,

    member_name TEXT,
    member_email TEXT,

    used_credits REAL,
    limit_credits REAL,
    remain_credits REAL,

    captured_at TEXT,

    raw_json TEXT,

    FOREIGN KEY (enterprise_snapshot_id)
        REFERENCES enterprise_snapshot(id)
);

CREATE TABLE IF NOT EXISTS capture_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    platform TEXT,
    status TEXT,
    message TEXT,

    captured_at TEXT
);

CREATE TABLE IF NOT EXISTS discovered_endpoint (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    platform TEXT,
    url TEXT,
    status_code INTEGER,
    score REAL,

    matched_fields TEXT,
    sample_json TEXT,

    is_confirmed INTEGER DEFAULT 0,
    endpoint_type TEXT,

    discovered_at TEXT
);

CREATE TABLE IF NOT EXISTS glm_snapshot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    -- 账号标识
    account_id TEXT NOT NULL,
    account_label TEXT,

    -- 配额信息
    token_usage_percentage REAL,
    token_current_usage REAL,
    token_total_limit REAL,
    token_usage_reset_at TEXT,
    weekly_usage_percentage REAL,
    weekly_usage_reset_at TEXT,
    mcp_usage_percentage REAL,
    mcp_current_usage REAL,
    mcp_total_limit REAL,
    mcp_usage_reset_at TEXT,
    mcp_usage_details TEXT,

    -- 模型用量（近24h）
    model_usage_json TEXT,

    -- 工具用量（近24h）
    tool_usage_json TEXT,

    -- 原始数据
    raw_json TEXT,

    captured_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_glm_snapshot_account
    ON glm_snapshot(account_id, captured_at DESC);

-- 阿里云百炼快照
CREATE TABLE IF NOT EXISTS bailian_snapshot (
    id INTEGER PRIMARY KEY AUTOINCREMENT,

    -- 座位订阅（GetSeatSubscriptionSummary）
    remaining_days TEXT,
    seat_assigned INTEGER,
    seat_total INTEGER,
    spec_type TEXT,
    total_quota REAL,
    remaining_quota REAL,
    used_quota REAL,
    equity_type TEXT,
    equity_code TEXT,
    next_flush_time TEXT,
    subscription_start TEXT,
    subscription_end TEXT,
    product_code TEXT,

    -- Token Plan 主订阅（GetSubscriptionSummary, sfm_tokenplanteams_dp_cn）
    token_total_value REAL,
    token_surplus_value REAL,
    token_used_value REAL,
    token_total_count INTEGER,
    token_nearest_expire TEXT,
    token_product_code TEXT,

    -- Token Plan 附加包（GetSubscriptionSummary, sfm_tokenplanteamsaddon_dp_cn）
    addon_total_value REAL,
    addon_surplus_value REAL,
    addon_total_count INTEGER,
    addon_product_code TEXT,

    -- 自动续费
    auto_renewal INTEGER,
    renewal_period INTEGER,
    renewal_period_unit TEXT,

    -- Coding Plan 实例信息（queryCodingPlanInstanceInfoV2）
    instance_name TEXT,
    instance_type TEXT,
    instance_status TEXT,
    remaining_days_cp TEXT,
    charge_type TEXT,
    charge_amount REAL,
    auto_renew_flag TEXT,
    instance_start_time TEXT,
    instance_end_time TEXT,
    cp_instance_id TEXT,
    per_5h_used REAL,
    per_5h_total REAL,
    per_week_used REAL,
    per_week_total REAL,
    per_month_used REAL,
    per_month_total REAL,
    per_5h_pct REAL,
    per_week_pct REAL,
    per_month_pct REAL,
    per_5h_next_refresh TEXT,
    per_week_next_refresh TEXT,
    per_month_next_refresh TEXT,

    -- 原始数据
    raw_json TEXT,

    captured_at TEXT NOT NULL
);

CREATE INDEX IF NOT EXISTS idx_bailian_snapshot_captured
    ON bailian_snapshot(captured_at DESC);

-- enterprise_snapshot 索引
CREATE INDEX IF NOT EXISTS idx_enterprise_snapshot_captured
    ON enterprise_snapshot(captured_at DESC);

-- member_usage_snapshot 索引
CREATE INDEX IF NOT EXISTS idx_member_snapshot_enterprise
    ON member_usage_snapshot(enterprise_snapshot_id);

-- capture_log 索引
CREATE INDEX IF NOT EXISTS idx_capture_log_captured
    ON capture_log(captured_at DESC);
