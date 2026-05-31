# TokenMonitor

统一监控多个 AI 平台额度、Token、Credits、Coding Plan、订阅和企业用量的系统。支持 CodeBuddy 企业版、GLM Coding Plan、阿里云百炼三大平台。

## 系统架构

```
┌─────────────────────────────────────────────────────────┐
│                    Frontend (SPA)                        │
│         index.html + app.js + style.css                 │
│         Tailwind CSS 暗色主题 · WebSocket 实时推流       │
└──────────────────────┬──────────────────────────────────┘
                       │ HTTP / WebSocket (JWT Auth)
┌──────────────────────▼──────────────────────────────────┐
│                 FastAPI Backend                          │
│  ┌──────────┐  ┌──────────┐  ┌──────────┐  ┌────────┐  │
│  │ Auth     │  │ Capture  │  │ Browser  │  │Settings│  │
│  │ (JWT)    │  │ Engine   │  │ Service  │  │  API   │  │
│  └──────────┘  └──────────┘  └──────────┘  └────────┘  │
│  ┌──────────────────────────────────────────────────┐   │
│  │              Connectors (三平台)                  │   │
│  │  CodeBuddy │ GLM Coding Plan │ 阿里云百炼        │   │
│  └──────────────────────────────────────────────────┘   │
│  ┌──────────────────────────────────────────────────┐   │
│  │  Parsers │ Cookie Manager │ Logger │ Time Utils  │   │
│  └──────────────────────────────────────────────────┘   │
└──────────────────────┬──────────────────────────────────┘
                       │
┌──────────────────────▼──────────────────────────────────┐
│               SQLite (data/tokenmonitor.db)              │
│   6 张表: enterprise_snapshot, member_usage_snapshot,    │
│   capture_log, discovered_endpoint, glm_snapshot,        │
│   bailian_snapshot                                       │
└─────────────────────────────────────────────────────────┘
```

## 技术栈

| 层级 | 技术 |
|------|------|
| 后端 | Python 3.10+, FastAPI, PyJWT |
| 浏览器自动化 | Playwright (Chromium), CDP (Chrome DevTools Protocol) |
| 数据库 | SQLite |
| 前端 | 纯 HTML/CSS/JS, Tailwind CSS CDN, Google Fonts (Inter, JetBrains Mono) |
| 日志 | RotatingFileHandler (10MB × 5 轮转) |
| 认证 | JWT (HS256, 默认 30 天有效期) |

## 项目结构

```
TokenMonitor/
├── start.py                    # 启动脚本 (端口检测 + uvicorn)
├── requirements.txt
├── backend/
│   ├── main.py                 # FastAPI 主入口, 所有 API 路由
│   ├── auth.py                 # JWT 认证, 平台注册表
│   ├── config.py               # 路径/常量/目录配置
│   ├── status.py               # CaptureStatus 枚举
│   ├── capture_once.py         # 采集调度核心 (三平台统一入口)
│   ├── http_capture.py         # HTTP Cookie 直接采集
│   ├── connectors/             # 平台连接器
│   │   ├── base_connector.py
│   │   ├── codebuddy_enterprise_connector.py
│   │   ├── glm_connector.py
│   │   └── bailian_connector.py
│   ├── parsers/                # 数据解析器
│   │   ├── json_path.py
│   │   ├── codebuddy_parser.py
│   │   ├── glm_parser.py
│   │   └── bailian_parser.py
│   ├── database/
│   │   ├── db.py               # SQLite 操作层 (动态迁移)
│   │   └── schema.sql          # 建表语句 + 索引
│   ├── services/
│   │   ├── browser_service.py  # 内嵌 Playwright 浏览器管理
│   │   └── screencast_service.py # WebSocket 截图推流
│   ├── discovery/              # 接口发现 & 报告生成
│   │   ├── network_recorder.py
│   │   ├── endpoint_ranker.py
│   │   ├── field_finder.py
│   │   ├── generate_report.py
│   │   ├── discover_bailian.py
│   │   ├── discover_bailian_embedded.py
│   │   └── discover_bailian_full.py
│   ├── login/                  # 首次登录脚本
│   └── utils/
│       ├── browser.py          # 系统浏览器启动/CDP 检测
│       ├── cookie_manager.py   # Cookie 提取/保存/验证
│       ├── logger.py           # 日志 (RotatingFileHandler)
│       └── time_utils.py       # 北京时间工具
├── frontend/
│   ├── index.html              # 单页应用 (Tailwind 暗色主题)
│   ├── app.js                  # 前端逻辑
│   └── style.css               # 自定义样式
├── data/
│   └── tokenmonitor.db         # SQLite 数据库 (运行时生成)
├── logs/
│   └── tokenmonitor.log        # 日志文件 (运行时生成)
├── storage/
│   ├── configs/                # 平台配置 JSON
│   ├── cookies/                # 浏览器 Cookie 存储
│   ├── profiles/               # 浏览器 Profile 目录
│   ├── raw/                    # 原始采集数据
│   ├── reports/                # 候选接口报告
│   └── sessions/               # 浏览器会话数据
└── docs/
    ├── codebuddy_discovery.md
    └── connector_development.md
```

