# logbot-ai

**An AI log-triage assistant that lives in your group chat.**
Mention the bot in DingTalk / Feishu (Lark) / WeCom, state "lookup key + time window + symptom"
(device SN, traceId, order ID — any business identifier),
and it fetches logs from multiple sources, cross-references them, and replies with an evidence-backed analysis.

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11+-green.svg)](pyproject.toml)
[![CI](https://github.com/yourorg/logbot-ai/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

## The problem it solves

The most time-consuming part of troubleshooting is not analysis — it's **evidence gathering**:

- Logs are scattered across servers, containers, device terminals and object storage — reachable ones need SSH, on-device ones need manual upload chasing
- Different people pull the same logs for the same issue, again and again
- No shared output channel, so hard-won experience never accumulates

**logbot-ai turns evidence gathering into one message:**

> @logbot-ai SN123456 today 14:30-14:50 task failed, check server and device logs
> @logbot-ai traceId a1b2c3d4 which step did this request fail at

A few minutes later, the group receives:

> **Conclusion** …
> **Timeline** …
> **Key evidence** server/api.log:1024, device/core.log:88 (with file paths)
> **Suggested actions** …

## Why troubleshoot in group chat

Troubleshooting is never a one-person job, yet the traditional workflow makes it one: a single person SSHes, greps and stitches timelines alone in a terminal while everyone else waits for a summary. The process is invisible, conclusions get lost in retelling, and nothing is preserved.

Move evidence gathering into group chat, and three things happen naturally:

1. **Synchronized by default** — questions, fetches, analysis and conclusions are visible to the whole team in real time
2. **Shared by default** — the evidence chain (log lines, timelines) stays in the group where anyone can verify and follow up
3. **Preserved by default** — chat history becomes the incident archive; newcomers replay past investigations by scrolling

## Key features

- 🧾 **Deterministic evidence pipeline** — logs are fetched by scripts, not the LLM; the model only does attribution. No evidence, no conclusion
- 🧩 **Skill-based playbooks** — investigation workflows are editable Markdown (opencode-skill compatible); change the playbook, not the code
- 💬 **Three channels** — DingTalk (Stream) and Feishu (long connection) need no public network; WeCom (callback) is optional
- 👥 **Team-native** — Q&A, evidence and conclusions are synchronized and shared by default; chat history is the archive
- 🔌 **Pluggable log sources, sync & async** — SSH/HTTP/local fetched synchronously; device-terminal logs fetched asynchronously (dispatch upload command → wait for OSS → auto-fetch), extensible via a simple interface
- 🛡️ **Security boundaries** — LLM cannot edit files, credentials via environment variables only, group allow-lists
- 💻 **Cross-platform** — Windows / macOS / Linux (Docker, systemd and Windows-service templates)

## Quick start (~10 minutes)

**Prerequisites**: Python 3.11+ (or Docker); an OpenAI-compatible model API key;
DingTalk or Feishu app credentials (create an app on the open platform, enable the bot, add it to a group — no public network needed).

**1. Install**

```bash
pip install logbot-ai        # or: docker compose up -d
# Before the PyPI release, install from source: pip install -e .
```

**2. Minimal `config.yaml`** (credentials go in `.env`)

```yaml
backend:
  type: opencode              # default; swap for claude / codex / gemini / custom
  model: your-model
channels:
  dingtalk:
    client_id:  ${DD_CLIENT_ID}
    client_secret: ${DD_CLIENT_SECRET}
logsource:
  - type: local_dir
    path: /var/log/myapp      # try local logs first; see docs for SSH/OSS
```

**3. Run and ask**

```bash
logbot run -c config.yaml
```

Send the first message in your group and get your first evidence-backed report.

## Channel matrix

| Channel | Transport | Public network | Status |
|---|---|---|---|
| DingTalk | Stream WebSocket | No | ✅ |
| Feishu (Lark) | Long-connection SDK | No | ✅ |
| WeCom | App callback | HTTPS domain required | ✅ |
| Slack | Socket Mode (WebSocket) | No | 🚧 Planned |
| Telegram | Bot API long polling | No | 🚧 Planned |
| Discord | Gateway WebSocket | No | 🚧 Planned |

## Documentation

- [Installation](docs/installation.md) · [Configuration](docs/configuration.md)
- [Channels](docs/channels.md) · [Writing skills](docs/skills-guide.md)
- [Log source adapters](docs/logsource-dev.md) · [Security model](docs/security.md)
- [Deployment (Docker / systemd / Windows service)](docs/deploy.md)

## FAQ

<details>
<summary>Do I need a public server?</summary>

No — DingTalk and Feishu use outbound WebSocket connections. Only the WeCom channel requires an HTTPS domain.
</details>

<details>
<summary>How does the model know where to fetch logs?</summary>

It reads your skill playbook — a Markdown file under your project's `.opencode/skills/` describing which script to run with which arguments. Edits take effect immediately.
</details>

<details>
<summary>Can I only query by device SN?</summary>

Any business identifier works — device SN, traceId, order ID, user ID. The mapping from identifier to log location is decided by your log source template (e.g. swap `{sn}` for `{trace_id}` in path_template).
</details>

<details>
<summary>What about logs sitting on the device itself?</summary>

Device-terminal logs use async mode: the bot dispatches an upload command → waits for logs to land in object storage → auto-fetches and analyzes. If the device is offline, the report clearly notes "data as of the last upload".
</details>

<details>
<summary>Will Slack / Discord be supported?</summary>

On the roadmap. Slack (Socket Mode), Telegram (Bot API long polling) and Discord (Gateway WebSocket) all use outbound connections — no public server needed, same shape as the DingTalk Stream channel.
</details>

<details>
<summary>Is opencode the only supported agent?</summary>

No. Any CLI agent with a headless (non-interactive) mode works: `claude -p`, `codex exec`, `gemini -p`, etc. — just change `backend.type`. Other tools plug in via the `custom` command template. opencode is the default because it's open source and model-neutral.
</details>

<details>
<summary>Are my logs uploaded anywhere?</summary>

No. Logs land in a local temp directory; only analysis content is sent to the model API you configure.
</details>

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Log source adapters and new channels are great starting points.

## License

Apache-2.0
