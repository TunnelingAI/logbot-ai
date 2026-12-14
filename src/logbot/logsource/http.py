"""HTTP 日志源：从 HTTP(S) 接口拉取日志文本，按标识 + 时间窗匹配日志行。

适用场景：内部日志查询 API、对象存储直链、日志平台的原始文本接口。
不引入新依赖：默认用标准库 urllib 发请求；测试注入 fake requester 覆盖解析与容错，
不做真实网络请求。
"""

from __future__ import annotations

import json
import urllib.error
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime

from logbot.logsource.base import (
    FetchResult,
    LogLine,
    LogSource,
    filter_by_window,
    parse_line_timestamp,
    render_path_template,
)
from logbot.models import LogSourceConfig

# 请求器契约：(method, url, headers, timeout) → HttpPayload；网络/HTTP 层失败抛 urllib.error.*
Requester = Callable[[str, str, dict[str, str], int], "HttpPayload"]


@dataclass(frozen=True)
class HttpPayload:
    """一次 HTTP 响应的有效载荷（状态码 + 已解码文本）。"""

    status: int
    text: str


def urllib_requester(method: str, url: str, headers: dict[str, str], timeout: int) -> HttpPayload:
    """默认请求器：标准库 urllib，按 method 发请求并读出文本（非 2xx 由 urlopen 抛 HTTPError）。"""
    req = urllib.request.Request(url, headers=headers, method=method.upper())
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        body = resp.read()
    return HttpPayload(status=resp.status, text=body.decode("utf-8", "replace"))


class HttpLogSource(LogSource):
    """HTTP 日志源适配器（type=http）。

    `url_template` 支持 `{identifier}` 占位，渲染后直接请求（GET 或 POST）；
    响应体按 `response_format` 解析为日志行：
    - text（默认）：整个响应体按行切分；
    - json：接受字符串数组，或含 `lines` 字段的对象（`{"lines": [...]}`）。
    行号取「响应体内第几行」，证据行的 file_path 为渲染后的 URL。
    """

    source_type = "http"

    def __init__(self, cfg: LogSourceConfig, requester: Requester | None = None):
        super().__init__(cfg)
        self._requester = requester or urllib_requester

    def fetch(
        self,
        identifier: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> FetchResult:
        if not identifier:
            return FetchResult(self.name, identifier, ok=False, reason="检索标识为空，无法拉取")
        if not self.cfg.url_template:
            return FetchResult(self.name, identifier, ok=False, reason="未配置 url_template")
        url, leftover = render_path_template(self.cfg.url_template, identifier)
        if leftover:
            names = ", ".join(f"{{{name}}}" for name in leftover)
            return FetchResult(
                self.name,
                identifier,
                ok=False,
                reason=f"url_template 含未支持的占位符: {names}（当前仅支持 {{identifier}}）",
            )
        try:
            payload = self._requester(
                self.cfg.method or "GET", url, dict(self.cfg.headers), self.cfg.timeout
            )
        except urllib.error.HTTPError as e:
            return FetchResult(
                self.name,
                identifier,
                ok=False,
                reason=f"日志接口返回 HTTP {e.code}（{e.reason}）",
            )
        except urllib.error.URLError as e:
            return FetchResult(
                self.name,
                identifier,
                ok=False,
                reason=f"日志接口不可达: {e.reason}",
            )
        except TimeoutError:
            return FetchResult(
                self.name,
                identifier,
                ok=False,
                reason=f"日志接口请求超时（超过 {self.cfg.timeout} 秒）",
            )
        except OSError as e:
            return FetchResult(self.name, identifier, ok=False, reason=f"日志接口请求失败: {e}")

        body_lines, failure = self._parse_payload(payload)
        if failure is not None:
            return FetchResult(self.name, identifier, ok=False, reason=failure)

        matches: list[LogLine] = []
        for line_no, content in enumerate(body_lines, 1):
            if identifier not in content:
                continue
            ts = parse_line_timestamp(content)
            matches.append(
                LogLine(
                    source=self.name,
                    file_path=url,
                    line_no=line_no,
                    timestamp=ts.text if ts else "",
                    content=content,
                )
            )

        kept, skipped_no_ts = filter_by_window(matches, start, end)
        reason = ""
        if not kept:
            reason = self._empty_reason(identifier, len(body_lines), len(matches), skipped_no_ts)
        return FetchResult(
            source=self.name,
            identifier=identifier,
            ok=True,
            lines=tuple(kept),
            scanned_files=1,
            reason=reason,
        )

    def _parse_payload(self, payload: HttpPayload) -> tuple[list[str], str | None]:
        """把响应体解析为日志行；失败时返回 (空列表, 原因)。"""
        if (self.cfg.response_format or "text").lower() == "json":
            try:
                data = json.loads(payload.text)
            except json.JSONDecodeError as e:
                return [], f"日志接口返回非法 JSON（第 {e.lineno} 行第 {e.colno} 列）"
            return _lines_from_json(data)
        return payload.text.splitlines(), None

    def _empty_reason(
        self, identifier: str, total: int, matched: int, skipped_no_ts: int
    ) -> str:
        """空结果的显式原因说明（无证据不下结论）。"""
        if total == 0:
            return "日志接口返回空响应体"
        if matched == 0:
            return f"日志接口返回 {total} 行，未发现含 '{identifier}' 的行"
        if skipped_no_ts == matched:
            return (
                f"日志接口返回 {total} 行，命中含 '{identifier}' 的 {matched} 行，"
                "但行首均无时间戳，无法纳入时间窗过滤"
            )
        return (
            f"日志接口返回 {total} 行，命中 {matched} 行；"
            f"时间窗过滤后剩余 0 行（无时间戳跳过 {skipped_no_ts} 行，其余超出窗口）"
        )


def _lines_from_json(data: object) -> tuple[list[str], str | None]:
    """从 JSON 载荷提取日志行：支持字符串数组，或含 lines 字段的对象。"""
    if isinstance(data, list):
        return _stringify(data), None
    if isinstance(data, dict):
        lines = data.get("lines")
        if isinstance(lines, list):
            return _stringify(lines), None
        return [], "日志接口 JSON 缺少 lines 数组字段"
    return [], "日志接口 JSON 结构不符合预期（应为数组或含 lines 字段的对象）"


def _stringify(items: list) -> list[str]:
    """JSON 行元素统一转成字符串（非字符串元素序列化，便于按标识检索）。"""
    return [
        item if isinstance(item, str) else json.dumps(item, ensure_ascii=False) for item in items
    ]
