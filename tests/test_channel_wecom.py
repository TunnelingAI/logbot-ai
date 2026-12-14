"""企业微信渠道测试：回调协议（签名/AES/XML）、触发与白名单、回复与 token 缓存。

加解密用真实 pycryptodome 走完整协议往返；网络请求一律 mock，
HTTP 网关用回环地址真实起服验证路由与 URL 验证链路。
"""

from __future__ import annotations

import asyncio
import hashlib
import importlib.util
import json
import threading
import urllib.error
import urllib.parse
import urllib.request
from http.server import ThreadingHTTPServer

import pytest

from logbot.channels.wecom import (
    APPCHAT_SEND_URL,
    SEND_URL,
    TOKEN_URL,
    WecomChannel,
    _Incoming,
    _sha1_signature,
    clean_text,
    parse_message_xml,
)
from logbot.config import load_config
from logbot.doctor_checks import check_wecom_connectivity, check_wecom_credentials
from logbot.errors import ConfigError
from logbot.models import SecurityConfig, WeComConfig

CORP_ID = "ww1234567890abcdef"
AES_KEY = "abcdefghijklmnopqrstuvwxyz0123456789ABCDEFG"  # 43 字符
CALLBACK_TOKEN = "callback-token"
TS = "1700000000"
NONCE = "n0nce"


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


def _config(**overrides) -> WeComConfig:
    base = dict(
        enabled=True,
        corp_id=CORP_ID,
        secret="corp-secret",
        agent_id=1000002,
        token=CALLBACK_TOKEN,
        aes_key=AES_KEY,
    )
    base.update(overrides)
    return WeComConfig(**base)


def _channel(runner=None, config=None, security=None, stub_reply=True) -> WecomChannel:
    """构造渠道；stub_reply=True 时桩掉发送函数（只记录），False 时走真实发送路径。"""
    channel = WecomChannel(
        config or _config(), runner or FakeRunner(), security or SecurityConfig()
    )
    if not stub_reply:
        return channel
    sent: list[tuple[str, str]] = []

    def fake_reply(text, msg, tag="回复"):
        sent.append((text, tag))
        return True

    channel._reply_text = fake_reply
    channel._sent = sent
    return channel


def _msg(**overrides) -> _Incoming:
    base = dict(
        chat_type="single",
        session_key="p2p:zhangsan",
        user_id="zhangsan",
        chat_id="",
        message_type="text",
        text="帮我查日志",
    )
    base.update(overrides)
    return _Incoming(**base)


def _message_xml(**fields) -> str:
    """构造解密后的消息 XML（企微消息体为单层结构）。"""
    base = {
        "ToUserName": CORP_ID,
        "FromUserName": "zhangsan",
        "CreateTime": "1348831860",
        "MsgType": "text",
        "Content": "帮我查日志",
        "MsgId": "1234567890123456",
        "AgentID": "1000002",
    }
    base.update(fields)
    parts = "".join(f"<{tag}><![CDATA[{text}]]></{tag}>" for tag, text in base.items())
    return f"<xml>{parts}</xml>"


def _signed_post(channel: WecomChannel, plain_xml: str) -> tuple[dict[str, str], bytes]:
    """按企微协议构造 POST 查询参数与 body（timestamp/nonce 固定便于复算）。"""
    encrypt = channel.encrypt_text(plain_xml)
    body = f"<xml><Encrypt><![CDATA[{encrypt}]]></Encrypt></xml>".encode()
    query = {
        "msg_signature": _sha1_signature(CALLBACK_TOKEN, TS, NONCE, encrypt),
        "timestamp": TS,
        "nonce": NONCE,
    }
    return query, body


def _drive_loop(channel: WecomChannel, post) -> None:
    """在临时事件循环里执行一次回调分发，让投递的协程真正跑完。"""
    loop = asyncio.new_event_loop()
    channel._loop = loop
    try:
        post()
        loop.run_until_complete(asyncio.sleep(0.05))
    finally:
        loop.close()
        channel._loop = None


# ---------- 纯函数与回调协议 ----------


def test_signature_formula():
    raw = "".join(sorted((CALLBACK_TOKEN, TS, NONCE, "encrypt")))
    expected = hashlib.sha1(raw.encode()).hexdigest()
    assert _sha1_signature(CALLBACK_TOKEN, TS, NONCE, "encrypt") == expected


def test_clean_text_removes_mentions():
    assert clean_text("@_user_1 @_user_2 帮我查日志") == "帮我查日志"
    assert clean_text("普通消息") == "普通消息"


def test_parse_message_xml():
    fields = parse_message_xml(_message_xml(ChatType="group"))
    assert fields["FromUserName"] == "zhangsan"
    assert fields["MsgType"] == "text"
    assert fields["ChatType"] == "group"


