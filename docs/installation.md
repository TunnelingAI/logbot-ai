# 安装

## 1. 环境要求

| 项 | 要求 |
| --- | --- |
| 操作系统 | Linux / macOS / Windows |
| Python | ≥ 3.11 |
| agent CLI | 至少一个：`opencode`（默认）/ Claude Code / Codex CLI / Gemini CLI，或任意支持无头模式的 CLI（走 `custom`） |
| 网络 | 运行主机可达日志源（SSH 主机 / HTTP 接口 / OSS）与模型服务 |

`logbot` 不内置模型：它把"读证据、写结论"交给本机的 agent CLI。请先按所选 agent 的官方文档完成安装、登录与模型配置，并确认无头调用可用（下表即各适配器实际使用的调用方式）：

| `backend.type` | 无头调用 | 会话复用 |
| --- | --- | --- |
| `opencode` | `opencode run --format json <prompt>` | sessionID |
| `claude` | `claude -p`（prompt 走 stdin，`--output-format json`） | `--resume <session_id>` |
| `codex` | `codex exec --json <prompt>` | `codex exec resume <session_id>` |
| `gemini` | `gemini -p <prompt> --output-format json` | `--resume <session_id>`（旧版本无此参数时自动降级为新会话） |
| `custom` | 你定义的命令模板（支持 `{project_dir}` / `{prompt}`） | 不支持 |

## 2. 安装 logbot-ai

发布到 PyPI 前，从源码安装：

```bash
git clone https://github.com/TunnelingAI/logbot-ai
cd logbot-ai
python -m venv .venv
# Linux / macOS: source .venv/bin/activate
# Windows(PowerShell): .venv\Scripts\Activate.ps1
pip install .
```

按需安装可选依赖：

| 需求 | 命令 |
| --- | --- |
| 飞书渠道 | `pip install ".[feishu]"` |
| 企业微信渠道 | `pip install ".[wecom]"` |
| 对象存储日志源（`store: oss`） | `pip install ".[oss]"` |
| 参与开发（ruff + pytest + 全部可选依赖，测试套件需要） | `pip install -e ".[dev]"` |

> `ssh_dir` 日志源直接调用系统 `ssh` 命令（OpenSSH 客户端，密钥认证），不需要 Python 依赖。

## 3. 初始化并自检

```bash
cp config.example.yaml config.yaml
cp .env.example .env          # 填入凭据（.env 已被 gitignore，不要提交）
logbot --version
logbot doctor -c config.yaml  # 加 --offline 跳过网络类检查
```

`doctor` 逐项检查配置、agent 可用性、上下文文件、会话库、渠道凭据/连通性与各日志源。全部通过后启动：

```bash
logbot run -c config.yaml
```

后续步骤见 [配置说明](configuration.md)、[渠道接入](channels.md)、[部署](deploy.md)。

## 4. 常见问题

- **`logbot` 不是内部或外部命令**：安装在虚拟环境里但未激活。重新执行 activate，或用全路径调用：Windows `.venv\Scripts\logbot.exe`，Linux/macOS `.venv/bin/logbot`。
- **doctor 报 agent 可执行文件找不到**：确认 agent CLI 已安装且在 `PATH` 中；或用 `backend.executable` 显式指定可执行文件路径。
- **Windows 下 agent 由 npm 安装、消息含引号时行为异常**：程序会自动绕开 `.cmd` shim 直调包内真实 exe；若仍失败，把 `backend.executable` 指向真实 `.exe`。
