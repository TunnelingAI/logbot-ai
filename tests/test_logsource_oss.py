"""OSS 对象存储日志源测试：同步检索、异步回传等待、指令下发、存储后端与配置接线。"""

from __future__ import annotations

import asyncio
import urllib.error
from datetime import datetime
from pathlib import Path

import pytest

from logbot.config import build_config
from logbot.errors import ConfigError
from logbot.logsource import create_logsource
from logbot.logsource.http import HttpPayload
from logbot.logsource.oss import LocalObjectStore, OssObjectLogSource, build_object_store
from logbot.models import LogSourceConfig

IDENT = "X300B0000112233"
LOG_TEXT = "\n".join(
    [
        f"2026-12-11 09:00:00 INFO boot device={IDENT}",
        "2026-12-11 09:01:00 INFO heartbeat",
        f"2026-12-11 09:05:00 ERROR task failed device={IDENT} code=500",
    ]
)


class _FakeClock:
    """可推进的假时钟 + 记录调用参数的假 sleep。"""

    def __init__(self):
        self.now = 0.0
        self.sleeps: list[float] = []

    def __call__(self) -> float:
        return self.now

    def sleep(self, seconds: float) -> None:
        self.sleeps.append(seconds)
        self.now += seconds


class _FakeRequester:
    def __init__(self, error: Exception | None = None):
        self.error = error
        self.calls: list[tuple[str, str, dict[str, str], int]] = []

    def __call__(self, method: str, url: str, headers: dict[str, str], timeout: int):
        self.calls.append((method, url, dict(headers), timeout))
        if self.error is not None:
            raise self.error
        return HttpPayload(status=200, text="ok")


def _write_object(root: Path, key: str, text: str = LOG_TEXT) -> None:
    target = root / key
    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text(text, encoding="utf-8")


def _source(root: Path, clock: _FakeClock | None = None, **overrides) -> OssObjectLogSource:
    fields = {
        "name": "device",
        "type": "oss_object",
        "store": "local",
        "path": str(root),
        "timeout": 5,
        "wait_timeout": 10,
        "poll_interval": 3,
    }
    fields.update(overrides)
    store = LocalObjectStore(root)
    if clock is None:
        return OssObjectLogSource(LogSourceConfig(**fields), store=store)
    return OssObjectLogSource(
        LogSourceConfig(**fields), store=store, sleep=clock.sleep, clock=clock
    )


def test_sync_fetch_reads_matching_objects(tmp_path: Path):
    _write_object(tmp_path, f"2026-12-11/{IDENT}.log")

    result = _source(tmp_path, path_template=f"2026-12-11/{IDENT}.log").fetch(IDENT)

    assert result.ok and result.has_evidence
    assert [line.line_no for line in result.lines] == [1, 3]
    assert result.lines[0].file_path == f"2026-12-11/{IDENT}.log"
    assert result.scanned_files == 1


def test_glob_template_matches_multiple_objects(tmp_path: Path):
    _write_object(tmp_path, f"{IDENT}/part1.log", f"2026-12-11 09:00:00 hit {IDENT}\n")
    _write_object(tmp_path, f"{IDENT}/part2.log", f"2026-12-11 09:02:00 hit {IDENT}\n")
    _write_object(tmp_path, "other/keep.log", "noise\n")

    result = _source(tmp_path, path_template=f"{IDENT}/*.log").fetch(IDENT)

    assert result.ok and len(result.lines) == 2
    assert result.scanned_files == 2


def test_time_window_filters_objects(tmp_path: Path):
    _write_object(tmp_path, f"{IDENT}.log")

    result = _source(tmp_path, pattern="*.log").fetch(
        IDENT, datetime(2026, 12, 11, 9, 0), datetime(2026, 12, 11, 9, 1)
    )

    assert [line.line_no for line in result.lines] == [1]


def test_unsupported_placeholder_reports_failure(tmp_path: Path):
    result = _source(tmp_path, path_template="{sn}/{date}.log").fetch(IDENT)

    assert not result.ok
    assert "{date}" in result.reason


def test_no_object_reports_reason_in_sync_mode(tmp_path: Path):
    result = _source(tmp_path, pattern="*.log").fetch(IDENT)

    assert result.ok and not result.has_evidence
    assert "未找到匹配" in result.reason


def test_async_waits_until_object_lands(tmp_path: Path):
    clock = _FakeClock()

    def sleep(seconds: float) -> None:
        clock.sleep(seconds)
        if len(clock.sleeps) == 2:  # 第二次轮询前对象落盘
            _write_object(tmp_path, f"{IDENT}.log")

    source = OssObjectLogSource(
        LogSourceConfig(
            name="device",
            type="oss_object",
            store="local",
            path=str(tmp_path),
            fetch_mode="async",
            pattern="*.log",
            wait_timeout=10,
            poll_interval=3,
        ),
        store=LocalObjectStore(tmp_path),
        sleep=sleep,
        clock=clock,
    )

    result = source.fetch(IDENT)

    assert result.has_evidence
    assert clock.sleeps == [3, 3]


