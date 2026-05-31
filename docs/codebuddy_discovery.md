# CodeBuddy 接口发现说明

TokenMonitor 不写死 CodeBuddy 的真实业务接口。发现流程通过已登录的浏览器 Profile 打开企业用量页面，监听 Network JSON response，并按 URL 关键词和 JSON 字段命中情况生成候选报告。

## 流程

1. 运行 `python -m backend.login.login_codebuddy`，手动完成企业管理员登录。
2. 运行 `python -m backend.discovery.network_recorder`，复用登录态监听接口。
3. 每 5 秒会刷新一次捕获进度，并把当前 records 落盘到 `storage/raw/`。
4. 运行 `python -m backend.discovery.generate_report storage/raw/<file>.json`。
5. 查看 `storage/reports/codebuddy_candidates.json`，人工确认订阅、Credits 汇总、成员用量接口。
6. 复制 `storage/configs/codebuddy_enterprise_config.template.json` 为 `storage/configs/codebuddy_enterprise_config.json`，填写真实 `pattern` 和字段路径。

## 安全边界

- 不保存账号密码。
- 不绕过验证码或 MFA。
- 只复用当前企业管理员浏览器权限可见的数据。
- 原始 JSON 会保留，方便排查接口变化。
