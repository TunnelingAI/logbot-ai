"""本地目录日志源：递归扫描目录/模板文件，按标识 + 时间窗匹配日志行。"""

from __future__ import annotations

import glob as globlib
import os
from datetime import datetime
from pathlib import Path

from logbot.logsource.base import (
    FetchResult,
    LogLine,
    LogSource,
    filter_by_window,
    parse_line_timestamp,
    render_path_template,
)


class LocalDirLogSource(LogSource):
    """本地目录适配器（type=local_dir）。

    两种定位方式（都配置时 path_template 优先）：
    - path + pattern：递归扫描目录下匹配 pattern 的文件（pattern 默认 *）；
    - path_template：占位符模板（{identifier} 为检索标识）解析候选文件，
      结果可含 glob 通配符（如 /var/log/{identifier}/app*.log）。
    """

    source_type = "local_dir"

    def fetch(
        self,
        identifier: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> FetchResult:
        files, failure = self._resolve_files(identifier)
        if failure is not None:
            return FetchResult(self.name, identifier, ok=False, reason=failure)

        matches: list[LogLine] = []
        read_errors: list[str] = []
        scanned = 0
        for path in files:
            try:
                with path.open("r", encoding=self.encoding, errors="replace") as fh:
                    for line_no, raw in enumerate(fh, 1):
                        content = raw.rstrip("\r\n")
                        if identifier not in content:
                            continue
                        ts = parse_line_timestamp(content)
                        matches.append(
                            LogLine(
                                source=self.name,
                                file_path=str(path),
                                line_no=line_no,
                                timestamp=ts.text if ts else "",
                                content=content,
                            )
                        )
            except OSError as e:
                read_errors.append(f"{path}: {e}")
                continue
            scanned += 1

        kept, skipped_no_ts = filter_by_window(matches, start, end)
        reason = ""
        if not kept:
            reason = self._empty_reason(identifier, scanned, len(matches), skipped_no_ts)
        if read_errors:
            reason = (reason + "；" if reason else "") + "读取失败: " + "; ".join(read_errors)
        return FetchResult(
            source=self.name,
            identifier=identifier,
            ok=True,
            lines=tuple(kept),
            scanned_files=scanned,
            reason=reason,
        )

    def _resolve_files(self, identifier: str) -> tuple[list[Path], str | None]:
        """解析候选文件列表；失败时返回 (空列表, 原因)。"""
        if self.cfg.path_template:
            rendered, leftover = render_path_template(self.cfg.path_template, identifier)
            if leftover:
                names = ", ".join(f"{{{name}}}" for name in leftover)
                return [], (
                    f"path_template 含未支持的占位符: {names}"
                    f"（当前仅支持 {{identifier}}）"
                )
            found = sorted(globlib.glob(os.path.expanduser(rendered), recursive=True))
            files = [Path(p) for p in found if Path(p).is_file()]
            if not files:
                return [], f"path_template 未匹配到任何文件: {rendered}"
            return files, None

        root = Path(os.path.expanduser(self.cfg.path))
        if not root.is_dir():
            return [], f"日志目录不存在: {root}"
        pattern = self.cfg.pattern or "*"
        files = sorted(p for p in root.rglob(pattern) if p.is_file())
        if not files:
            return [], f"目录 {root} 下未找到匹配 {pattern} 的文件"
        return files, None

    def _empty_reason(
        self, identifier: str, scanned: int, matched: int, skipped_no_ts: int
    ) -> str:
        """空结果的显式原因说明（无证据不下结论）。"""
        if scanned == 0:
            return "没有可扫描的文件"
        if matched == 0:
            return f"扫描 {scanned} 个文件，未发现含 '{identifier}' 的行"
        if skipped_no_ts == matched:
            return (
                f"扫描 {scanned} 个文件，命中含 '{identifier}' 的 {matched} 行，"
                "但行首均无时间戳，无法纳入时间窗过滤"
            )
        return (
            f"扫描 {scanned} 个文件，命中 {matched} 行；"
            f"时间窗过滤后剩余 0 行（无时间戳跳过 {skipped_no_ts} 行，其余超出窗口）"
        )