## 三平台采集策略

### CodeBuddy 企业版

| 优先级 | 方式 | 说明 |
|--------|------|------|
| 1 | 内嵌浏览器 | 检测到 Playwright 实例运行中时直接使用 |
| 2 | HTTP Cookie | 有已保存的 Cookie 时直接 HTTP 请求（快速、无需浏览器） |
| 3 | CDP 采集 | HTTP 失败或 Cookie 过期时，通过 CDP 连接系统浏览器 |

### GLM Coding Plan

- 通过 HTTP API 直接采集（需配置 auth_token）
- 支持多账号并发采集（最大并发数 5）
- 采集端点：模型用量、工具用量、配额上限

### 阿里云百炼

- 通过 CDP 连接系统浏览器采集
- 采集数据：座位订阅、Token Plan 主订阅/附加包、Coding Plan 实例信息
- 支持内嵌浏览器模式

## 安装

```bash
conda activate tokenmonitor
pip install -r requirements.txt
playwright install chromium
```

## 启动

```bash
# 方式一：启动脚本（自动检测端口占用，推荐）
python start.py

# 方式二：直接 uvicorn
uvicorn backend.main:app --reload --port 17210
```

服务启动后访问 `http://localhost:17210`。

## 使用流程

### 1. 首次登录

启动服务后，需要先完成各平台的登录认证。可以通过前端页面操作，或使用命令行：

```bash
# CodeBuddy 企业版登录
python -m backend.login.login_codebuddy
```

脚本会启动系统 Chrome / Edge，打开独立认证窗口。手动完成企业管理员登录后，回到命令行按 Enter。

Profile 保存目录：

```
storage/profiles/codebuddy_enterprise/
```

### 2. 配置平台

#### GLM Coding Plan

复制模板并填入 `auth_token`：

```bash
copy storage\configs\glm_coding_plan_config.template.json storage\configs\glm_coding_plan_config.json
```

#### CodeBuddy 企业版

根据候选报告确认接口映射：

```bash
copy storage\configs\codebuddy_enterprise_config.template.json storage\configs\codebuddy_enterprise_config.json
```

根据候选报告人工确认 `subscription`、`credits_summary`、`member_usage` 接口的 `pattern`、`list_path` 和 `field_mapping`。

### 3. 采集数据

登录和配置完成后，通过前端页面点击采集按钮，或使用命令行：

```bash
python -m backend.capture_once
```

数据写入 `data/tokenmonitor.db`。

### 4. 查看数据

访问 `http://localhost:17210`，前端仪表盘展示各平台额度、用量、趋势等数据。

## 接口发现（高级）

### 录制网络请求

确保认证窗口打开，运行：

```bash
conda activate tokenmonitor
python -m backend.discovery.network_recorder 120
```

默认监听 60 秒，每 5 秒输出捕获进度。结束后只断开控制连接，不关闭认证窗口。

### 生成候选报告

```bash
python -m backend.discovery.generate_report storage/raw/<raw_file>.json
```

报告输出至 `storage/reports/codebuddy_candidates.json`，包含 `score`、`url`、`status`、`hits`、`sample`。

## API 接口