def test_async_timeout_reports_wait_seconds(tmp_path: Path):
    clock = _FakeClock()
    result = _source(tmp_path, clock, fetch_mode="async", pattern="*.log").fetch(IDENT)

    assert result.ok and not result.has_evidence
    assert "已等待 10 秒" in result.reason
    assert clock.sleeps == [3, 3, 3, 1]


def test_async_trigger_receives_rendered_url(tmp_path: Path):
    _write_object(tmp_path, f"{IDENT}.log")
    requester = _FakeRequester()
    source = _source(
        tmp_path,
        fetch_mode="async",
        trigger_url="http://device/upload?sn={identifier}",
        pattern="*.log",
    )
    source._requester = requester

    result = source.fetch(IDENT)

    assert result.has_evidence
    assert requester.calls == [("POST", f"http://device/upload?sn={IDENT}", {}, 5)]


def test_async_trigger_failure_still_searches(tmp_path: Path):
    _write_object(tmp_path, f"{IDENT}.log")
    requester = _FakeRequester(error=urllib.error.URLError("device offline"))
    source = _source(
        tmp_path, fetch_mode="async", trigger_url="http://device/upload", pattern="*.log"
    )
    source._requester = requester

    result = source.fetch(IDENT)

    assert result.has_evidence
    assert "上传指令下发失败" in result.reason


def test_read_error_is_recorded_not_fatal(tmp_path: Path):
    _write_object(tmp_path, f"{IDENT}.log")

    class _BrokenStore(LocalObjectStore):
        def read(self, key: str) -> bytes:
            raise OSError("object corrupted")

    source = OssObjectLogSource(
        LogSourceConfig(
            name="device",
            type="oss_object",
            store="local",
            path=str(tmp_path),
            pattern="*.log",
        ),
        store=_BrokenStore(tmp_path),
    )

    result = source.fetch(IDENT)

    assert result.ok and not result.has_evidence
    assert "读取失败 1 个对象" in result.reason


def test_object_key_traversal_is_rejected(tmp_path: Path):
    store = LocalObjectStore(tmp_path)

    with pytest.raises(ValueError, match="越界"):
        store.read("../../etc/passwd")


def test_fetch_async_entry_returns_same_result(tmp_path: Path):
    _write_object(tmp_path, f"{IDENT}.log")

    result = asyncio.run(_source(tmp_path, pattern="*.log").fetch_async(IDENT))

    assert result.has_evidence


def test_build_store_local_requires_path():
    with pytest.raises(ConfigError, match="path"):
        build_object_store(LogSourceConfig(name="d", type="oss_object", store="local"))


def test_build_store_oss_requires_credentials():
    with pytest.raises(ConfigError, match="bucket"):
        build_object_store(LogSourceConfig(name="d", type="oss_object", store="oss"))


def test_build_store_rejects_unknown_store():
    with pytest.raises(ConfigError, match="store 取值非法"):
        build_object_store(LogSourceConfig(name="d", type="oss_object", store="ftp"))


def test_create_logsource_dispatches_oss(tmp_path: Path):
    cfg = LogSourceConfig(name="d", type="oss_object", store="local", path=str(tmp_path))

    assert isinstance(create_logsource(cfg), OssObjectLogSource)


def test_config_parses_oss_source():
    config = build_config(
        {
            "context": {"project_dir": "C:/tmp"},
            "logsource": [
                {
                    "type": "oss_object",
                    "name": "device",
                    "store": "oss",
                    "bucket": "robot-logs",
                    "endpoint": "https://oss-cn-hangzhou.aliyuncs.com",
                    "access_key_id": "${OSS_KEY_ID}",
                    "access_key_secret": "${OSS_KEY_SECRET}",
                    "fetch_mode": "async",
                    "trigger_url": "http://device/upload?sn={identifier}",
                    "wait_timeout": 45,
                    "poll_interval": 5,
                }
            ]
        }
    )

    (cfg,) = config.logsources
    assert cfg.type == "oss_object"
    assert cfg.bucket == "robot-logs"
    assert cfg.fetch_mode == "async"
    assert cfg.wait_timeout == 45
    assert cfg.poll_interval == 5


def test_config_rejects_async_mode_on_non_oss_type():
    with pytest.raises(ConfigError, match="async"):
        build_config(
            {
                "context": {"project_dir": "C:/tmp"},
                "logsource": [{"type": "local_dir", "path": "/tmp", "fetch_mode": "async"}],
            }
        )


def test_config_rejects_missing_local_store_path():
    with pytest.raises(ConfigError, match="path"):
        build_config(
            {
                "context": {"project_dir": "C:/tmp"},
                "logsource": [{"type": "oss_object", "store": "local"}],
            }
        )
