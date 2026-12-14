"""OSS 对象存储日志源：设备终端日志「异步回传」场景。

设备日志不在服务器上，需要设备先把日志上传到对象存储（OSS）。
`fetch_mode=async` 时的完整流程：
  1. 下发上传指令（trigger_url，可选）→ 2. 轮询等待对象落盘 → 3. 下载检索 → 4. 时间窗过滤
`fetch_mode=sync` 时跳过前两步，只检索对象存储中已存在的对象。

存储后端可插拔：
  - local：本地目录当对象存储（兼容 ossfs 挂载、NFS），零依赖；
  - oss：阿里云 OSS 官方 SDK（可选依赖 oss2，`pip install 'logbot-ai[oss]'`）。
"""

from __future__ import annotations

import abc
import asyncio
import fnmatch
import os
import time
import urllib.error
from collections.abc import Callable
from datetime import datetime
from pathlib import Path

from logbot.errors import ConfigError
from logbot.logsource.base import (
    FetchResult,
    LogLine,
    LogSource,
    filter_by_window,
    parse_line_timestamp,
    render_path_template,
)
from logbot.logsource.http import Requester, urllib_requester
from logbot.models import SUPPORTED_STORE_TYPES, LogSourceConfig


class ObjectStore(abc.ABC):
    """对象存储抽象：list_keys 返回全部对象键，read 读取对象字节。"""

    @abc.abstractmethod
    def list_keys(self) -> list[str]:
        """列出存储中的全部对象键（posix 风格相对路径）。"""

    @abc.abstractmethod
    def read(self, key: str) -> bytes:
        """读取单个对象的全部字节。"""


class LocalObjectStore(ObjectStore):
    """本地目录当对象存储：兼容 ossfs 挂载与离线复现，零依赖。"""

    def __init__(self, root: Path):
        self._root = Path(root)

    def list_keys(self) -> list[str]:
        if not self._root.is_dir():
            return []
        return sorted(
            p.relative_to(self._root).as_posix() for p in self._root.rglob("*") if p.is_file()
        )

    def read(self, key: str) -> bytes:
        target = (self._root / key).resolve()
        if not target.is_relative_to(self._root.resolve()):
            raise ValueError(f"对象键越界（超出存储根目录）: {key}")
        return target.read_bytes()


class OssObjectStore(ObjectStore):
    """阿里云 OSS / S3 兼容存储：依赖可选包 oss2。"""

    def __init__(self, bucket: str, endpoint: str, access_key_id: str, access_key_secret: str):
        try:
            import oss2
        except ImportError as e:
            raise ConfigError(
                "OSS 日志源需要可选依赖 oss2，请先安装: pip install 'logbot-ai[oss]'"
            ) from e
        auth = oss2.Auth(access_key_id, access_key_secret)
        self._oss2 = oss2
        self._bucket = oss2.Bucket(auth, endpoint, bucket)

    def list_keys(self) -> list[str]:
        return [obj.key for obj in self._oss2.ObjectIterator(self._bucket)]

    def read(self, key: str) -> bytes:
        return self._bucket.get_object(key).read()


def build_object_store(cfg: LogSourceConfig) -> ObjectStore:
    """按配置构造存储后端；缺必填项或缺少可选依赖时抛 ConfigError。"""
    store = (cfg.store or "oss").strip().lower()
    if store == "local":
        if not cfg.path:
            raise ConfigError(f"日志源 {cfg.name}（oss_object/local）必须配置 path 作为存储根目录")
        return LocalObjectStore(Path(os.path.expanduser(cfg.path)))
    if store == "oss":
        missing = [
            label
            for label, value in (
                ("bucket", cfg.bucket),
                ("endpoint", cfg.endpoint),
                ("access_key_id", cfg.access_key_id),
                ("access_key_secret", cfg.access_key_secret),
            )
            if not value
        ]
        if missing:
            raise ConfigError(
                f"日志源 {cfg.name}（oss_object/oss）缺少必填配置: {', '.join(missing)}"
            )
        return OssObjectStore(cfg.bucket, cfg.endpoint, cfg.access_key_id, cfg.access_key_secret)
    raise ConfigError(
        f"日志源 {cfg.name} 的 store 取值非法: {store}"
        f"（可选 {'/'.join(SUPPORTED_STORE_TYPES)}）"
    )


