"""logging 段测试：解析与默认值、相对路径解析、handler 接线参数、失败降级。

不触发真实文件 IO：RotatingFileHandler 与 basicConfig 一律打桩。
"""

import logging

import pytest

from logbot import cli
from logbot.config import build_config, load_config
from logbot.errors import ConfigError
from logbot.models import DEFAULT_LOG_BACKUP_COUNT, DEFAULT_LOG_MAX_BYTES


def _write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def _stub_file_handler(recorder):
    """替身 RotatingFileHandler：只记录构造参数，返回无 IO 的 StreamHandler。"""

    def factory(filename, maxBytes=None, backupCount=None, encoding=None):
        recorder.update(filename=filename, maxBytes=maxBytes, backupCount=backupCount)
        return logging.StreamHandler()

    return factory


def test_logging_section_defaults(tmp_path):
    """logging: {} 即启用，未给的键取默认值 10MB × 5、logs/logbot.log、INFO。"""
    path = _write(tmp_path, f"context:\n  project_dir: {tmp_path.as_posix()}\nlogging: {{}}\n")
    cfg = load_config(path)
    assert cfg.logging.enabled is True
    assert cfg.logging.file == "logs/logbot.log"
    assert cfg.logging.level == "INFO"
    assert cfg.logging.max_bytes == DEFAULT_LOG_MAX_BYTES == 10485760
    assert cfg.logging.backup_count == DEFAULT_LOG_BACKUP_COUNT == 5


def test_logging_section_custom_values(tmp_path):
    path = _write(
        tmp_path,
        f"""
context:
  project_dir: {tmp_path.as_posix()}
logging:
  file: /var/log/logbot/custom.log
  level: debug
  max_bytes: 2048
  backup_count: 9
""",
    )
    cfg = load_config(path)
    assert cfg.logging.enabled is True
    assert cfg.logging.file == "/var/log/logbot/custom.log"
    assert cfg.logging.level == "DEBUG"
    assert cfg.logging.max_bytes == 2048
    assert cfg.logging.backup_count == 9


def test_logging_section_absent_keeps_stdout(tmp_path):
    """整段未配置：enabled=False，不启用文件日志（保持 stdout 现状）。"""
    path = _write(tmp_path, f"context:\n  project_dir: {tmp_path.as_posix()}\n")
    cfg = load_config(path)
    assert cfg.logging.enabled is False


def test_logging_invalid_values_rejected(tmp_path):
    base = f"context:\n  project_dir: {tmp_path.as_posix()}\nlogging:\n"
    with pytest.raises(ConfigError, match="logging.level"):
        load_config(_write(tmp_path, base + "  level: verbose\n"))
    with pytest.raises(ConfigError, match="max_bytes"):
        load_config(_write(tmp_path, base + "  max_bytes: 0\n"))


def test_setup_logging_resolves_relative_path_and_params(tmp_path, monkeypatch):
    """相对路径基于 project_dir 解析；max_bytes/backup_count 原样传入 RotatingFileHandler。"""
    recorder: dict = {}
    monkeypatch.setattr(cli, "RotatingFileHandler", _stub_file_handler(recorder))
    captured: dict = {}
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: captured.update(kwargs))
    cli.setup_logging(
        "INFO", "logs/app.log", project_dir=tmp_path, max_bytes=2048, backup_count=4
    )
    assert recorder["filename"] == tmp_path / "logs" / "app.log"
    assert recorder["maxBytes"] == 2048
    assert recorder["backupCount"] == 4
    # 控制台 + 文件两个 handler
    assert len(captured["handlers"]) == 2


def test_setup_logging_absolute_path_kept(tmp_path, monkeypatch):
    """绝对路径不做拼接，直接交给 RotatingFileHandler。"""
    recorder: dict = {}
    monkeypatch.setattr(cli, "RotatingFileHandler", _stub_file_handler(recorder))
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: None)
    absolute = tmp_path / "abs.log"
    cli.setup_logging("INFO", str(absolute), project_dir=tmp_path)
    assert recorder["filename"] == absolute


def test_setup_logging_console_only_without_file(monkeypatch):
    """file 为空（logging 段未启用）：不创建 RotatingFileHandler，仅控制台。"""
    calls = []
    monkeypatch.setattr(cli, "RotatingFileHandler", lambda *a, **k: calls.append((a, k)))
    captured: dict = {}
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: captured.update(kwargs))
    cli.setup_logging("INFO", "")
    assert calls == []
    assert len(captured["handlers"]) == 1
    assert isinstance(captured["handlers"][0], logging.StreamHandler)


def test_setup_logging_degrades_when_file_unwritable(tmp_path, monkeypatch, caplog):
    """目录不可写等初始化失败：不崩溃、无文件 handler，仅控制台并输出 warning。"""

    def boom(filename, maxBytes=None, backupCount=None, encoding=None):
        raise PermissionError(13, "拒绝访问")

    monkeypatch.setattr(cli, "RotatingFileHandler", boom)
    monkeypatch.setattr(logging, "basicConfig", lambda **kwargs: None)
    with caplog.at_level(logging.WARNING, logger="logbot.cli"):
        cli.setup_logging("INFO", "logs/x.log", project_dir=tmp_path)  # 不应抛异常
    assert any("降级" in r.message for r in caplog.records)


def test_setup_from_config_prefers_logging_section(tmp_path, monkeypatch):
    """logging 段启用时：run/doctor 接线取 logging.*（级别大写归一）。"""
    cfg = build_config(
        {
            "context": {"project_dir": str(tmp_path)},
            "logging": {"file": "logs/x.log", "level": "warning", "max_bytes": 4096},
        }
    )
    recorded: dict = {}

    def record(level, file, **kw):
        recorded.update(level=level, file=file, **kw)

    monkeypatch.setattr(cli, "setup_logging", record)
    cli.setup_logging_from_config(cfg)
    assert recorded == {
        "level": "WARNING",
        "file": "logs/x.log",
        "project_dir": tmp_path,
        "max_bytes": 4096,
        "backup_count": DEFAULT_LOG_BACKUP_COUNT,
    }


def test_setup_from_config_falls_back_to_legacy_log(tmp_path, monkeypatch):
    """无 logging 段时：回退旧 log 段，并保持原轮转参数（5MB × 3）。"""
    cfg = build_config(
        {
            "context": {"project_dir": str(tmp_path)},
            "log": {"level": "debug", "file": "bot.log"},
        }
    )
    recorded: dict = {}

    def record(level, file, **kw):
        recorded.update(level=level, file=file, **kw)

    monkeypatch.setattr(cli, "setup_logging", record)
    cli.setup_logging_from_config(cfg)
    assert recorded["level"] == "DEBUG"
    assert recorded["file"] == "bot.log"
    assert recorded["max_bytes"] == 5 * 1024 * 1024
    assert recorded["backup_count"] == 3
