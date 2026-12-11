"""SSH 日志源测试：argv 构造、grep 输出解析、容错与时间窗（fake runner，不连真实主机）。"""

import subprocess
from datetime import datetime

import pytest

from logbot.config import load_config
from logbot.errors import ConfigError
from logbot.logsource import SshDirLogSource, create_logsource
from logbot.models import LogSourceConfig


def _cfg(**overrides) -> LogSourceConfig:
    base = dict(
        name="api-server",
        type="ssh_dir",
        host="10.0.0.1",
        port=2222,
        username="root",
        key_file="~/.ssh/id_ed25519",
        remote_dir="/opt/app/logs",
        pattern="*.log",
        timeout=15,
    )
    base.update(overrides)
    return LogSourceConfig(**base)


def _fake_runner(calls=None, rc=0, stdout="", stderr=""):
    """注入的命令执行器：记录 (argv, timeout)，返回预置结果。"""

    def runner(cmd, timeout):
        if calls is not None:
            calls.append((cmd, timeout))
        return subprocess.CompletedProcess(cmd, rc, stdout=stdout, stderr=stderr)

    return runner


def test_fetch_parses_grep_output():
    """解析 `path:line_no:content` 输出：路径/行号/时间戳/原文逐项正确。"""
    stdout = "\n".join(
        [
            "/opt/app/logs/app.log:12:2026-12-11 10:00:00 ERROR sn=X100B123 timeout",
            "/opt/app/logs/app.log:40:sn=X100B123 without timestamp",
            "/opt/app/logs/b.log:3:2026-12-11T11:00:00 sn=X100B123 done",
            "not-a-grep-line",
        ]
    )
    src = SshDirLogSource(_cfg(), runner=_fake_runner(stdout=stdout))
    result = src.fetch("X100B123")
    assert result.ok and result.has_evidence
    assert result.scanned_files == 2
    assert (result.lines[0].file_path, result.lines[0].line_no) == ("/opt/app/logs/app.log", 12)
    assert result.lines[0].timestamp == "2026-12-11 10:00:00"
    assert result.lines[1].timestamp == ""
    assert (result.lines[2].file_path, result.lines[2].line_no) == ("/opt/app/logs/b.log", 3)
    assert result.lines[2].timestamp == "2026-12-11T11:00:00"


def test_build_argv_and_quoting():
    """argv 含主机/端口/密钥/BatchMode；标识经 shlex.quote 转义后拼进远端命令。"""
    calls = []
    src = SshDirLogSource(_cfg(), runner=_fake_runner(calls=calls))
    src.fetch("X100B123; rm -rf /")
    cmd, timeout = calls[0]
    assert timeout == 15
    assert cmd[:2] == ["ssh", "-p"] and "2222" in cmd
    assert "-i" in cmd and "~/.ssh/id_ed25519" in cmd
    assert "BatchMode=yes" in cmd and "StrictHostKeyChecking=accept-new" in cmd
    assert "root@10.0.0.1" in cmd
    remote = cmd[cmd.index("--") + 1]
    assert remote.startswith("grep -n -F -e ")
    assert "'X100B123; rm -rf /'" in remote  # 标识被单引号包裹，无法逃逸成远端命令
    assert "/opt/app/logs/*.log" in remote  # 通配保持裸露，交远端 shell 展开


def test_no_match_rc1_empty_with_reason():
    """grep 退出码 1 = 无匹配：ok=True、空证据、原因说明。"""
    src = SshDirLogSource(_cfg(), runner=_fake_runner(rc=1))
    result = src.fetch("ghost-id")
    assert result.ok and not result.has_evidence
    assert result.lines == ()
    assert "ghost-id" in result.reason


def test_remote_error_rc2_failure():
    """远端 grep 出错（exit≥2）：ok=False，原因带 stderr 末行。"""
    src = SshDirLogSource(
        _cfg(),
        runner=_fake_runner(rc=2, stderr="grep: /opt/app/logs: No such file or directory\n"),
    )
    result = src.fetch("X100B123")
    assert not result.ok
    assert "exit=2" in result.reason
    assert "No such file or directory" in result.reason


def test_timeout_failure():
    """执行器超时：ok=False，原因含超时秒数。"""

    def runner(cmd, timeout):
        raise subprocess.TimeoutExpired(cmd, timeout)

    src = SshDirLogSource(_cfg(), runner=runner)
    result = src.fetch("X100B123")
    assert not result.ok
    assert "超时" in result.reason and "15" in result.reason


def test_time_window_filter_local():
    """grep 不解析时间：时间窗在本地按行首时间戳过滤。"""
    stdout = "\n".join(
        [
            "/var/a.log:1:2026-12-11 10:00:00 sn=SN99 early",
            "/var/a.log:2:2026-12-11 10:30:00 sn=SN99 inside",
            "/var/a.log:3:2026-12-11 11:00:00 sn=SN99 late",
        ]
    )
    src = SshDirLogSource(_cfg(), runner=_fake_runner(stdout=stdout))
    result = src.fetch(
        "SN99",
        start=datetime(2026, 12, 11, 10, 15),
        end=datetime(2026, 12, 11, 10, 45),
    )
    assert [line.line_no for line in result.lines] == [2]


def test_factory_runner_injection_and_unknown_type():
    """工厂分发 ssh_dir 并透传 runner；未知/规划中 type 报错清晰。"""
    src = create_logsource(_cfg(), runner=_fake_runner())
    assert isinstance(src, SshDirLogSource)
    with pytest.raises(ConfigError, match="不支持的 logsource.type"):
        create_logsource(LogSourceConfig(type="kafka", host="h", username="u"))
    with pytest.raises(ConfigError, match="规划中"):
        create_logsource(LogSourceConfig(type="http"))


def test_config_logsource_validation(tmp_path):
    """config 加载校验：未知 type 点名规划中；必填字段缺失报清晰错误。"""

    def _write(logsource_text):
        path = tmp_path / "config.yaml"
        path.write_text(
            f"context:\n  project_dir: {tmp_path.as_posix()}\n{logsource_text}",
            encoding="utf-8",
        )
        return path

    with pytest.raises(ConfigError, match="规划中"):
        load_config(_write("logsource:\n  - type: http\n"))
    with pytest.raises(ConfigError, match="必须配置"):
        load_config(_write("logsource:\n  - type: ssh_dir\n    host: h\n"))
