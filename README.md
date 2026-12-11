# logbot-ai

**群机器人形态的 AI 日志取证助手。**
在钉钉 / 飞书 / 企业微信群里 @机器人，说清「定位标识 + 时间窗 + 现象」
（设备号、traceId、订单号等任意业务标识），
它自动拉取多端日志、交叉比对，回复带证据链的分析结论。

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11+-green.svg)](pyproject.toml)
[![CI](https://github.com/yourorg/logbot-ai/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

## 解决什么问题

排障最耗时的不是分析，是**取证**：

- 日志散落在服务器、容器、设备终端、对象存储——直连的靠 SSH，设备上的靠人工催回传
- 同一个问题，不同的人反复拉同一批日志
- 缺乏统一出口，经验不沉淀

**logbot-ai 把取证变成群里的一句话：**

> @logbot-ai SN123456 今天 14:30-14:50 任务失败，帮忙查服务端和设备日志
> @logbot-ai traceId a1b2c3d4 这个请求在哪一步失败的

几分钟后群里收到：

> **结论** …
> **时间线** …
> **关键证据** server/api.log:1024、device/core.log:88（附文件路径）
> **处置建议** …

## 为什么在「群」里排障

排障从来不是一个人的事，但传统方式里它偏偏是：一个人在自己终端里 SSH、grep、拼时间线，其他人在旁边等结论；过程不可见，结论靠转述，转述必有损耗；排查过程无法沉淀，同一个问题下一个人从头再来。

把取证放进群聊，三件事自然发生：

1. **天然同步** —— 提问、拉取、分析、结论全组实时可见，不需要"查完了跟大家说一声"
2. **天然共享** —— 证据链（日志行号、时间线）留在群里，任何人可复核、可追问，而不是躺在某个人的终端里
3. **天然沉淀** —— 聊天记录就是排障档案，新人翻群即可复盘历史问题的完整过程

## 核心特性

- 🧾 **确定性取证管线** — 日志拉取走脚本而非 LLM，模型只做归因；无证据不下结论
- 🧩 **Skill 取证手册** — 取证流程是可编辑的 Markdown（兼容 opencode skills），改手册不改代码
- 💬 **三渠道** — 钉钉(Stream)、飞书(长连接) 免公网；企业微信(回调)可选
- 👥 **群内协同** — 问答、证据、结论天然同步共享，聊天记录即排障档案
- 🔌 **可插拔日志源，同步/异步双模式** — SSH/HTTP/本地即时同步拉取；设备终端日志异步回传（下发上传指令 → 等待 OSS 落盘 → 自动拉取分析），接口化扩展
- 🛡️ **安全边界** — LLM 禁改文件、凭据仅走环境变量、群白名单
- 💻 **跨平台** — Windows / macOS / Linux（Docker、systemd 部署模板齐备）

## 快速开始（约 10 分钟）

**前置**：Python 3.11+（或 Docker）；一个 OpenAI 兼容模型 API Key；
钉钉或飞书的应用凭据（开放平台创建应用→开机器人→拉进群，无需公网）。

**1. 安装**

```bash
pip install logbot-ai        # 或 docker compose up -d
# 发布到 PyPI 前可从源码安装：pip install -e .
```

**2. 最小配置 `config.yaml`**（凭据放 `.env`）

```yaml
backend:
  type: opencode              # 默认；可换 claude / codex / gemini / custom
  model: your-model
channels:
  dingtalk:
    client_id:  ${DD_CLIENT_ID}
    client_secret: ${DD_CLIENT_SECRET}
logsource:
  - type: local_dir
    path: /var/log/myapp      # 先用本地日志体验；SSH/OSS 见文档
```

**3. 启动并提问**

```bash
logbot run -c config.yaml
```

群里发第一条消息，得到你的第一份证据链报告。

## 渠道与能力矩阵

| 渠道 | 接入方式 | 公网要求 | 状态 |
|---|---|---|---|
| 钉钉 | Stream 模式 WebSocket | 无 | ✅ |
| 飞书 | 长连接 SDK | 无 | ✅ |
| 企业微信 | 自建应用回调 | 需 HTTPS 域名 | ✅ |
| Slack | Socket Mode（WebSocket） | 无 | 🚧 规划中 |
| Telegram | Bot API 长轮询 | 无 | 🚧 规划中 |
| Discord | Gateway WebSocket | 无 | 🚧 规划中 |

## 文档

- [安装指南](docs/installation.md) · [配置参考](docs/configuration.md)
- [三渠道接入](docs/channels.md) · [Skill 编写](docs/skills-guide.md)
- [日志源适配器开发](docs/logsource-dev.md) · [安全模型](docs/security.md)
- [部署（Docker / systemd / Windows 服务）](docs/deploy.md)

## Roadmap

- **P2（进行中）**：取证管线落地与可服役部署 · **P3（规划）**：多渠道扩展与文档 —— 详见 [PLAN.md](PLAN.md)
- 变更记录见 [CHANGELOG.md](CHANGELOG.md)

## FAQ

<details>
<summary>需要公网服务器吗？</summary>

钉钉/飞书不需要（WebSocket 出站连接）。仅企微渠道需要 HTTPS 域名。
</details>

<details>
<summary>模型怎么知道去哪拉日志？</summary>

它读你的 skill 手册。手册是 Markdown，放在项目 `.opencode/skills/` 下，
写清"用什么脚本、传什么参数"即可，改完即生效。
</details>

<details>
<summary>只能按设备号查吗？</summary>

任意定位标识都可以——设备 SN、traceId、订单号、用户 ID。标识到日志位置的映射由你的日志源模板决定（如 path_template 中的 {sn} 换成 {trace_id}）。
</details>

<details>
<summary>设备上的日志拉不到怎么办？</summary>

设备终端日志走异步模式：机器人下发上传指令 → 等待日志回传对象存储 → 自动拉取分析；设备离线时报告会明确标注"数据截止至最后一次上传"。
</details>

<details>
<summary>支持 Slack / Discord 等海外渠道吗？</summary>

已在路线图中。Slack（Socket Mode）、Telegram（Bot API 长轮询）、Discord（Gateway WebSocket）均为出站连接，无需公网服务器，接入方式与钉钉 Stream 同构。
</details>

<details>
<summary>只能用 opencode 作为 agent 吗？</summary>

不是。任何支持无头（非交互）模式的 CLI agent 都可以：`claude -p`、`codex exec`、`gemini -p` 等，改 `backend.type` 即可；其他工具用 `custom` 命令模板接入。默认选 opencode 是因为它开源、模型中立。
</details>

<details>
<summary>日志会被上传到别处吗？</summary>

不会。日志只落本地临时目录，仅分析内容发送给你配置的模型 API。
</details>

## 参与贡献

见 [CONTRIBUTING.md](CONTRIBUTING.md)。日志源适配器与新渠道是很好的切入点。

## License

Apache-2.0