def test_encrypt_decrypt_roundtrip():
    channel = _channel()
    assert channel.decrypt(channel.encrypt_text("hello 取证")) == "hello 取证"


def test_decrypt_rejects_tampered_ciphertext():
    channel = _channel()
    encrypt = channel.encrypt_text("hello")
    tampered = ("A" if encrypt[0] != "A" else "B") + encrypt[1:]
    with pytest.raises(ConfigError):
        channel.decrypt(tampered)


def test_decrypt_rejects_wrong_receive_id():
    encrypt = _channel().encrypt_text("hello")  # receiveid = CORP_ID
    channel = _channel(config=_config(corp_id="ww-other-corp"))
    with pytest.raises(ConfigError):
        channel.decrypt(encrypt)


def test_aes_key_validation():
    with pytest.raises(ConfigError):
        _channel(config=_config(aes_key="short"))._aes_key()
    with pytest.raises(ConfigError):
        _channel(config=_config(aes_key="!" * 43))._aes_key()


def test_handle_callback_get_url_verify():
    channel = _channel()
    echo = channel.encrypt_text("echo-9527")
    query = {
        "msg_signature": _sha1_signature(CALLBACK_TOKEN, TS, NONCE, echo),
        "timestamp": TS,
        "nonce": NONCE,
        "echostr": echo,
    }
    assert channel.handle_callback("GET", query, b"") == (200, "echo-9527")


def test_handle_callback_rejects_bad_signature():
    channel = _channel()
    echo = channel.encrypt_text("echo")
    query = {
        "msg_signature": "deadbeef",
        "timestamp": TS,
        "nonce": NONCE,
        "echostr": echo,
    }
    assert channel.handle_callback("GET", query, b"") == (403, "forbidden")


def test_handle_callback_rejects_invalid_body():
    channel = _channel()
    query = {"msg_signature": "any", "timestamp": TS, "nonce": NONCE}
    assert channel.handle_callback("POST", query, b"not-xml") == (403, "forbidden")
    body = b"<xml><Other>x</Other></xml>"
    assert channel.handle_callback("POST", query, body)[0] == 403


def test_handle_callback_unknown_method():
    assert _channel().handle_callback("PUT", {}, b"") == (405, "method not allowed")


# ---------- 消息分发与处理（主事件循环） ----------


def test_dispatch_single_chat_reaches_runner():
    runner = FakeRunner()
    channel = _channel(runner=runner)
    query, body = _signed_post(channel, _message_xml())

    def post():
        assert channel.handle_callback("POST", query, body) == (200, "")

    _drive_loop(channel, post)
    assert runner.calls == [("wecom", "p2p:zhangsan", "帮我查日志")]


def _capture_process(channel: WecomChannel) -> list[_Incoming]:
    seen: list[_Incoming] = []

    async def spy(msg):
        seen.append(msg)

    channel._process = spy  # type: ignore[method-assign]
    return seen


def test_dispatch_group_chat_with_chat_id():
    channel = _channel()
    seen = _capture_process(channel)
    query, body = _signed_post(channel, _message_xml(ChatType="group", ChatId="wr_g1"))
    _drive_loop(channel, lambda: channel.handle_callback("POST", query, body))
    msg = seen[0]
    assert msg.chat_type == "group"
    assert msg.chat_id == "wr_g1"
    assert msg.user_id == "zhangsan"
    assert msg.session_key == "group:wr_g1"


def test_dispatch_group_legacy_from_user():
    """旧形态群聊（无 ChatId）：FromUserName 视为群会话 id，user_id 为空。"""
    channel = _channel()
    seen = _capture_process(channel)
    query, body = _signed_post(channel, _message_xml(ChatType="group", FromUserName="wr_legacy"))
    _drive_loop(channel, lambda: channel.handle_callback("POST", query, body))
    msg = seen[0]
    assert msg.chat_id == "wr_legacy"
    assert msg.user_id == ""
    assert msg.session_key == "group:wr_legacy"


def test_dispatch_strips_ment_placeholder():
    channel = _channel()
    seen = _capture_process(channel)
    query, body = _signed_post(channel, _message_xml(Content="@_user_1 查今天的日志"))
    _drive_loop(channel, lambda: channel.handle_callback("POST", query, body))
    assert seen[0].text == "查今天的日志"


def test_process_reset_command():
    runner = FakeRunner()
    channel = _channel(runner=runner)
    asyncio.run(channel._process(_msg(text="/reset")))
    assert runner.resets == [("wecom", "p2p:zhangsan")]
    assert channel._sent[0][1] == "重置"


def test_process_non_text_hint():
    channel = _channel()
    asyncio.run(channel._process(_msg(message_type="image", text="")))
    assert channel._sent[0][1] == "类型提示"


