"""CLI 测试：doctor 自检与退出码。"""

import sys
from pathlib import Path

from logbot.cli import main

# YAML 双引号字符串不接受 Windows 反斜杠路径，统一用正斜杠
PY = Path(sys.executable).as_posix()


def _write_config(tmp_path, body: str):
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_doctor_pass_with_custom_backend(tmp_path):
    """custom backend 指向当前 Python 解释器：全部检查通过，退出码 0。"""
    db = (tmp_path / "s.db").as_posix()
    config = _write_config(
        tmp_path,
        f"""
backend:
  type: custom
  command: ["{PY}", "-c"]
context:
  project_dir: "{tmp_path.as_posix()}"
session:
  db: "sqlite:///{db}"
""",
    )
    assert main(["doctor", "-c", str(config)]) == 0


def test_doctor_fails_on_unknown_backend(tmp_path):
    config = _write_config(
        tmp_path,
        f"""
backend:
  type: no-such-agent
context:
  project_dir: "{tmp_path.as_posix()}"
""",
    )
    assert main(["doctor", "-c", str(config)]) == 1


def test_doctor_fails_on_missing_project_dir(tmp_path):
    config = _write_config(
        tmp_path,
        f"""
backend:
  type: custom
  command: ["{PY}"]
context:
  project_dir: "{(tmp_path / 'nope').as_posix()}"
""",
    )
    assert main(["doctor", "-c", str(config)]) == 1


def test_doctor_fails_on_missing_channel_credentials(tmp_path):
    config = _write_config(
        tmp_path,
        f"""
backend:
  type: custom
  command: ["{PY}"]
context:
  project_dir: "{tmp_path.as_posix()}"
channels:
  dingtalk:
    enabled: true
""",
    )
    assert main(["doctor", "-c", str(config)]) == 1


def test_doctor_fails_on_missing_config(tmp_path):
    assert main(["doctor", "-c", str(tmp_path / "nope.yaml")]) == 1


def test_no_command_prints_help(capsys):
    assert main([]) == 0
    assert "logbot" in capsys.readouterr().out
