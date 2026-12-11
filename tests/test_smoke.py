"""冒烟测试：包可导入、版本与 pyproject 一致、CLI 可执行。"""

import subprocess
import sys
import tomllib
from pathlib import Path

import logbot


def test_version_matches_pyproject():
    """版本号两处声明（__init__ 与 pyproject）必须一致，防止漂移。"""
    pyproject = Path(__file__).resolve().parents[1] / "pyproject.toml"
    data = tomllib.loads(pyproject.read_text(encoding="utf-8"))
    assert logbot.__version__ == data["project"]["version"]


def test_cli_version():
    """CLI --version 可执行且输出版本号。"""
    result = subprocess.run(
        [sys.executable, "-m", "logbot.cli", "--version"],
        capture_output=True,
        text=True,
    )
    assert result.returncode == 0
    assert logbot.__version__ in result.stdout
