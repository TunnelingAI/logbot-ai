"""doctor 增强检查测试：渠道凭据/连通性、日志源可达性。

连通性与 socket 全部 monkeypatch，不做真实网络请求；cli 集成用 --offline 兜底。
"""

import json
import socket
import sys
import types
import urllib.error
from pathlib import Path

import pytest

from logbot.cli import main
from logbot.doctor_checks import (
    DINGTALK_TOKEN_URL,
    PROBE_IDENTIFIER,
    check_dingtalk_connectivity,
    check_dingtalk_credentials,
    check_http,
    check_local_dir,
    check_oss_object,
    check_ssh_dir,
)
from logbot.models import DingTalkConfig, LogSourceConfig

# YAML 双引号字符串不接受 Windows 反斜杠路径，统一用正斜杠
PY = Path(sys.executable).as_posix()


class _FakeResponse:
    """模拟 urlopen 响应：支持 with 上下文与 read()。"""

    def __init__(self, payload: bytes):
        self._payload = payload

    def read(self) -> bytes:
        return self._payload

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


class _FakeSocket:
    """模拟 create_connection 返回值：支持 with 上下文。"""

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _write_config(tmp_path, body: str):
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


# ---------- 钉钉凭据齐备性 ----------


def test_dingtalk_credentials_missing_and_bad_format():
    """凭据缺失 → 失败点名字段；疑似占位符/含空白 → 格式不合理；均不回显值。"""
    missing = check_dingtalk_credentials(DingTalkConfig(enabled=True))
    assert missing.passed is False
    assert "client_id 为空" in missing.detail and "client_secret 为空" in missing.detail

    bad = check_dingtalk_credentials(
        DingTalkConfig(enabled=True, client_id="your app key xxx", client_secret="${SECRET}")
    )
    assert bad.passed is False
    assert "client_id 格式不合理" in bad.detail
    assert "client_secret 格式不合理" in bad.detail


def test_dingtalk_credentials_ok():
    """齐备且格式合理的凭据 → 通过；结果文本只说"已配置"，不打印值。"""
    result = check_dingtalk_credentials(
        DingTalkConfig(
            enabled=True, client_id="ding0123456789abcdef", client_secret="s3cr3t-key-0123456789"
        )
    )
    assert result.passed is True
    assert "已配置" in result.detail
    assert "ding0123456789abcdef" not in result.detail


# ---------- 钉钉连通性（monkeypatch urlopen，三分支） ----------


