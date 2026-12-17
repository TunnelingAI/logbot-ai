# Changelog

本文件记录项目所有显著变更，格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Added

- 取证管线：从消息中提取检索标识（≥8 位且含数字）与时间窗（绝对日期 / 今天·昨天·前天 / 上午·下午等时段词），对全部日志源逐源拉取并生成带来源与行号的证据块；管线未命中时把逐源原因交模型补充排查，模型调用失败时确定性回复逐源原因
- 日志源框架与四类适配器：`local_dir`、`ssh_dir`（远端 grep）、`http`（text/json 响应）、`oss_object`（本地 / 阿里云 OSS；`fetch_mode=async` 支持下发上传指令并轮询等待设备日志回传）
- 取证手册（skills）：加载 `.opencode/skills/*/SKILL.md` 并注入 agent 上下文，内置 log-forensics 手册
- 飞书渠道：长连接接收事件，群聊 @机器人 / 单聊触发，渠道级白名单（可选依赖 `[feishu]`）
- 企业微信渠道：HTTP 回调网关（签名校验 + AES 解密），需公网 HTTPS 反向代理（可选依赖 `[wecom]`）
- 文件日志轮转：`logging` 段（单文件上限、保留份数），同时作用于控制台级别
- `logbot doctor` 扩展：渠道连通性/凭据、四类日志源配置、`--offline` 跳过网络检查
- 部署模板：`deploy/Dockerfile`、`deploy/docker-compose.yml`、`deploy/logbot.service`
- 文档：`docs/` 下安装、配置、渠道接入、日志拉取与取证流程、取证手册、日志源开发、安全说明、部署八篇
- agent 抽象层：opencode（默认）/ claude / codex / gemini 四类无头 CLI 适配器 + custom 命令模板兜底，按 backend.type 分发，新增 agent 只需注册一行
- agent 上下文桥接：claude/gemini 首次启动自动生成 CLAUDE.md/GEMINI.md 指向 AGENTS.md（opencode/codex 原生读取 AGENTS.md）
- 配置加载：config.yaml + 同目录 .env（${VAR} 插值，凭据不入库），覆盖 backend/channels/security/session/log，非法取值给出明确错误
- 会话存储：sqlite 按 渠道+群ID 隔离多会话（现网单会话跨群污染的修复）
- 会话编排：agent 调用串行执行；复用会话异常自动降级为新会话重试一次（会话污染自愈）；超时/命令缺失统一转友好文案
- 钉钉渠道：Stream 长连接收消息，即时 ack（按内容预估取证耗时）、"重置"指令、群/用户白名单、markdown→纯文本 text 回复（规避窄卡片渲染）
- CLI 落地：logbot run 启动机器人（多渠道并发启动框架），logbot doctor 环境自检（配置/agent/上下文/会话库/渠道凭据）
- 项目骨架：包结构、CLI 占位入口、CI（ruff + pytest）
- 配置模板（config.example.yaml / .env.example）
- README 中英文版（含群内协同价值说明）
- 时间窗解析增强：`时刻 + 左右/前后/上下/附近`（如 `13:58左右`）解析为该时刻前后 ±5 分钟，避免约略时刻回退全天导致证据过量

### Changed

- 项目定名 logbot-ai（仓库名 / PyPI 发行名统一）；Python 包名与 CLI 命令保持 `logbot`（标识符不能含连字符）
- 证据块渲染护栏：单行 2000 字符、累计 80K 字符、最多 200 行，触发时在块尾注明（不静默丢弃，也不再把超长 prompt 直接传入调用链路）

### Fixed

- opencode 适配器：prompt 超过 8000 字符时改走 stdin 传递，修复超长 prompt 超出 Windows 32K 命令行上限导致的子进程创建失败（此前误报为「未找到 opencode 命令」）
