# logbot-ai 阶段计划

> 进度看板。阶段划分落盘于此，避免只存在于对话历史。
> 约定：每个里程碑独立提交；改文件前备份到 `.backup/`；ruff + pytest 全绿才提交；未经确认不 push。

## 状态总览

| 阶段 | 内容 | 状态 | 提交 |
|---|---|---|---|
| P0 | 项目骨架（src 布局、pyproject、config/errors、CLI 骨架） | ✅ | ed832c2 |
| P1 | 核心骨架与 agent 抽象层（配置加载、5 种 agent + 工厂、sqlite 会话隔离、降级重试编排、钉钉渠道、run/doctor、50 测试） | ✅ | ed832c2 |
| — | 命名统一（对外 logbot-ai，包名/CLI 保持 logbot） | ✅ | d7eaa2f |
| P2 | 取证管线落地与可服役部署（本文件详述） | 🚧 进行中 | — |
| P3 | 多渠道扩展与文档落盘 | 📋 候选 | — |

## P2：取证管线落地与可服役部署

**目标**：机器人从「能聊」到「能查」——群消息能真正触发日志拉取并回证据链报告；
同时具备长期运行的部署形态。

背景：P1 后机器人只有「钉钉收发 + agent 转发」；README 宣称的核心特性
「可插拔日志源（SSH/HTTP/本地/OSS 异步回传）」尚未实现，取证还落不了地。

| # | 里程碑 | 内容 |
|---|---|---|
| P2-1 | 日志源框架 | `logsource/` 包：base 定义同步/异步双模式接口 + 注册机制；`local_dir`、`ssh` 两个适配器；与 config 的 `logsource:` 段接线 |
| P2-2 | 取证手册接线 | 读取 `.opencode/skills/` Markdown 手册并注入 agent 上下文；确立「脚本拉取、模型只归因、无证据不下结论」管线 |
| P2-3 | 端到端贯通 | 群消息 → 会话 → 取证 → 证据链回复（复用 textfmt）；以 `local_dir` 打通全链路集成测试 |
| P2-4 | 部署形态 | Dockerfile + docker-compose（挂载 config/logs/db）；systemd unit 模板；日志文件输出与轮转 |
| P2-5 | doctor 增强 | 自检扩展到渠道连通性与日志源可达性 |
| P2-6 | 测试收口 | 适配器单测 + 全链路集成测试；ruff 0 告警、pytest ≥60 用例全绿 |

**验收标准（DoD）**

1. 按 README 示例在群里提问，对 `local_dir` / `ssh` 日志源产出「结论 / 时间线 / 关键证据（带文件与行号）/ 处置建议」报告；
2. `docker compose up -d` 稳定运行，systemd 模板可直接启用；
3. ruff、pytest 全绿。

**范围外（防止 P2 膨胀）**：OSS 异步回传、飞书/企微渠道、Slack/TG/Discord、docs/ 文档 —— 全部顺延。

## P3：多渠道扩展与文档落盘（候选，P2 结束后细化）

- 飞书渠道（长连接 SDK，与钉钉 Stream 同构，免公网）→ 兑现 README「三渠道」
- 企业微信渠道（自建应用回调，需 HTTPS 域名）
- `docs/` 七篇文档落盘（installation / configuration / channels / skills-guide / logsource-dev / security / deploy，README 已链接）
- Slack（Socket Mode）/ Telegram（长轮询）/ Discord（Gateway）
- agent 调度增强：超时控制、并发、多群策略

> ⚠️ README 现状超前于实现：飞书/企微标了 ✅、部署模板称「齐备」、docs 链接为空。
> 建议 P2 期间先不动 README，P3 兑现后自然对齐；若近期要对外展示仓库，可先把飞书/企微状态改为 🚧。
