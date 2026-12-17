# logbot-ai

**An AI log-triage assistant that lives in your group chat.**
Mention the bot in DingTalk / Feishu (Lark) / WeCom, state "lookup key + time window + symptom"
(device SN, traceId, order ID — any business identifier),
and it fetches logs from multiple sources, cross-references them, and replies with an evidence-backed analysis.

[![License](https://img.shields.io/badge/License-Apache_2.0-blue.svg)](LICENSE)
[![Python](https://img.shields.io/badge/Python-3.11+-green.svg)](pyproject.toml)
[![CI](https://github.com/TunnelingAI/logbot-ai/actions/workflows/ci.yml/badge.svg)](.github/workflows/ci.yml)

![Group-chat forensics demo](docs/assets/demo-public-case.gif)

> The demo animation shows a fictional case (people, devices and log data are constructed for illustration); the interaction flow and report structure match the real behaviour.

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

- 🧾 **Deterministic evidence pipeline** — logs are fetched by a deterministic pipeline, not the LLM; when it finds nothing, the per-source reasons go back to the model for a follow-up search. No evidence, no conclusion
- 🧩 **Skill-based playbooks** — investigation workflows are editable Markdown (opencode-skill compatible); change the playbook, not the code
- 💬 **Three channels** — DingTalk (Stream) and Feishu (long connection) need no public network; WeCom (callback) needs an HTTPS domain
- 👥 **Team-native** — Q&A, evidence and conclusions are synchronized and shared by default; chat history is the archive
- 🔌 **Pluggable log sources, sync & async** — local dir / SSH / HTTP fetched synchronously; object storage supports async device-terminal logs (dispatch upload command → wait for objects to land → auto-fetch), extensible via a simple interface
- 🛡️ **Security boundaries** — credentials via environment variables only, group/user allow-lists, WeCom callback verification; model behaviour is constrained by AGENTS.md and playbooks (hard-isolation guidance in the security doc)
- 💻 **Cross-platform** — Windows / macOS / Linux (Docker and systemd templates, Windows service guide)

## Channel status

| Channel | Mode | Status |
|---|---|---|
| DingTalk | Stream mode, no public exposure | ✅ Field-tested, in production use |
| Feishu (Lark) | Long connection, no public exposure | Implemented, end-to-end test pending |
| WeCom | Callback mode, needs HTTPS domain | Implemented, end-to-end test pending |

## Quick start (~10 minutes)

**Prerequisites**: Python 3.11+; an agent CLI installed with its model configured (opencode by default — Claude Code / Codex / Gemini CLI also work);
DingTalk or Feishu app credentials (create an app on the open platform, enable the bot, add it to a group — no public network needed).

**1. Install**

```bash
git clone https://github.com/TunnelingAI/logbot-ai && cd logbot-ai
pip install .                # once published to PyPI: pip install logbot-ai
```

**2. Minimal `config.yaml`** (credentials go in `.env`)

```yaml
context:
  project_dir: /path/to/your-repo   # required: the agent's working directory
backend:
  type: opencode              # default; swap for claude / codex / gemini / custom
channels:
  dingtalk:
    enabled: true
    client_id:  ${DD_CLIENT_ID}
    client_secret: ${DD_CLIENT_SECRET}
logsource:
  - name: app
    type: local_dir
    path: /var/log/myapp      # try local logs first; see docs for SSH / HTTP / object storage
```

**3. Run and ask**

```bash
logbot run -c config.yaml
```

Send the first message in your group and get your first evidence-backed report.

> Lookup keys are tokens of 8+ alphanumeric/underscore characters containing a digit (device SN, traceId, order ID). Time windows are parsed from absolute dates (`2026-12-11 10:00-11:00`), Chinese relative phrases (`今天下午`, `昨天 09:00-12:00`) or a bare relative day (`昨天`), resolved in `Asia/Shanghai`; without a time window the current day is used.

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
- [Channels](docs/channels.md) · [Writing skills](docs/skills-guide.md) · [How logs are fetched](docs/forensics.md)
- [Log source adapters](docs/logsource-dev.md) · [Security model](docs/security.md)
- [Deployment (Docker / systemd / Windows service)](docs/deploy.md)

The docs are currently written in Chinese.

## Roadmap

- **Shipped**: DingTalk / Feishu / WeCom channels; four log source types (local dir / SSH / HTTP / object storage, sync + async device upload); skill playbooks, `doctor` self-check, Docker / systemd deployment
- **Planned**: Slack / Telegram / Discord channels; more log source types
- See [CHANGELOG.md](CHANGELOG.md)

## FAQ

<details>
<summary>Do I need a public server?</summary>

No — DingTalk and Feishu use outbound WebSocket connections. Only the WeCom channel requires an HTTPS domain.
</details>

<details>
<summary>How does the model know where to fetch logs?</summary>

Where the logs live is decided by `logsource` in `config.yaml`: every message carrying a lookup key is fetched source by source through a deterministic pipeline, and the evidence block (source + line numbers) is injected into the prompt — the model does not go looking on its own for the first pass. When the pipeline finds nothing, the per-source reasons are handed to the model, which may retry with other keywords, a wider time window or its own skills (see [How logs are fetched](docs/forensics.md)). The Markdown playbook under `.opencode/skills/` tells the model how to read the evidence and how to format its answer. Change the playbook, not the code (takes effect after restart).
</details>

<details>
<summary>Can I only query by device SN?</summary>

Any business identifier works — device SN, traceId, order ID, and so on. The longest token of 8+ characters containing a digit in the message is used as the lookup key and mapped to a log location through the `{identifier}` placeholder in your log source template (path_template / url_template / object-key pattern).
</details>

<details>
<summary>What about logs sitting on the device itself?</summary>

Device-terminal logs use async mode: the bot dispatches an upload command → polls until the logs land in object storage (60 seconds by default, configurable) → auto-fetches and analyzes. If nothing shows up before the timeout, that fact (how long it waited, that no matching object appeared) is handed to the model for a follow-up search, or stated plainly to the user when the model fails — no speculation.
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

No. Logs are searched in memory on the host running logbot and never written to a temp directory; log lines matching the lookup key within the time window are sent as evidence to the model service behind the agent you configured. If your logs contain sensitive data, mask them at the logging side first — see the security doc.
</details>

## Contributing

See [CONTRIBUTING.md](CONTRIBUTING.md). Log source adapters and new channels are great starting points.

## License

Apache-2.0
