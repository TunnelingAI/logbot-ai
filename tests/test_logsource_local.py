"""本地目录日志源测试：递归扫描、模板占位符、时间窗、空结果与失败原因。"""

import asyncio
from datetime import datetime
from pathlib import Path

import pytest

from logbot.errors import ConfigError
from logbot.logsource import LocalDirLogSource, create_logsource
from logbot.logsource.base import LogSource
from logbot.models import LogSourceConfig


def _make(tmp_path, files: dict[str, str]) -> None:
    """按相对路径在 tmp_path 下造日志文件。"""
    for rel, text in files.items():
        p = tmp_path / rel
        p.parent.mkdir(parents=True, exist_ok=True)
        p.write_text(text, encoding="utf-8")


def _source(tmp_path, **overrides) -> LocalDirLogSource:
    cfg = LogSourceConfig(name="server-local", type="local_dir", path=str(tmp_path), **overrides)
    return LocalDirLogSource(cfg)


def test_recursive_scan_matches_across_files(tmp_path):
    """递归扫描多目录多文件，返回带路径+行号的匹配行；所有文件都计入扫描数。"""
    _make(
        tmp_path,
        {
            "app/a.log": (
                "2026-12-11 10:00:00 INFO start\n"
                "2026-12-11 10:01:00 INFO sn=X100B123 ok\n"
            ),
            "app/sub/b.log": "no match here\nsn=X100B123 retry\n",
            "app/readme.txt": "sn=X100B123 in txt\n",
        },
    )
    result = _source(tmp_path).fetch("X100B123")
    assert result.ok and result.has_evidence
    assert result.source == "server-local"
    assert result.scanned_files == 3
    assert [(line.file_path, line.line_no) for line in result.lines] == [
        (str(tmp_path / "app" / "a.log"), 2),
        (str(tmp_path / "app" / "readme.txt"), 1),
        (str(tmp_path / "app" / "sub" / "b.log"), 2),
    ]
    assert result.lines[0].timestamp == "2026-12-11 10:01:00"
    assert "X100B123" in result.lines[0].content


def test_pattern_limits_scan_scope(tmp_path):
    """pattern 限定扫描范围：.txt 不进扫描。"""
    _make(tmp_path, {"a.log": "id-1\n", "a.txt": "id-1\n"})
    result = _source(tmp_path, pattern="*.log").fetch("id-1")
    assert result.scanned_files == 1
    assert result.lines[0].file_path == str(tmp_path / "a.log")


def test_path_template_placeholder(tmp_path):
    """path_template 的 {identifier} 替换为检索标识后定位文件；换标识显式报无文件。"""
    _make(tmp_path, {"logs/X100B123/app.log": "row for X100B123\n"})
    cfg = LogSourceConfig(
        name="tpl",
        type="local_dir",
        path_template=str(tmp_path / "logs" / "{identifier}" / "app.log"),
    )
    result = LocalDirLogSource(cfg).fetch("X100B123")
    assert result.has_evidence
    assert result.lines[0].file_path == str(tmp_path / "logs" / "X100B123" / "app.log")
    assert result.lines[0].line_no == 1

    miss = LocalDirLogSource(cfg).fetch("X999Z")
    assert not miss.ok and not miss.lines  # 标识对应的路径不存在 = 拉取失败（显式原因）
    assert "未匹配到任何文件" in miss.reason


def test_path_template_glob_multiple_files(tmp_path):
    """模板可含通配符，多文件命中按路径排序聚合。"""
    _make(tmp_path, {"rotate/x.part2.log": "hit\n", "rotate/x.part1.log": "hit\n"})
    cfg = LogSourceConfig(type="local_dir", path_template=str(tmp_path / "rotate" / "x.part*.log"))
    result = LocalDirLogSource(cfg).fetch("hit")
    assert result.scanned_files == 2
    assert [Path(line.file_path).name for line in result.lines] == ["x.part1.log", "x.part2.log"]