def test_process_rejects_non_whitelist():
    security = SecurityConfig(allow_senders=("lisi",))
    runner = FakeRunner()
    channel = _channel(runner=runner, security=security)
    asyncio.run(channel._process(_msg()))
    assert runner.calls == []
    assert channel._sent == []


def test_process_normal_sends_ack_then_result():
    runner = FakeRunner(reply="结论：无异常")
    channel = _channel(runner=runner)

    async def scenario():
        await channel._process(_msg())
        await asyncio.gather(*list(channel._background_tasks))

    asyncio.run(scenario())
    assert runner.calls == [("wecom", "p2p:zhangsan", "帮我查日志")]
    assert [tag for _, tag in channel._sent] == ["即时回复", "AI结果回复"]
    assert channel._sent[1][0] == "结论：无异常"


# ---------- 主动接口：token 缓存与回复路径 ----------


class _FakeResponse:
    def __init__(self, body: bytes):
        self._body = body

    def read(self):
        return self._body

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False


def _patch_urlopen(monkeypatch, results: list[dict]) -> tuple[list[str], list[dict]]:
    """按调用顺序返回预置 JSON，并记录请求 URL 与 JSON body。"""
    calls: list[str] = []
    bodies: list[dict] = []

    def fake_urlopen(req, timeout=10):
        calls.append(req.full_url)
        bodies.append(json.loads(req.data.decode()) if req.data else {})
        return _FakeResponse(json.dumps(results[len(calls) - 1]).encode())

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    return calls, bodies


TOKEN_OK = {"errcode": 0, "access_token": "SECRET_TOK_9f3a", "expires_in": 7200}


def test_token_cached_until_expiry(monkeypatch):
    channel = _channel(stub_reply=False)
    calls, _ = _patch_urlopen(monkeypatch, [TOKEN_OK])
    assert channel._get_token() == "SECRET_TOK_9f3a"
    assert channel._get_token() == "SECRET_TOK_9f3a"
    assert len(calls) == 1
    assert calls[0].startswith(TOKEN_URL)


def test_token_fetch_business_error(monkeypatch):
    channel = _channel(stub_reply=False)
    _patch_urlopen(monkeypatch, [{"errcode": 40001, "errmsg": "invalid credential"}])
    with pytest.raises(RuntimeError, match="40001"):
        channel._get_token()


def test_post_retries_on_invalid_token(monkeypatch):
    channel = _channel(stub_reply=False)
    calls, _ = _patch_urlopen(
        monkeypatch,
        [
            TOKEN_OK,
            {"errcode": 42001, "errmsg": "token expired"},
            {"errcode": 0, "access_token": "SECRET_TOK_new", "expires_in": 7200},
            {"errcode": 0, "errmsg": "ok"},
        ],
    )
    channel._post(SEND_URL, {"touser": "zhangsan"})
    assert len(calls) == 4  # 取 token → 失败 → 强制刷新 → 重试成功


def test_post_business_failure_raises(monkeypatch):
    channel = _channel(stub_reply=False)
    _patch_urlopen(monkeypatch, [TOKEN_OK, {"errcode": 81013, "errmsg": "user not found"}])
    with pytest.raises(RuntimeError, match="81013"):
        channel._post(SEND_URL, {"touser": "nobody"})


def test_reply_text_single_chat(monkeypatch):
    channel = _channel(stub_reply=False)
    calls, bodies = _patch_urlopen(monkeypatch, [TOKEN_OK, {"errcode": 0, "errmsg": "ok"}])
    assert channel._reply_text("结论", _msg()) is True
    assert calls[1].startswith(SEND_URL)
    assert bodies[1]["touser"] == "zhangsan"
    assert bodies[1]["agentid"] == 1000002


def test_reply_text_group_appchat(monkeypatch):
    channel = _channel(stub_reply=False)
    calls, bodies = _patch_urlopen(monkeypatch, [TOKEN_OK, {"errcode": 0, "errmsg": "ok"}])
    msg = _msg(chat_type="group", session_key="group:wr_1", chat_id="wr_1")
    assert channel._reply_text("结论", msg) is True
    assert calls[1].startswith(APPCHAT_SEND_URL)
    assert bodies[1]["chatid"] == "wr_1"


def test_reply_text_group_fallback_to_user(monkeypatch):
    channel = _channel(stub_reply=False)
    calls, _ = _patch_urlopen(
        monkeypatch,
        [TOKEN_OK, {"errcode": 86001, "errmsg": "chat not found"}, {"errcode": 0}],
    )
    msg = _msg(chat_type="group", session_key="group:wr_1", chat_id="wr_1")
    assert channel._reply_text("结论", msg) is True
    assert calls[1].startswith(APPCHAT_SEND_URL)
    assert calls[2].startswith(SEND_URL)


