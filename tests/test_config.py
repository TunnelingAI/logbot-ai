"""配置加载测试：${ENV} 插值、类型解析、非法取值报错。"""

import pytest

from logbot.config import load_config
from logbot.errors import ConfigError


def _write(tmp_path, text):
    path = tmp_path / "config.yaml"
    path.write_text(text, encoding="utf-8")
    return path


def test_load_full_config(tmp_path, monkeypatch):
    """各类配置段完整解析：backend/channels/security/session/log/logsources。"""
    monkeypatch.setenv("DD_CLIENT_ID", "cid-123")
    monkeypatch.setenv("SSH_HOST", "10.0.0.1")
    path = _write(
        tmp_path,
        f"""
backend:
  type: claude
  model: claude-sonnet-4-5
  timeout: 120
context:
  project_dir: {tmp_path.as_posix()}
channels:
  dingtalk:
    enabled: true
    client_id: ${{DD_CLIENT_ID}}
    client_secret: sec
security:
  allow_conversations: [cidA, cidB]
  allow_senders: []
  deny_edit: true
session:
  db: sqlite:///sess.db
log:
  level: debug
  file: logs/bot.log
logsource:
  - name: api-server
    type: ssh_dir
    host: ${{SSH_HOST}}
    username: root
    remote_dir: /opt/app/logs
""",
    )
    cfg = load_config(path)
    assert cfg.backend.type == "claude"
    assert cfg.backend.model == "claude-sonnet-4-5"
    assert cfg.backend.timeout == 120
    assert cfg.context.project_dir == tmp_path
    assert cfg.channels.dingtalk.enabled is True
    assert cfg.channels.dingtalk.client_id == "cid-123"
    assert cfg.security.allow_conversations == ("cidA", "cidB")
    assert cfg.security.deny_edit is True
    assert cfg.session.db == "sqlite:///sess.db"
    assert cfg.log.level == "DEBUG"
    assert cfg.log.file == "logs/bot.log"
    assert cfg.logsources[0].name == "api-server"
    assert cfg.logsources[0].host == "10.0.0.1"
    assert cfg.logsources[0].port == 22
    assert cfg.path == path


def test_missing_env_interpolates_to_empty(tmp_path, monkeypatch):
    """未定义的环境变量插值为空字符串（由 doctor 报告缺失项，不在加载期报错）。"""
    monkeypatch.delenv("DD_CLIENT_SECRET", raising=False)
    path = _write(
        tmp_path,
        f"""
backend:
  type: opencode
context:
  project_dir: {tmp_path.as_posix()}
channels:
  dingtalk:
    enabled: true
    client_secret: ${{DD_CLIENT_SECRET}}
""",
    )
    cfg = load_config(path)
    assert cfg.channels.dingtalk.client_secret == ""


def test_defaults_and_db_path_parsing(tmp_path):
    """缺省值：backend 默认 opencode、session 默认 sqlite:///logbot.db。"""
    path = _write(tmp_path, f"context:\n  project_dir: {tmp_path.as_posix()}\n")
    cfg = load_config(path)
    assert cfg.backend.type == "opencode"
    assert cfg.backend.timeout == 600
    assert cfg.session.db == "sqlite:///logbot.db"


def test_unknown_backend_type_rejected(tmp_path):
    path = _write(
        tmp_path,
        f"backend:\n  type: some-agent\ncontext:\n  project_dir: {tmp_path.as_posix()}\n",
    )
    with pytest.raises(ConfigError, match="不支持的 backend.type"):
        load_config(path)


def test_custom_requires_command(tmp_path):
    path = _write(
        tmp_path,
        f"backend:\n  type: custom\ncontext:\n  project_dir: {tmp_path.as_posix()}\n",
    )
    with pytest.raises(ConfigError, match="backend.command"):
        load_config(path)


def test_command_must_be_list(tmp_path):
    path = _write(
        tmp_path,
        (
            f"backend:\n  type: custom\n  command: my-agent run\n"
            f"context:\n  project_dir: {tmp_path.as_posix()}\n"
        ),
    )
    with pytest.raises(ConfigError, match="字符串列表"):
        load_config(path)


def test_missing_project_dir_rejected(tmp_path):
    path = _write(tmp_path, "backend:\n  type: opencode\n")
    with pytest.raises(ConfigError, match="project_dir"):
        load_config(path)


def test_missing_config_file(tmp_path):
    with pytest.raises(ConfigError, match="配置文件不存在"):
        load_config(tmp_path / "nope.yaml")


def test_invalid_yaml_rejected(tmp_path):
    path = _write(tmp_path, "backend: [unclosed\n")
    with pytest.raises(ConfigError, match="YAML 解析失败"):
        load_config(path)


def test_invalid_log_level_rejected(tmp_path):
    path = _write(
        tmp_path,
        (
            f"context:\n  project_dir: {tmp_path.as_posix()}\n"
            "log:\n  level: verbose\n"
        ),
    )
    with pytest.raises(ConfigError, match="log.level"):
        load_config(path)
