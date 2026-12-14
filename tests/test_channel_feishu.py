"""飞书渠道测试：触发/白名单/重置/回复全 mock，不触真实 SDK 与网络。"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import urllib.error
import urllib.request
from types import SimpleNamespace

import pytest

from logbot.channels.feishu import (
    UNSUPPORTED_TYPE_REPLY,
    FeishuChannel,
    _Incoming,
    extract_text,
    is_allowed,
    should_trigger,
)
from logbot.config import load_config
from logbot.doctor_checks import check_feishu_connectivity, check_feishu_credentials
from logbot.errors import ConfigError
from logbot.models import FeishuConfig, SecurityConfig


class FakeRunner:
    """记录调用的假 ConversationRunner。"""

    def __init__(self, reply: str = "分析结果"):
        self.reply = reply
        self.calls: list[tuple[str, str, str]] = []
        self.resets: list[tuple[str, str]] = []

    async def handle(self, channel: str, chat_id: str, text: str) -> str:
        self.calls.append((channel, chat_id, text))
        return self.reply

    def reset(self, channel: str, chat_id: str) -> None:
        self.resets.append((channel, chat_id))


def _msg(**overrides) -> _Incoming:
    base = dict(
        message_id="om_1",
        chat_id="oc_1",
        chat_type="p2p",
        message_type="text",
        text="帮我查日志",
        sender_id="ou_u1",
        mention_keys=(),
    )
    base.update(overrides)
    return _Incoming(**base)


def _channel(runner=None, config=None, security=None):
    """构造渠道实例，并把 _reply_text 换成记录器（sent 列表）。"""
    channel = FeishuChannel(
        config or FeishuConfig(enabled=True, app_id="cli_x", app_secret="sec"),
        runner or FakeRunner(),
        security or SecurityConfig(),
    )
    sent: list[tuple[str, str]] = []

    def fake_reply(text, msg, tag="回复"):
        sent.append((text, tag))
        return True

    channel._reply_text = fake_reply
    channel._sent = sent
    return channel


# ---------- 配置解析 ----------


def test_config_parses_feishu_section(tmp_path, monkeypatch):
    monkeypatch.setenv("FS_APP_ID", "cli_app")
    monkeypatch.setenv("FS_APP_SECRET", "sec")
    path = tmp_path / "config.yaml"
    path.write_text(
        f"""
backend:
  type: claude
  model: claude-sonnet-4-5
  timeout: 120
context:
  project_dir: {tmp_path.as_posix()}
channels:
  feishu:
    enabled: true
    app_id: ${{FS_APP_ID}}
    app_secret: ${{FS_APP_SECRET}}
    allow_chats: [oc_1, oc_2]
