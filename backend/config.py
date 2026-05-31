from pathlib import Path

ROOT_DIR = Path(__file__).resolve().parent.parent
BACKEND_DIR = ROOT_DIR / "backend"
STORAGE_DIR = ROOT_DIR / "storage"
DATA_DIR = ROOT_DIR / "data"
DOCS_DIR = ROOT_DIR / "docs"

TARGET_URL = "https://www.codebuddy.cn/admin/usage/subscription"
PLATFORM_CODEBUDDY_ENTERPRISE = "codebuddy_enterprise"
PLATFORM_GLM_CODING_PLAN = "glm_coding_plan"
PLATFORM_ALIYUN_BAILIAN = "aliyun_bailian"

PROFILE_DIR = STORAGE_DIR / "profiles" / PLATFORM_CODEBUDDY_ENTERPRISE
GLM_PROFILE_DIR = STORAGE_DIR / "profiles" / PLATFORM_GLM_CODING_PLAN
BAILIAN_PROFILE_DIR = STORAGE_DIR / "profiles" / PLATFORM_ALIYUN_BAILIAN
RAW_DIR = STORAGE_DIR / "raw"
REPORT_DIR = STORAGE_DIR / "reports"
CONFIG_DIR = STORAGE_DIR / "configs"
DB_PATH = DATA_DIR / "tokenmonitor.db"

CODEBUDDY_CONFIG_TEMPLATE = CONFIG_DIR / "codebuddy_enterprise_config.template.json"
CODEBUDDY_CONFIG = CONFIG_DIR / "codebuddy_enterprise_config.json"
CODEBUDDY_CANDIDATES_REPORT = REPORT_DIR / "codebuddy_candidates.json"

GLM_CONFIG_TEMPLATE = CONFIG_DIR / "glm_coding_plan_config.template.json"
GLM_CONFIG = CONFIG_DIR / "glm_coding_plan_config.json"

BAILIAN_CONFIG_TEMPLATE = CONFIG_DIR / "bailian_config.template.json"
BAILIAN_CONFIG = CONFIG_DIR / "bailian_config.json"
BAILIAN_TARGET_URL = "https://bailian.console.aliyun.com/cn-beijing?tab=plan#/efm/subscription/coding-plan"
BAILIAN_CANDIDATES_REPORT = REPORT_DIR / "bailian_candidates.json"

# GLM Coding Plan 监控接口
GLM_BASE_URL = "https://open.bigmodel.cn"
GLM_MONITOR_ENDPOINTS = {
    "model_usage": "/api/monitor/usage/model-usage",
    "tool_usage": "/api/monitor/usage/tool-usage",
    "quota_limit": "/api/monitor/usage/quota/limit",
}

# GLM 并发采集配置
GLM_MAX_CONCURRENT = 5

VIEWPORT = {"width": 1440, "height": 1000}
CAPTURE_REFRESH_SECONDS = 5
DEFAULT_DISCOVERY_SECONDS = 60
DEFAULT_CAPTURE_SECONDS = 60

KEYWORDS = (
    "subscription",
    "usage",
    "credit",
    "credits",
    "quota",
    "balance",
    "member",
    "organization",
    "enterprise",
    "tenant",
    "license",
    "package",
    "order",
    "billing",
    "consume",
    "remain",
    "remaining",
    # 阿里云百炼相关
    "coding-plan",
    "coding_plan",
    "token-plan",
    "token_plan",
    "efm",
    "plan",
    "seat",
    "shared",
)

ALL_DIRS = (
    PROFILE_DIR,
    GLM_PROFILE_DIR,
    BAILIAN_PROFILE_DIR,
    RAW_DIR,
    REPORT_DIR,
    CONFIG_DIR,
    DATA_DIR,
    DOCS_DIR,
)


def ensure_directories() -> None:
    for directory in ALL_DIRS:
        directory.mkdir(parents=True, exist_ok=True)