### 公开接口

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/health` | 健康检查 |
| GET | `/api/providers` | 获取所有平台及登录状态 |
| POST | `/api/auth/launch/{provider}` | 启动系统浏览器登录 |
| GET | `/api/auth/check/{provider}` | 检查登录状态 |
| POST | `/api/auth/confirm/{provider}` | 确认登录，签发 JWT |
| GET | `/api/auth/verify` | 验证 JWT 有效性 |

### 认证接口（需 Bearer Token）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/dashboard` | 仪表盘聚合数据 |
| GET | `/api/snapshots/latest` | CodeBuddy 最新快照 |
| GET | `/api/snapshots/history` | CodeBuddy 快照历史（分页） |
| GET | `/api/snapshots/{id}/members` | 指定快照的成员用量 |
| GET | `/api/members/latest` | 最新成员用量列表 |
| GET | `/api/capture/logs` | 采集日志 |
| GET | `/api/snapshots/recent` | 所有平台最近快照 |
| GET | `/api/quota/trend` | CodeBuddy 配额趋势 |
| POST | `/api/capture/trigger` | 触发全平台采集 |
| GET | `/api/capture/status` | 查询采集状态 |
| GET | `/api/glm/snapshots/latest` | GLM 最新快照 |
| GET | `/api/glm/snapshots/history` | GLM 快照历史 |
| GET | `/api/glm/quota/trend` | GLM 配额趋势 |
| POST | `/api/glm/capture/trigger` | 触发 GLM 采集 |
| GET | `/api/glm/config` | 获取 GLM 配置（脱敏） |
| POST | `/api/glm/config` | 保存 GLM 配置 |
| GET | `/api/bailian/snapshots/latest` | 百炼最新快照 |
| GET | `/api/bailian/snapshots/history` | 百炼快照历史 |
| GET | `/api/bailian/quota/trend` | 百炼配额趋势 |
| POST | `/api/bailian/capture/trigger` | 触发百炼采集 |
| GET | `/api/settings` | 获取应用设置 |
| POST | `/api/settings` | 保存应用设置 |
| POST | `/api/browser/{provider}/launch` | 启动内嵌浏览器 |
| POST | `/api/browser/{provider}/close` | 关闭内嵌浏览器 |
| GET | `/api/browser/{provider}/status` | 浏览器状态 |
| POST | `/api/browser/{provider}/navigate` | 浏览器导航 |
| WS | `/ws/browser/{provider}/stream` | 浏览器截图推流 |

## 数据库表结构

| 表名 | 说明 |
|------|------|
| `enterprise_snapshot` | CodeBuddy 企业快照（席位、License、配额、加速包、计费周期） |
| `member_usage_snapshot` | 成员用量快照（关联 enterprise_snapshot） |
| `capture_log` | 采集日志（平台、状态、消息） |
| `discovered_endpoint` | 发现的候选接口 |
| `glm_snapshot` | GLM Coding Plan 快照（Token/MCP/模型/工具用量） |
| `bailian_snapshot` | 阿里云百炼快照（座位订阅、Token Plan、Coding Plan 实例） |

## 错误状态

| 状态 | 说明 |
|------|------|
| `SUCCESS` | 采集成功 |
| `LOGIN_REQUIRED` | 需要重新登录 |
| `CAPTURE_FAILED` | 采集失败 |
| `ENDPOINT_NOT_FOUND` | 接口未找到 |
| `PARSER_FAILED` | 解析失败 |
| `CONFIG_MISSING` | 配置缺失 |
| `LOW_CREDITS` | 额度不足 |
| `UNKNOWN_ERROR` | 未知错误 |

## 安全特性

- JWT 认证保护所有数据接口（HS256，默认 30 天有效期）
- JWT Secret 自动生成并持久化至 `data/.jwt_secret`（权限 0600）
- CORS 白名单限制（仅允许 localhost 来源）
- Cookie 提取后本地加密存储
- GLM auth_token API 返回时脱敏处理
- 前端 XSS 防护（DOM 操作替代 innerHTML）
- WebSocket 认证（query param token 验证）

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `TM_JWT_SECRET` | 自动生成 | JWT 签名密钥 |
| `TM_JWT_EXPIRE_HOURS` | `720` (30天) | JWT 过期时间（小时） |

## 合规说明

TokenMonitor 不保存账号密码，不绕过验证码或 MFA，不破解接口权限，不使用批量账号池。系统只复用企业管理员手动登录后的浏览器 Profile，并采集当前管理员有权限查看的 Network JSON response。