def test_dingtalk_connectivity_success(monkeypatch):
    """accessToken 接口返回 token → 凭据有效；请求体为 appKey/appSecret，超时 ≤5 秒。"""
    captured = {}

    def fake_urlopen(req, timeout=None):
        captured["url"] = req.full_url
        captured["body"] = json.loads(req.data.decode("utf-8"))
        captured["timeout"] = timeout
        return _FakeResponse(json.dumps({"accessToken": "fake-token", "expireIn": 7200}).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    result = check_dingtalk_connectivity("ding-app-key", "ding-app-secret")
    assert result.passed is True
    assert "凭据有效" in result.detail
    assert captured["url"] == DINGTALK_TOKEN_URL
    assert captured["body"] == {"appKey": "ding-app-key", "appSecret": "ding-app-secret"}
    assert captured["timeout"] == 5
    assert "fake-token" not in result.detail


def test_dingtalk_connectivity_rejected_4xx(monkeypatch):
    """HTTP 4xx = 凭据错误：提示核对 client_id/client_secret，而非网络问题。"""

    def fake_urlopen(req, timeout=None):
        raise urllib.error.HTTPError(DINGTALK_TOKEN_URL, 400, "Bad Request", None, None)

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    result = check_dingtalk_connectivity("bad-key", "bad-secret")
    assert result.passed is False
    assert "凭据被拒绝" in result.detail and "400" in result.detail


@pytest.mark.parametrize(
    "error",
    [
        urllib.error.URLError(OSError("getaddrinfo failed")),
        TimeoutError(),
    ],
    ids=["dns-refused", "timeout"],
)
def test_dingtalk_connectivity_network_error(monkeypatch, error):
    """超时/DNS/连接失败 = 网络错误：提示检查网络而非凭据。"""

    def fake_urlopen(req, timeout=None):
        raise error

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    result = check_dingtalk_connectivity("key", "secret")
    assert result.passed is False
    assert "网络错误" in result.detail


def test_dingtalk_connectivity_response_without_token(monkeypatch):
    """HTTP 200 但响应无 accessToken → 失败（凭据可能无效）。"""

    def fake_urlopen(req, timeout=None):
        return _FakeResponse(json.dumps({"errmsg": "ok"}).encode())

    monkeypatch.setattr("urllib.request.urlopen", fake_urlopen)
    result = check_dingtalk_connectivity("key", "secret")
    assert result.passed is False
    assert "accessToken" in result.detail


# ---------- local_dir 可达性 ----------


def test_local_dir_missing_dir(tmp_path):
    """目录不存在 → 失败并点名路径。"""
    cfg = LogSourceConfig(name="local", type="local_dir", path=str(tmp_path / "nope"))
    results = check_local_dir(cfg)
    assert len(results) == 1
    assert results[0].passed is False
    assert "目录不存在" in results[0].detail


def test_local_dir_ok_and_readable(tmp_path):
    """目录存在且可读 → 通过。"""
    (tmp_path / "logs").mkdir()
    (tmp_path / "logs" / "app.log").write_text("2026-12-11 10:00:00 ok\n", encoding="utf-8")
    cfg = LogSourceConfig(name="local", type="local_dir", path=str(tmp_path / "logs"))
    results = check_local_dir(cfg)
    assert results[0].passed is True
    assert "目录存在且可读" in results[0].detail


def test_local_dir_template_unsupported_placeholder(tmp_path):
    """模板含未支持占位符（{date}）→ 失败并点名占位符。"""
    cfg = LogSourceConfig(
        name="tpl", type="local_dir", path_template=str(tmp_path / "{date}" / "app.log")
    )
    results = check_local_dir(cfg)
    assert results[0].passed is False
    assert "{date}" in results[0].detail


def test_local_dir_template_missing_identifier(tmp_path):
    """模板缺 {identifier} 占位符 → 失败：检索标识无法注入路径。"""
    cfg = LogSourceConfig(
        name="tpl", type="local_dir", path_template=str(tmp_path / "logs" / "fixed.log")
    )
    results = check_local_dir(cfg)
    assert results[0].passed is False
    assert "{identifier}" in results[0].detail


def test_local_dir_template_ok_without_existing_files(tmp_path):
    """渲染语法正常即通过，不要求文件存在；试渲染结果注入假标识。"""
    template = str(tmp_path / "logs" / "{identifier}" / "app*.log")
    cfg = LogSourceConfig(name="tpl", type="local_dir", path_template=template)
    results = check_local_dir(cfg)
    assert len(results) == 1
    assert results[0].passed is True
    assert PROBE_IDENTIFIER in results[0].detail


# ---------- ssh_dir 可达性（monkeypatch socket） ----------


def _ssh_cfg(host="10.0.0.1", port=22) -> LogSourceConfig:
    return LogSourceConfig(
        name="api-server", type="ssh_dir", host=host, port=port, username="root",
        remote_dir="/opt/app/logs",
    )


def test_ssh_host_unresolvable(monkeypatch):
    """host 解析失败（gaierror）→ 失败并给出明确原因。"""

    def fake_create_connection(address, timeout=None):
        raise socket.gaierror(11001, "getaddrinfo failed")

    monkeypatch.setattr("socket.create_connection", fake_create_connection)
    results = check_ssh_dir(_ssh_cfg(host="no-such-host.invalid"))
    assert results[0].passed is False
    assert "host 解析失败" in results[0].detail
    assert "no-such-host.invalid" in results[0].detail


def test_ssh_port_unreachable(monkeypatch):
    """端口不可达（连接被拒绝）→ 失败并给出 host:port。"""

    def fake_create_connection(address, timeout=None):
        raise ConnectionRefusedError(111, "Connection refused")

    monkeypatch.setattr("socket.create_connection", fake_create_connection)
    results = check_ssh_dir(_ssh_cfg(port=2222))
    assert results[0].passed is False
    assert "连接失败" in results[0].detail
    assert "10.0.0.1:2222" in results[0].detail


def test_ssh_reachable_reports_unverified(monkeypatch):
    """socket 连通 → 报告"网络可达"，并注明登录与远端 grep 未验证。"""

    def fake_create_connection(address, timeout=None):
        assert timeout == 5
        return _FakeSocket()

    monkeypatch.setattr("socket.create_connection", fake_create_connection)
    results = check_ssh_dir(_ssh_cfg())
    assert results[0].passed is True
    assert "网络可达" in results[0].detail
    assert "未验证" in results[0].detail


# ---------- http 日志源：只校验配置，不发请求 ----------


def _http_cfg(**overrides) -> LogSourceConfig:
    defaults = {
        "name": "api",
        "type": "http",
        "url_template": "https://logs.example.com/api/{identifier}/app.log",
    }
    defaults.update(overrides)
    return LogSourceConfig(**defaults)


def test_http_ready_without_request(monkeypatch):
    """模板渲染正常 → 通过；doctor 全程不发起请求。"""

    def fail_open(*args, **kwargs):
        raise AssertionError("check_http 不应发起网络请求")

    monkeypatch.setattr("urllib.request.urlopen", fail_open)
    results = check_http(_http_cfg())
    assert len(results) == 1
    assert results[0].passed is True
    assert PROBE_IDENTIFIER in results[0].detail


def test_http_template_missing_identifier():
    """url_template 缺 {identifier} → 失败并点名占位符。"""
    results = check_http(_http_cfg(url_template="https://logs.example.com/fixed.log"))
    assert results[0].passed is False
    assert "{identifier}" in results[0].detail


def test_http_invalid_method_and_format():
    """method/response_format 非法 → 分别点名，不回显其他配置。"""
    results = check_http(_http_cfg(method="DELETE", response_format="xml"))
    details = [r.detail for r in results if r.passed is False]
    assert any("method 取值非法" in d for d in details)
    assert any("response_format 取值非法" in d for d in details)


# ---------- oss_object 日志源：后端配置与可选依赖 ----------


def _oss_cfg(**overrides) -> LogSourceConfig:
    defaults = {
        "name": "robot",
        "type": "oss_object",
        "store": "oss",
        "bucket": "robot-logs",
        "endpoint": "https://oss-cn-hangzhou.aliyuncs.com",
        "access_key_id": "ak-test",
        "access_key_secret": "sk-test",
        "path_template": "logs/{identifier}/*.log",
    }
    defaults.update(overrides)
    return LogSourceConfig(**defaults)


def test_oss_object_local_store(tmp_path):
    """store=local：目录存在 → 通过；不存在 → 失败并点名路径。"""
    cfg = _oss_cfg(store="local", path=str(tmp_path / "store"))
    missing = check_oss_object(cfg)
    assert any(r.passed is False and "存储根目录不存在" in r.detail for r in missing)

    (tmp_path / "store").mkdir()
    results = check_oss_object(cfg)
    assert any(r.passed is True and "本地对象存储目录可读" in r.detail for r in results)
    assert all(r.passed is not False for r in results)


def test_oss_object_invalid_store():
    """store 非法 → 单条失败并点名可选值。"""
    results = check_oss_object(_oss_cfg(store="s3"))
    assert len(results) == 1
    assert results[0].passed is False
    assert "store 取值非法" in results[0].detail


def test_oss_object_missing_required_fields():
    """store=oss 四项必填缺失 → 点名缺失字段，不回显已填值。"""
    results = check_oss_object(_oss_cfg(access_key_secret=""))
    failed = [r for r in results if r.passed is False]
    assert len(failed) == 1
    assert "access_key_secret" in failed[0].detail
    assert "ak-test" not in failed[0].detail


def test_oss_object_optional_dependency(monkeypatch):
    """oss2 未安装 → 提示安装 extra；已安装 → 配置就绪且不连接。"""
    monkeypatch.setitem(sys.modules, "oss2", None)
    results = check_oss_object(_oss_cfg())
    assert any(r.passed is False and "logbot-ai[oss]" in r.detail for r in results)

    monkeypatch.setitem(sys.modules, "oss2", types.ModuleType("oss2"))
    results = check_oss_object(_oss_cfg())
    assert all(r.passed is not False for r in results)
    assert any("配置就绪" in r.detail and "robot-logs" in r.detail for r in results)


def test_oss_object_async_notes():
    """async 模式 → 附带等待/轮询说明；无 trigger_url 时明确提示不会下发指令。"""
    results = check_oss_object(_oss_cfg(fetch_mode="async"))
    notes = [r for r in results if "异步回传" in r.name]
    assert len(notes) == 1
    assert "60 秒" in notes[0].detail and "3 秒" in notes[0].detail
    assert "未配置 trigger_url" in notes[0].detail

    results = check_oss_object(
        _oss_cfg(fetch_mode="async", trigger_url="https://iot.example.com/upload")
    )
    notes = [r for r in results if "异步回传" in r.name]
    assert "未配置 trigger_url" not in notes[0].detail


# ---------- cli doctor 集成：退出码与 --offline ----------


def test_doctor_exit_codes_and_offline_mode(tmp_path, capsys):
    """日志源目录不存在 → exit 1；--offline 跳过网络检查后 → exit 0。"""
    bad = _write_config(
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
logsource:
  - name: local-logs
    type: local_dir
    path: "{(tmp_path / 'missing-dir').as_posix()}"
""",
    )
    assert main(["doctor", "-c", str(bad)]) == 1
    out = capsys.readouterr().out
    assert "目录不存在" in out

    good = _write_config(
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
    client_id: ding0123456789abcdef
    client_secret: s3cr3t-key-0123456789
logsource:
  - name: remote-logs
    type: ssh_dir
    host: 10.255.255.1
    port: 22
    username: root
    remote_dir: /var/log
""",
    )
    assert main(["doctor", "-c", str(good), "--offline"]) == 0
    out = capsys.readouterr().out
    assert "已跳过" in out  # 钉钉连通性跳过
    assert "网络探测已跳过" in out  # ssh 网络探测跳过
    assert "全部通过" in out
