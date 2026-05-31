# Connector 开发说明

每个平台接入都应实现 `backend.connectors.base_connector.BaseConnector`。

## 必需方法

- `login_check()`：检查登录态是否可用。
- `discover()`：执行接口发现。
- `capture()`：捕获已确认接口并返回统一结果。
- `parse(raw_data)`：把平台原始 JSON 转成统一结构。

## 扩展原则

- 不在 Connector 中硬编码真实业务接口。
- 通过配置文件维护 endpoint pattern 和字段映射。
- 数据源优先使用 Network JSON response。
- 原始 JSON 必须保留到数据库或文件中。
- 新平台应复用 `database`、`parsers.json_path`、`scheduler` 等基础模块。