def test_path_template_unknown_placeholder_explicit_failure(tmp_path):
    """模板含未支持占位符（如 {date}）→ 拉取失败并点名占位符，不含糊。"""
    cfg = LogSourceConfig(type="local_dir", path_template=str(tmp_path / "{date}" / "app.log"))
    result = LocalDirLogSource(cfg).fetch("X100B123")
    assert not result.ok
    assert "{date}" in result.reason
    assert "{identifier}" in result.reason


def test_time_window_filters_by_line_timestamp(tmp_path):
    """时间窗按行首时间戳过滤，窗口外的行被排除。"""
    text = "\n".join(
        [
            "2026-12-11 10:00:00 id=abc early",
            "2026-12-11 10:30:00 id=abc inside",
            "2026-12-11 11:00:00 id=abc late",
        ]
    )
    _make(tmp_path, {"app.log": text})
    hit = _source(tmp_path).fetch(
        "id=abc",
        start=datetime(2026, 12, 11, 10, 15),
        end=datetime(2026, 12, 11, 10, 45),
    )
    assert len(hit.lines) == 1
    assert hit.lines[0].line_no == 2
    assert hit.lines[0].timestamp == "2026-12-11 10:30:00"


def test_window_skips_lines_without_timestamp(tmp_path):
    """指定时间窗时无时间戳的匹配行被跳过；不给时间窗则全量返回。"""
    _make(tmp_path, {"app.log": "2026-12-11 10:30:00 id=abc with ts\nid=abc no ts\n"})
    src = _source(tmp_path)
    windowed = src.fetch("id=abc", start=datetime(2026, 12, 11, 0, 0))
    assert len(windowed.lines) == 1
    assert windowed.lines[0].timestamp != ""
    bare = src.fetch("id=abc")
    assert len(bare.lines) == 2
    assert bare.lines[1].timestamp == ""


def test_no_match_returns_empty_with_reason(tmp_path):
    """无匹配：ok=True、无证据行，原因带标识与扫描文件数。"""
    _make(tmp_path, {"a.log": "hello\n"})
    result = _source(tmp_path).fetch("ghost-id")
    assert result.ok and not result.has_evidence
    assert result.lines == ()
    assert "ghost-id" in result.reason
    assert "1 个文件" in result.reason


def test_missing_dir_explicit_failure(tmp_path):
    """目录不存在：ok=False，原因明确指向路径。"""
    cfg = LogSourceConfig(type="local_dir", path=str(tmp_path / "nope"))
    result = LocalDirLogSource(cfg).fetch("any")
    assert not result.ok
    assert "目录不存在" in result.reason


def test_encoding_parameter(tmp_path):
    """encoding 配置生效：gbk 文件按 gbk 解码出中文原文。"""
    p = tmp_path / "gbk.log"
    p.write_text("2026-12-11 10:00:00 编码测试 sn=GBK001\n", encoding="gbk")
    cfg = LogSourceConfig(type="local_dir", path=str(tmp_path), encoding="gbk")
    result = LocalDirLogSource(cfg).fetch("GBK001")
    assert result.has_evidence
    assert "编码测试" in result.lines[0].content


def test_factory_dispatch_and_unknown_type(tmp_path):
    """工厂按 type 分发；未知/规划中 type 报错清晰；异步模式为接口位。"""
    cfg = LogSourceConfig(type="local_dir", path=str(tmp_path))
    assert isinstance(create_logsource(cfg), LogSource)
    assert isinstance(create_logsource(cfg), LocalDirLogSource)
    with pytest.raises(ConfigError, match="不支持的 logsource.type"):
        create_logsource(LogSourceConfig(type="kafka"))
    with pytest.raises(ConfigError, match="规划中"):
        create_logsource(LogSourceConfig(type="oss_object"))
    with pytest.raises(NotImplementedError, match="异步模式"):
        asyncio.run(create_logsource(cfg).fetch_async("x"))
