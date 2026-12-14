"""日志源抽象基类：统一的日志拉取契约（同步 fetch + 异步模式接口位）。

约定「无证据不下结论」：拉取失败/无匹配不抛含糊异常，
统一返回 FetchResult（ok=False 带失败原因，或空行 + reason 说明扫描范围），
由上层显式转述给用户；只有配置/参数层面的错误才抛异常。

异步模式（fetch_async）用于设备 OSS 回传场景：下发上传指令 → 等待对象存储落盘
→ 再拉取，由 oss_object 适配器实现；同步适配器沿用基类默认实现。
"""

from __future__ import annotations

import abc
import re
from dataclasses import dataclass
from datetime import datetime

from logbot.models import LogSourceConfig

# 行首时间戳：2026-12-11 10:23:45 / 2026/12/11T10:23:45.123 / [2026-12-11 10:23:45,500]
_TS_PATTERN = re.compile(
    r"^\[?(\d{4})[-/](\d{1,2})[-/](\d{1,2})[ T]"
    r"(\d{1,2}):(\d{2}):(\d{2})(?:[.,](\d{1,6}))?"
)

# 路径模板中的占位符，如 {identifier}
_PLACEHOLDER_PATTERN = re.compile(r"\{([A-Za-z_][A-Za-z0-9_]*)\}")


@dataclass(frozen=True)
class LineTimestamp:
    """一行日志解析出的时间戳。"""

    text: str  # 时间戳原文（含 [ 前缀与毫秒部分）
    value: datetime  # 解析结果（ naive 本地时间）


@dataclass(frozen=True)
class LogLine:
    """一条匹配到的日志行（证据链最小单元）。"""

    source: str  # 来源名（logsource.name）
    file_path: str  # 文件路径（本地路径或远端路径）
    line_no: int  # 行号（1 起）
    timestamp: str  # 行首时间戳原文（解析不出为空串）
    content: str  # 行原文（不含换行符）


@dataclass(frozen=True)
class FetchResult:
    """一次拉取的结构化结果。

    ok=False 表示拉取本身失败（目录缺失、远端命令出错等），reason 给出原因；
    ok=True 且 lines 为空表示拉取成功但无匹配，reason 说明扫描范围。
    """

    source: str
    identifier: str
    ok: bool = True
    lines: tuple[LogLine, ...] = ()
    scanned_files: int = 0  # 扫描过的文件数（ssh 为命中过标识的文件数）
    reason: str = ""  # 失败原因或空结果说明

    @property
    def has_evidence(self) -> bool:
        """是否拿到了证据行（「无证据不下结论」的判据）。"""
        return self.ok and bool(self.lines)


class LogSource(abc.ABC):
    """所有日志源适配器的基类。"""

    source_type: str = "logsource"  # 与 logsource.type 配置值一致

    def __init__(self, cfg: LogSourceConfig):
        self.cfg = cfg
        self.name = cfg.name or self.source_type  # 证据行里的来源名
        self.encoding = cfg.encoding or "utf-8"

    @abc.abstractmethod
    def fetch(
        self,
        identifier: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> FetchResult:
        """同步拉取：在 [start, end] 时间窗内检索含 identifier 的日志行。

        start/end 为 None 表示该侧不限制；指定了时间窗时，
        行首无时间戳的行会被跳过（跳过数量写入 FetchResult.reason）。
        """

    async def fetch_async(
        self,
        identifier: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> FetchResult:
        """异步模式：设备 OSS 回传流程，仅 oss_object 适配器实现。"""
        raise NotImplementedError(
            f"日志源 {self.name} 不支持异步模式（fetch_mode=async 仅 oss_object 可用）"
        )


def parse_line_timestamp(content: str) -> LineTimestamp | None:
    """从行首解析常见格式的时间戳；解析不出返回 None（不抛异常）。"""
    m = _TS_PATTERN.match(content.lstrip())
    if not m:
        return None
    year, month, day, hour, minute, second, frac = m.groups()
    try:
        value = datetime(int(year), int(month), int(day), int(hour), int(minute), int(second))
    except ValueError:  # 如 2026-13-40 这类非法日期
        return None
    if frac:
        value = value.replace(microsecond=int(frac.ljust(6, "0")))
    return LineTimestamp(text=m.group(0), value=value)


def render_path_template(template: str, identifier: str) -> tuple[str, list[str]]:
    """把模板中的 {identifier} 替换为检索标识，返回（结果, 未支持的占位符列表）。

    未支持的占位符（如 {date}）不会被替换，由调用方显式报告失败原因。
    """
    rendered = template.replace("{identifier}", identifier)
    leftover = sorted(set(_PLACEHOLDER_PATTERN.findall(rendered)))
    return rendered, leftover


def filter_by_window(
    lines: list[LogLine],
    start: datetime | None,
    end: datetime | None,
) -> tuple[list[LogLine], int]:
    """按时间窗过滤日志行，返回（保留行, 因无时间戳被跳过的行数）。

    时间取 LogLine.timestamp 原文重新解析；未指定时间窗时原样返回。
    """
    if start is None and end is None:
        return lines, 0
    kept: list[LogLine] = []
    skipped = 0
    for line in lines:
        ts = parse_line_timestamp(line.timestamp) if line.timestamp else None
        if ts is None:
            skipped += 1
            continue
        if start is not None and ts.value < start:
            continue
        if end is not None and ts.value > end:
            continue
        kept.append(line)
    return kept, skipped
