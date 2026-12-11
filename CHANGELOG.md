# Changelog

本文件记录项目所有显著变更，格式遵循 [Keep a Changelog](https://keepachangelog.com/zh-CN/1.1.0/)，
版本号遵循 [Semantic Versioning](https://semver.org/lang/zh-CN/)。

## [Unreleased]

### Added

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

### Changed

- 项目定名 logbot-ai（仓库名 / PyPI 发行名统一）；Python 包名与 CLI 命令保持 `logbot`（标识符不能含连字符）