class OssObjectLogSource(LogSource):
    """OSS 对象存储日志源适配器（type=oss_object）。

    对象定位：`path_template` 渲染后的完整对象键模式（支持 glob 通配），
    未配置时用 `pattern`（默认 `*`）匹配全部对象键。
    """

    source_type = "oss_object"

    def __init__(
        self,
        cfg: LogSourceConfig,
        store: ObjectStore | None = None,
        requester: Requester | None = None,
        sleep: Callable[[float], None] = time.sleep,
        clock: Callable[[], float] = time.monotonic,
    ):
        super().__init__(cfg)
        self._store = store or build_object_store(cfg)
        self._requester = requester or urllib_requester
        self._sleep = sleep
        self._clock = clock

    def fetch(
        self,
        identifier: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> FetchResult:
        if not identifier:
            return FetchResult(self.name, identifier, ok=False, reason="检索标识为空，无法拉取")
        pattern, failure = self._key_pattern(identifier)
        if failure is not None:
            return FetchResult(self.name, identifier, ok=False, reason=failure)

        warnings = ""
        waited = False
        if self.cfg.fetch_mode == "async":
            warnings = self._trigger_upload(identifier)
            keys = self._wait_for_keys(pattern)
            waited = True
        else:
            keys = self._match_keys(pattern)

        if not keys:
            return FetchResult(
                source=self.name,
                identifier=identifier,
                ok=True,
                reason=self._no_object_reason(pattern, waited, warnings),
            )

        matches: list[LogLine] = []
        read_errors: list[str] = []
        scanned = 0
        for key in keys:
            try:
                raw = self._store.read(key)
            except Exception as e:  # 单个对象读取失败不拖垮整源，记录后继续
                read_errors.append(f"{key}: {e}")
                continue
            text = raw.decode(self.encoding, "replace")
            for line_no, content in enumerate(text.splitlines(), 1):
                if identifier not in content:
                    continue
                ts = parse_line_timestamp(content)
                matches.append(
                    LogLine(
                        source=self.name,
                        file_path=self._display_path(key),
                        line_no=line_no,
                        timestamp=ts.text if ts else "",
                        content=content,
                    )
                )
            scanned += 1

        kept, skipped_no_ts = filter_by_window(matches, start, end)
        reason = ""
        if not kept:
            reason = self._empty_reason(identifier, scanned, len(matches), skipped_no_ts)
        if read_errors:
            detail = "; ".join(read_errors)
            reason = (reason + "；" if reason else "") + (
                f"读取失败 {len(read_errors)} 个对象: {detail}"
            )
        if warnings:
            reason = (reason + "；" if reason else "") + warnings
        return FetchResult(
            source=self.name,
            identifier=identifier,
            ok=True,
            lines=tuple(kept),
            scanned_files=scanned,
            reason=reason,
        )

    async def fetch_async(
        self,
        identifier: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> FetchResult:
        """异步模式原生入口：轮询等待会阻塞线程，故整体放到工作线程执行。"""
        return await asyncio.to_thread(self.fetch, identifier, start, end)

    def _key_pattern(self, identifier: str) -> tuple[str, str | None]:
        """解析对象键匹配模式；失败时返回 (空串, 原因)。"""
        if self.cfg.path_template:
            rendered, leftover = render_path_template(self.cfg.path_template, identifier)
            if leftover:
                names = ", ".join(f"{{{name}}}" for name in leftover)
                return "", f"path_template 含未支持的占位符: {names}（当前仅支持 {{identifier}}）"
            return rendered, None
        return self.cfg.pattern or "*", None

    def _match_keys(self, pattern: str) -> list[str]:
        """按 glob 模式筛选对象键（对象存储是扁平命名空间，* 可跨 / 匹配）。"""
        return [key for key in self._store.list_keys() if fnmatch.fnmatchcase(key, pattern)]

    def _wait_for_keys(self, pattern: str) -> list[str]:
        """轮询等待对象落盘，直到命中或超出 wait_timeout。"""
        deadline = self._clock() + self.cfg.wait_timeout
        while True:
            keys = self._match_keys(pattern)
            if keys:
                return keys
            remaining = deadline - self._clock()
            if remaining <= 0:
                return []
            self._sleep(min(self.cfg.poll_interval, remaining))

    def _trigger_upload(self, identifier: str) -> str:
        """下发上传指令；失败不中断检索，返回需要并入结果的告警文案（成功返回空串）。"""
        if not self.cfg.trigger_url:
            return ""
        url, leftover = render_path_template(self.cfg.trigger_url, identifier)
        if leftover:
            names = ", ".join(f"{{{name}}}" for name in leftover)
            return f"上传指令未下发（trigger_url 含未支持的占位符: {names}）"
        try:
            self._requester(self.cfg.trigger_method or "POST", url, {}, self.cfg.timeout)
        except urllib.error.HTTPError as e:
            return f"上传指令下发失败（HTTP {e.code}），继续检索已有对象"
        except (urllib.error.URLError, TimeoutError, OSError) as e:
            return f"上传指令下发失败（{e}），继续检索已有对象"
        return ""

    def _display_path(self, key: str) -> str:
        """证据行的来源路径：带 bucket 前缀，便于人工复核。"""
        return f"{self.cfg.bucket}/{key}" if self.cfg.bucket else key

    def _no_object_reason(self, pattern: str, waited: bool, warnings: str) -> str:
        """对象存储中没找到匹配对象时的显式原因。"""
        if waited:
            reason = (
                f"已等待 {self.cfg.wait_timeout} 秒，对象存储中仍未出现匹配 {pattern} 的对象"
                "（设备可能离线，或尚未完成上传）"
            )
        else:
            reason = f"对象存储中未找到匹配 {pattern} 的对象"
        return f"{reason}；{warnings}" if warnings else reason

    def _empty_reason(
        self, identifier: str, scanned: int, matched: int, skipped_no_ts: int
    ) -> str:
        """有对象但无证据时的显式原因说明（无证据不下结论）。"""
        if scanned == 0:
            return "对象存储中没有可读取的日志对象"
        if matched == 0:
            return f"读取 {scanned} 个日志对象，未发现含 '{identifier}' 的行"
        if skipped_no_ts == matched:
            return (
                f"读取 {scanned} 个日志对象，命中含 '{identifier}' 的 {matched} 行，"
                "但行首均无时间戳，无法纳入时间窗过滤"
            )
        return (
            f"读取 {scanned} 个日志对象，命中 {matched} 行；"
            f"时间窗过滤后剩余 0 行（无时间戳跳过 {skipped_no_ts} 行，其余超出窗口）"
        )