def test_reply_text_empty_protection(monkeypatch):
    channel = _channel(stub_reply=False)
    calls, bodies = _patch_urlopen(monkeypatch, [TOKEN_OK, {"errcode": 0}])
    assert channel._reply_text("   ", _msg()) is True
    assert len(calls) == 2  # 空内容被替换为默认提示，仍然发送
    assert bodies[1]["text"]["content"]  # 替换后的提示非空


def test_reply_text_failure_returns_false(monkeypatch):
    channel = _channel(stub_reply=False)

    def boom(req, timeout=10):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    assert channel._reply_text("结论", _msg()) is False


# ---------- HTTP 网关（回环真实起服） ----------


def test_http_gateway_roundtrip():
    channel = _channel()
    httpd = ThreadingHTTPServer(("127.0.0.1", 0), channel._make_handler())
    port = httpd.server_address[1]
    threading.Thread(target=httpd.serve_forever, daemon=True).start()
    try:
        echo = channel.encrypt_text("echo-9527")
        query = urllib.parse.urlencode(
            {
                "msg_signature": _sha1_signature(CALLBACK_TOKEN, TS, NONCE, echo),
                "timestamp": TS,
                "nonce": NONCE,
                "echostr": echo,
            }
        )
        url = f"http://127.0.0.1:{port}/wecom/callback?{query}"
        with urllib.request.urlopen(url, timeout=5) as resp:
            assert resp.read().decode() == "echo-9527"
        with pytest.raises(urllib.error.HTTPError) as exc_info:
            urllib.request.urlopen(f"http://127.0.0.1:{port}/other", timeout=5)
        assert exc_info.value.code == 404
    finally:
        httpd.shutdown()


def test_start_raises_without_crypto(monkeypatch):
    monkeypatch.setattr(importlib.util, "find_spec", lambda name: None)
    with pytest.raises(ConfigError, match="pycryptodome"):
        asyncio.run(_channel().start())


# ---------- 配置解析与 doctor ----------


def test_config_parses_wecom_section(tmp_path, monkeypatch):
    monkeypatch.setenv("WX_AGENT_ID", "1000002")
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
  wecom:
    enabled: true
    corp_id: ww123
    secret: sec
    agent_id: ${{WX_AGENT_ID}}
    token: tok
    aes_key: '{AES_KEY}'
    listen: "0.0.0.0:9000"
    callback_path: "/cb"
    allow_chats: [wr_1]
    allow_users: [zhangsan]
""",
        encoding="utf-8",
    )
    wecom = load_config(str(path)).channels.wecom
    assert wecom.enabled is True
    assert wecom.agent_id == 1000002
    assert wecom.listen == "0.0.0.0:9000"
    assert wecom.callback_path == "/cb"
    assert wecom.allow_chats == ("wr_1",)
    assert wecom.allow_users == ("zhangsan",)


def test_config_rejects_non_integer_agent_id(tmp_path):
    """agent_id 非整数 → ConfigError 点名字段，而不是裸 ValueError。"""
    path = tmp_path / "config.yaml"
    path.write_text(
        f"""
context:
  project_dir: {tmp_path.as_posix()}
channels:
  wecom:
    enabled: true
    corp_id: ww123
    secret: sec
    agent_id: abc
""",
        encoding="utf-8",
    )
    with pytest.raises(ConfigError, match="agent_id"):
        load_config(str(path))


def test_doctor_wecom_credentials():
    assert check_wecom_credentials(_config()).passed is True
    assert check_wecom_credentials(WeComConfig(enabled=True)).passed is False
    assert check_wecom_credentials(_config(aes_key="short")).passed is False
    assert check_wecom_credentials(_config(corp_id="${WX_CORP_ID}")).passed is False


def test_doctor_wecom_connectivity_success(monkeypatch):
    _patch_urlopen(monkeypatch, [TOKEN_OK])
    result = check_wecom_connectivity(CORP_ID, "sec")
    assert result.passed is True
    assert "SECRET_TOK_9f3a" not in result.detail  # token 内容不回显


def test_doctor_wecom_connectivity_business_error(monkeypatch):
    _patch_urlopen(monkeypatch, [{"errcode": 40001, "errmsg": "invalid credential"}])
    assert check_wecom_connectivity(CORP_ID, "bad").passed is False


def test_doctor_wecom_connectivity_http_error(monkeypatch):
    def raise_http_error(req, timeout=5):
        raise urllib.error.HTTPError(req.full_url, 503, "unavailable", {}, None)

    monkeypatch.setattr(urllib.request, "urlopen", raise_http_error)
    result = check_wecom_connectivity(CORP_ID, "sec")
    assert result.passed is False
    assert "503" in result.detail


def test_doctor_wecom_connectivity_network_error(monkeypatch):
    def raise_url_error(req, timeout=5):
        raise urllib.error.URLError("connection refused")

    monkeypatch.setattr(urllib.request, "urlopen", raise_url_error)
    assert check_wecom_connectivity(CORP_ID, "sec").passed is False
