# 配置说明

## 1. 配置文件与加载规则

- 命令行 `-c/--config` 指定配置文件，默认当前目录 `config.yaml`。
- 启动时自动加载**配置文件同目录**的 `.env`（不覆盖已存在的系统环境变量）。
- YAML 中任意字符串可用 `${VAR}` 引用环境变量；未定义的变量插值为空字符串。
- 凭据只放 `.env`，不要写进 `config.yaml`。
- 配置非法时启动即失败并指出具体字段；`logbot doctor -c <配置>` 可逐项核对。

## 2. 最小可用配置

```yaml
backend:
  type: opencode
context:
  project_dir: /path/to/your-repo   # 必填；AGENTS.md 与取证手册放在这里
channels:
  dingtalk:
    enabled: true
    client_id: ${DD_CLIENT_ID}
    client_secret: ${DD_CLIENT_SECRET}
logsource:
  - name: server-local
    type: local_dir
    path: /var/log/myapp
    pattern: "*.log"
```

`.env`：

```dotenv
DD_CLIENT_ID=xxx
DD_CLIENT_SECRET=xxx
```

完整模板见仓库根目录 [config.example.yaml](../config.example.yaml) 与 [.env.example](../.env.example)。

## 3. 字段参考

### backend — 模型后端

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| type | `opencode` | `opencode` / `claude` / `codex` / `gemini` / `custom` |
| model | 空 | 传给 agent 的模型名，需与 agent 自身配置一致；空 = agent 默认模型 |
| executable | 空 | CLI 可执行文件路径；空 = 从 `PATH` 查找 |
| timeout | `600` | 单次 agent 调用超时（秒） |
| attach_port | `0` | 仅 opencode：attach 到已运行的 `opencode serve` 端口，0 = 不启用 |
| command | 空 | 仅 custom：argv 模板，支持 `{project_dir}`、`{prompt}`；模板不含 `{prompt}` 时 prompt 追加为最后一个参数 |

### context

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| project_dir | 无（必填） | agent 的工作目录。`AGENTS.md` 为角色与铁律；`CLAUDE.md` / `GEMINI.md` 首次启动自动生成并指向 `AGENTS.md` |

### skills — 取证手册

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| enabled | `true` | 加载手册并注入 agent 上下文 |
| dir | `.opencode/skills` | 手册目录，相对路径基于 `context.project_dir`；加载其下一级子目录中的 `SKILL.md` |

详见 [取证手册指南](skills-guide.md)。

### channels — 渠道

| 渠道 | 凭据字段 | 渠道级白名单 | 说明 |
| --- | --- | --- | --- |
| `channels.dingtalk` | `enabled`、`client_id`、`client_secret` | — | Stream 长连接，无需公网地址 |
| `channels.feishu` | `enabled`、`app_id`、`app_secret` | `allow_chats`、`allow_users` | 长连接接收事件，无需公网地址；需 `pip install ".[feishu]"` |
| `channels.wecom` | `enabled`、`corp_id`、`secret`、`agent_id`、`token`、`aes_key`、`listen`、`callback_path` | `allow_chats`、`allow_users` | HTTP 回调，需公网 HTTPS 反向代理；需 `pip install ".[wecom]"` |

各平台应用创建步骤见 [渠道接入](channels.md)。

### security

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| allow_conversations | `[]` | 全局会话（群）白名单；空 = 不限制 |
| allow_senders | `[]` | 全局用户白名单；空 = 不限制 |
| deny_edit | `true` | 声明式约束（取证场景保持 true）。当前版本未做进程级强制隔离，实际约束来自手册与运行账号权限，见 [安全说明](security.md) |

### session / log / logging

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| session.db | `sqlite:///logbot.db` | 会话库，按「渠道 + 群 ID」隔离多会话；容器部署建议绝对路径，如 `sqlite:////app/data/logbot.db` |
| log.level | `INFO` | 控制台日志级别 |
| log.file | 空 | 兼容保留的落盘路径（5MB 轮转 ×3）；建议改用 `logging` 段 |
| logging.file | `logs/logbot.log` | 存在 `logging` 段即启用落盘；相对路径基于 `context.project_dir`；置空字符串 `""` 只用控制台 |
| logging.level | `INFO` | `DEBUG` / `INFO` / `WARNING` / `ERROR`，同时作用于控制台 |
| logging.max_bytes | `10485760` | 单文件上限（字节），超限滚动为 `.1` / `.2` … |
| logging.backup_count | `5` | 保留的轮转份数 |

