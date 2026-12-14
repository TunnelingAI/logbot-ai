# 日志源开发指南

## 1. 取证管线

```text
群消息
  → 提取检索标识 + 时间窗（forensics.py）
  → collect_evidence：对全部已配置日志源逐源 fetch
  → 证据块（来源 / 文件 / 行号 / 时间戳）注入 prompt
  → agent 归因并输出结论
```

单个日志源出错不会中断编排：编排层会把任何异常兜底为一条失败结果。

## 2. 内置日志源

| type | 模式 | 检索方式 | 依赖 |
| --- | --- | --- | --- |
| `local_dir` | 同步 | 递归扫描目录或按 `path_template` 定位文件，本地逐行匹配 | 无 |
| `ssh_dir` | 同步 | 远端执行 `grep -n -F`，回传 `path:line_no:content` 后本地过滤时间窗 | 系统 `ssh` 命令 |
| `http` | 同步 | 按 `url_template` 请求接口，解析 `text` / `json` 响应 | 无（标准库 `urllib`） |
| `oss_object` | 同步 / 异步 | 按对象键模式列出对象并读取；异步模式先下发上传指令，再轮询等待对象落盘 | `store=oss` 需 `oss2` |

## 3. 适配器契约

所有适配器继承 `LogSource`（[base.py](../src/logbot/logsource/base.py)）并实现一个方法：

```python
def fetch(self, identifier: str, start: datetime | None = None, end: datetime | None = None) -> FetchResult: ...
```

- `start` / `end` 为 `None` 表示该侧不限制。
- **拉取类异常不得向上抛**，一律转为 `FetchResult(ok=False, reason=...)`。
- `ok=True` 且 `lines` 为空 = 拉取成功但无匹配，`reason` 说明扫描范围与原因。
- `LogLine.timestamp` 放行首时间戳原文；解析不出留空串。
- 时间窗过滤用共享的 `filter_by_window`，它会把无时间戳的行跳过并返回跳过数量，请写入 `reason`。
- 模板渲染用 `render_path_template`，只支持 `{identifier}`；返回的 leftover 非空时应报告"未支持的占位符"。
- 异步模式（`fetch_mode=async`）仅 `oss_object` 实现；其余适配器保持基类默认行为（抛 `NotImplementedError`），配置层已禁止给其他类型开启 `async`。

`FetchResult` 字段：`source`、`identifier`、`ok`、`lines`、`scanned_files`、`reason`。

> 管线通过 `asyncio.to_thread` 调用同步 `fetch`，所以适配器内的阻塞等待（如轮询）不会卡住事件循环；不要在 `fetch` 里再获取事件循环。

## 4. 新增一个日志源

以 `syslog_api` 为例。

**① 实现适配器** — `src/logbot/logsource/syslog_api.py`：

```python
from __future__ import annotations

from datetime import datetime

from logbot.logsource.base import (
    FetchResult,
    LogLine,
    LogSource,
    filter_by_window,
    parse_line_timestamp,
)


class SyslogApiLogSource(LogSource):
    source_type = "syslog_api"

    def __init__(self, cfg, query=None):
        super().__init__(cfg)
        self._query = query  # (identifier, start, end) -> [(path, line_no, text), ...]，可注入便于测试

    def fetch(self, identifier, start=None, end=None) -> FetchResult:
        try:
            rows = self._query(identifier, start, end)
        except Exception as e:  # 拉取类失败一律降级，不向上抛
            return FetchResult(source=self.name, identifier=identifier, ok=False, reason=f"接口查询失败: {e}")

        lines = []
        for path, line_no, text in rows:
            ts = parse_line_timestamp(text)
            lines.append(LogLine(self.name, path, line_no, ts.text if ts else "", text))

        kept, skipped = filter_by_window(lines, start, end)
        files = {line.file_path for line in kept} or {line.file_path for line in lines}
        if not kept:
            reason = f"接口返回 {len(lines)} 行，时间窗内无匹配"
            if skipped:
                reason += f"（{skipped} 行无时间戳被跳过）"
            return FetchResult(self.name, identifier, scanned_files=len(files), reason=reason)
        return FetchResult(self.name, identifier, lines=tuple(kept), scanned_files=len(files))
```

**② 注册类型** — `src/logbot/models.py` 的 `SUPPORTED_LOGSOURCE_TYPES` 加上 `"syslog_api"`。

**③ 配置解析与校验** — `src/logbot/config.py` 的 `_parse_logsource` 中为该类型校验必填字段、把字段写入 `LogSourceConfig`（新字段先在 `models.py` 的 `LogSourceConfig` 声明）。

**④ 注册工厂** — `src/logbot/logsource/__init__.py` 的 `_LOGSOURCES` 增加 `"syslog_api": SyslogApiLogSource`。

**⑤ 接入自检** — `src/logbot/doctor_checks.py` 新增 `check_syslog_api(cfg) -> list[CheckResult]`（只校验配置，不发请求），并在 `src/logbot/cli.py` 的 `_doctor` 中按 `source_cfg.type` 分发。

**⑥ 测试** — 不做真实网络/远端连接，注入 fake 依赖。参考：

| 参考 | 注入点 |
| --- | --- |
| [test_logsource_ssh.py](../tests/test_logsource_ssh.py) | 命令执行器 |
| [test_logsource_http.py](../tests/test_logsource_http.py) | HTTP 请求器 |
| [test_logsource_oss.py](../tests/test_logsource_oss.py) | 对象存储、请求器、时钟与 sleep |

用 `build_config({...})` 构造配置时必须带 `"context": {"project_dir": "C:/tmp"}`；测试里没有 pytest-asyncio，异步用例用 `asyncio.run(...)` 包装。

**⑦ 文档** — 在 [config.example.yaml](../config.example.yaml) 补一段示例，并更新 [配置说明](configuration.md) 的字段表。

## 5. 设计注意点

- **保持确定性**：标识与时间窗的提取是规则化的，不要在适配器里再引入模型调用。
- **来源可追溯**：`file_path` 用用户能看懂的位置（本地路径、`host:path`、URL、`bucket/key`），行号从 1 起。
- **失败原因写人话**：`reason` 会原样出现在"未取得证据"的回复里，说明是鉴权失败、超时、路径不存在还是无匹配。
- **对象存储是扁平命名空间**：`oss_object` 的键匹配用 `fnmatch`，`*` 可跨 `/`。