""",
        encoding="utf-8",
    )
    cfg = load_config(str(path))
    assert cfg.channels.feishu.enabled is True
    assert cfg.channels.feishu.app_id == "cli_app"
    assert cfg.channels.feishu.allow_chats == ("oc_1", "oc_2")
    assert cfg.channels.feishu.allow_users == ()


# ---------- 触发判断与文本提取（纯函数） ----------


def test_should_trigger_rules():
    assert should_trigger("p2p", ()) is True
    assert should_trigger("group", ()) is False
    assert should_trigger("group", ("@_user_1",)) is True


def test_extract_text_from_json_content():
    content = json.dumps({"text": "@_user_1 帮我查 X100B123456789012 的日志"}, ensure_ascii=False)
    assert extract_text(content, ("@_user_1",)) == "帮我查 X100B123456789012 的日志"


def test_extract_text_invalid_json_fallback():
    assert extract_text("不是json", ()) == "不是json"
    assert extract_text("", ()) == ""


# ---------- 白名单 ----------


def test_is_allowed_empty_whitelists_pass():
    assert is_allowed(SecurityConfig(), FeishuConfig(), "oc_1", "ou_1") is True


def test_is_allowed_chat_whitelist_blocks():
    security = SecurityConfig(allow_conversations=("oc_other",))
    assert is_allowed(security, FeishuConfig(), "oc_1", "ou_1") is False


def test_is_allowed_channel_user_whitelist_blocks():
    cfg = FeishuConfig(allow_users=("ou_other",))
    assert is_allowed(SecurityConfig(), cfg, "oc_1", "ou_1") is False


# ---------- 消息处理编排 ----------


@pytest.mark.asyncio
async def test_process_rejects_non_whitelist():
    security = SecurityConfig(allow_conversations=("oc_other",))
    runner = FakeRunner()
    channel = _channel(runner=runner, security=security)
    await channel._process(_msg())
    assert channel._sent == []
    assert runner.calls == []


@pytest.mark.asyncio
async def test_process_non_text_gets_type_hint():
    channel = _channel()
    await channel._process(_msg(message_type="image", text=""))
    assert len(channel._sent) == 1
    assert channel._sent[0][0] == UNSUPPORTED_TYPE_REPLY


@pytest.mark.asyncio
async def test_process_reset_command():
    runner = FakeRunner()
    channel = _channel(runner=runner)
    await channel._process(_msg(text="重置"))
    assert runner.resets == [("feishu", "oc_1")]
    assert len(channel._sent) == 1
    assert "已重置" in channel._sent[0][0]
    assert runner.calls == []


@pytest.mark.asyncio
async def test_process_normal_sends_ack_then_result():
    runner = FakeRunner(reply="证据链结果")
    channel = _channel(runner=runner)
    await channel._process(_msg())
    await asyncio.gather(*list(channel._background_tasks))
    assert runner.calls == [("feishu", "oc_1", "帮我查日志")]
    assert [tag for _, tag in channel._sent] == ["即时回复", "AI结果回复"]
    assert channel._sent[1][0] == "证据链结果"


# ---------- 回复调用（伪造 SDK client） ----------


class _Chain:
    """SDK builder 链的假实现：所有 setter 记录到同一 store 并返回自身。"""

    def __init__(self, store):
        self.store = store

    def message_id(self, value):
        self.store["message_id"] = value
        return self

    def request_body(self, value):
        self.store["body"] = value
        return self

    def content(self, value):
        self.store["content"] = value
        return self

    def msg_type(self, value):
        self.store["msg_type"] = value
        return self

    def build(self):
        return self.store


def _fake_api_client(resp):
    """伪造 lark client：im.v1.message.reply 记录请求并返回给定响应。"""
    calls: list = []

    def reply(request):
        calls.append(request)
        return resp

    message_api = SimpleNamespace(reply=reply)
    client = SimpleNamespace(im=SimpleNamespace(v1=SimpleNamespace(message=message_api)))
    return client, calls


def _fake_reply_types():
    request_cls = SimpleNamespace(builder=lambda: _Chain({}))
    body_cls = SimpleNamespace(builder=lambda: _Chain({}))
    return request_cls, body_cls


def test_reply_text_client_not_ready():
    channel = FeishuChannel(FeishuConfig(enabled=True), FakeRunner(), SecurityConfig())
    assert channel._reply_text("hi", _msg()) is False


def test_reply_text_success_and_empty_protection():
    resp = SimpleNamespace(success=True, code=0, msg="ok")
    client, calls = _fake_api_client(resp)
    channel = FeishuChannel(FeishuConfig(enabled=True), FakeRunner(), SecurityConfig())
    channel._api_client = client
    channel._reply_types = _fake_reply_types()
    assert channel._reply_text("结论", _msg()) is True
    assert channel._reply_text("", _msg()) is True  # 空内容保护：替换为默认提示
    assert json.loads(calls[0]["body"]["content"])["text"] == "结论"
    assert calls[0]["body"]["msg_type"] == "text"
    assert json.loads(calls[1]["body"]["content"])["text"].startswith("处理完成")


def test_reply_text_failure_response():
    resp = SimpleNamespace(success=False, code=230001, msg="bot not in chat")
    client, _ = _fake_api_client(resp)
    channel = FeishuChannel(FeishuConfig(enabled=True), FakeRunner(), SecurityConfig())
    channel._api_client = client
    channel._reply_types = _fake_reply_types()
    assert channel._reply_text("结论", _msg()) is False


# ---------- SDK 缺失保护 ----------


@pytest.mark.asyncio
async def test_start_raises_without_sdk(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    channel = FeishuChannel(
        FeishuConfig(enabled=True, app_id="a", app_secret="s"), FakeRunner(), SecurityConfig()
    )
    with pytest.raises(ConfigError, match=r"logbot-ai\[feishu\]"):
        await channel.start()


# ---------- doctor 飞书检查 ----------


def test_doctor_feishu_credentials():
    assert check_feishu_credentials(FeishuConfig()).passed is False
    bad = FeishuConfig(app_id="your_app_id", app_secret="s")
    assert check_feishu_credentials(bad).passed is False
    ok = FeishuConfig(app_id="cli_abc", app_secret="sec")
    assert check_feishu_credentials(ok).passed is True


class _FakeHTTPResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_urlopen(monkeypatch, result):
    def fake_urlopen(req, timeout=5):
        if isinstance(result, Exception):
            raise result
        return _FakeHTTPResponse(result)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)


def test_doctor_feishu_connectivity_success(monkeypatch):
    body = json.dumps({"code": 0, "msg": "ok", "tenant_access_token": "t-xxx"}).encode()
    _patch_urlopen(monkeypatch, body)
    assert check_feishu_connectivity("cli_a", "sec").passed is True


def test_doctor_feishu_connectivity_business_error(monkeypatch):
    body = json.dumps({"code": 10003, "msg": "invalid app_id"}).encode()
    _patch_urlopen(monkeypatch, body)
    result = check_feishu_connectivity("cli_a", "bad")
    assert result.passed is False
    assert "凭据无效" in result.detail


def test_doctor_feishu_connectivity_http_4xx(monkeypatch):
    _patch_urlopen(monkeypatch, urllib.error.HTTPError("url", 401, "unauthorized", None, None))
    result = check_feishu_connectivity("cli_a", "bad")
    assert result.passed is False
    assert "凭据被拒绝" in result.detail


def test_doctor_feishu_connectivity_network_error(monkeypatch):
    _patch_urlopen(monkeypatch, urllib.error.URLError("dns fail"))
    result = check_feishu_connectivity("cli_a", "sec")
    assert result.passed is False
    assert "网络错误" in result.detail