### logsource — 日志源列表

所有类型通用：

| 字段 | 默认 | 说明 |
| --- | --- | --- |
| name | 类型名 | 来源名，展示在证据行与回复中 |
| type | 无（必填） | `local_dir` / `ssh_dir` / `http` / `oss_object` |
| fetch_mode | `sync` | `sync` / `async`（`async` 仅 `oss_object` 可用：设备日志异步回传） |
| timeout | `30` | 单次拉取超时（秒） |

各类型专有字段：

| 类型 | 字段 | 说明 |
| --- | --- | --- |
| local_dir | `path` | 本地日志根目录，递归扫描；配合 `pattern` |
| | `path_template` | 或用模板把标识映射到具体路径（`{identifier}` 占位，可含通配符） |
| | `pattern` | 文件名匹配，默认 `*` |
| | `encoding` | 日志文件编码，默认 `utf-8` |
| ssh_dir | `host`、`port`（22）、`username` | 远端主机与账号 |
| | `key_file` | 私钥路径（命令行 SSH 走密钥认证，`BatchMode=yes` 非交互） |
| | `remote_dir`、`pattern` | 远端日志目录与文件名通配（默认 `*`）；远端执行 `grep -n -F` 检索 |
| | `password` | 预留，当前不使用 |
| http | `url_template`（必填） | 请求地址，`{identifier}` 为检索标识 |
| | `method` | `GET`（默认）/ `POST`；`POST` 不带请求体，标识经 URL 注入 |
| | `headers` | 请求头映射，值可写 `${VAR}` |
| | `response_format` | `text`（整包按行切分，默认）/ `json`（字符串数组，或 `{"lines": [...]}`） |
| oss_object | `store` | `oss`（阿里云 OSS，默认）/ `local`（本地目录或 ossfs 挂载，零依赖） |
| | `path` | `store=local` 时的存储根目录 |
| | `bucket`、`endpoint`、`access_key_id`、`access_key_secret` | `store=oss` 时四项必填 |
| | `path_template` | 对象键模式，支持 glob 通配（`*` 可跨 `/`） |
| | `trigger_url`、`trigger_method` | 异步回传：下发上传指令的 webhook（`{identifier}` 占位，可选）；方法默认 `POST` |
| | `wait_timeout`（60）、`poll_interval`（3） | 等待对象落盘的最长秒数与轮询间隔 |

> 每条带检索标识的消息会对**全部**已配置日志源逐源拉取，证据块按来源汇总；单个日志源失败不影响其他来源。

## 4. 消息如何被解析

**检索标识**：从消息中切出 `[A-Za-z0-9_]` 连续片段，取「长度 ≥ 8 且至少含一个数字」的最长者（设备 SN、traceId、订单号都能命中；`2026-12-11`、`10:00:00` 这类时间写法不会被误吃）。取不到标识时走纯对话，不拉日志。

**时间窗**（相对日按 `Asia/Shanghai` 解析）：

| 写法 | 示例 | 窗口 |
| --- | --- | --- |
| 绝对日期 + 钟点区间 | `2026-12-11 10:00~11:00`、`2026/12/11 10:00-11:30:00` | 当天 10:00:00 ~ 11:00:00 |
| 相对日 + 钟点区间 | `昨天 09:00-12:00`、`今天下午 14:00-15:00` | 对应日期的钟点区间 |
| 相对日 + 时段词 | `今天下午`、`昨天上午`、`前天晚上` | 上午 06:00–12:00；中午 11:00–13:00；下午 12:00–18:00；晚上 18:00–23:59:59 |
| 相对日单独出现 | `昨天`、`前天` | 该日 00:00–23:59:59 |
| 未写时间 | — | 当天 00:00–24:00 |

- 区间分隔符支持 `~`、`-`、`—`、`至`、`到`；相对日支持 今天/今日、昨天/昨日、前天、大前天。
- 非法取值（13 月、25 时、起止逆序）视为未给出时间窗，回退到当天全天。
- 指定了时间窗时，行首无可解析时间戳的日志行会被跳过，跳过数量写入该来源的结果说明。
- 解析之后的拉取流程、逐源结果含义、没查到证据时怎么处理，见 [日志拉取与取证流程](forensics.md)。

示例：

```text
帮我看下 X100B240101A0001 今天下午为什么离线
查一下 2026-12-11 10:00~11:00 订单 202612110001 的下发失败原因
```
