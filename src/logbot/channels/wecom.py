"""企业微信渠道：自建应用回调模式（内置 HTTP 回调网关 + 主动接口回复）。

与钉钉/飞书渠道（channels/）行为同构：
- 收到消息立即回复"正在处理"（按内容预估取证耗时），处理放后台 task，不阻塞后续消息；
- 应用会话单聊直接触发；群聊会话 @机器人触发；
- 全局 security 白名单 + 渠道级 allow_chats/allow_users 白名单 + "重置"指令清理会话；
- 统一纯文本回复（textfmt.md_to_plain_text），发送前做空内容保护与长度截断。

接入方式（与长连接渠道不同，企微走 HTTP 回调）：
- 管理后台「接收消息」配置回调 URL → 内置回调网关（标准库 http.server，
  独立 daemon 线程）；公网可达与 TLS 由反向代理负责，网关本身只听 HTTP；
- URL 验证：企微 GET 回调地址，携带签名与加密 echostr，校验后返回解密明文；
- 消息推送：企微 POST 加密 XML，验签解密后经 run_coroutine_threadsafe 投递主事件循环，
  并立即返回空响应（企微要求 5 秒内响应，重活不在请求线程做）；
- 回复走主动接口：单聊 message/send（touser），群聊 appchat/send（chatid，
  失败且有发送者 userid 时降级私聊回复提问者）。

回调安全协议（企微标准）：
- 签名 = sha1(字典序拼接 token, timestamp, nonce, encrypt)；
- AES-256-CBC：key = base64decode(EncodingAESKey + "=")，IV = key[:16]；
- 明文结构 = random(16B) + msg_len(4B 大端) + msg + receiveid，PKCS7 填充（块 32）。
AES 依赖 pycryptodome（可选 extra）：pip install 'logbot-ai[wecom]'
"""

from __future__ import annotations

import asyncio
import base64
import hashlib
import importlib.util
import json
import logging
import os
import struct
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from logbot.channels.dingtalk import REPLY_MAX_CHARS, RESET_COMMANDS, estimate_ack
from logbot.conversation import ConversationRunner
from logbot.errors import ConfigError
from logbot.models import SecurityConfig, WeComConfig
from logbot.textfmt import md_to_plain_text

logger = logging.getLogger(__name__)

# 企微服务端接口
TOKEN_URL = "https://qyapi.weixin.qq.com/cgi-bin/gettoken"
SEND_URL = "https://qyapi.weixin.qq.com/cgi-bin/message/send"
APPCHAT_SEND_URL = "https://qyapi.weixin.qq.com/cgi-bin/appchat/send"

HTTP_TIMEOUT = 10  # 企微接口单请求超时（秒）
TOKEN_MARGIN = 300  # access_token 提前刷新余量（秒）
MAX_BODY = 64 * 1024  # 回调请求体上限
BLOCK = 32  # 回调协议 PKCS7 块大小
AES_KEY_LEN = 43  # EncodingAESKey 标准长度（解码后 32 字节）

# access_token 失效类 errcode：命中后强制刷新重试一次
_TOKEN_INVALID_CODES = {40014, 42001, 42009}

# 非文本消息（图片/文件/语音等）的礼貌提示
UNSUPPORTED_TYPE_REPLY = "暂仅支持文本消息，请改用文本发送（图片/文件/语音等暂不处理）。"


def _sha1_signature(token: str, timestamp: str, nonce: str, encrypt: str) -> str:
    """企微回调签名：四个参数字典序拼接后取 sha1。"""
    raw = "".join(sorted((token, timestamp, nonce, encrypt)))
    return hashlib.sha1(raw.encode()).hexdigest()  # noqa: S324 - 协议规定算法


def _pkcs7_pad(data: bytes) -> bytes:
    n = BLOCK - len(data) % BLOCK
    return data + bytes([n]) * n


def _pkcs7_unpad(data: bytes) -> bytes:
    if not data:
        raise ConfigError("解密失败：密文为空")
    n = data[-1]
    if n < 1 or n > BLOCK or data[-n:] != bytes([n]) * n:
        raise ConfigError("解密失败：密文填充非法")
    return data[:-n]


def _load_aes():
    """延迟导入 pycryptodome；未安装时抛出带安装指引的 ConfigError。"""
    if importlib.util.find_spec("Crypto") is None:
        raise ConfigError("渠道 wecom 依赖 pycryptodome：请先安装 pip install 'logbot-ai[wecom]'")
    from Crypto.Cipher import AES

    return AES


def parse_message_xml(xml_text: str) -> dict[str, str]:
    """解析解密后的消息 XML（企微消息体为单层结构，扁平取各叶子节点文本）。"""
    root = ET.fromstring(xml_text)
    return {child.tag: (child.text or "").strip() for child in root}


def clean_text(content: str) -> str:
    """剔除企微 @ 占位符（@_user_N）并压缩首尾空白。"""
    while "@_user_" in content:
        start = content.index("@_user_")
        end = start + len("@_user_")
        while end < len(content) and content[end].isdigit():
            end += 1
        content = content[:start] + content[end:]
    return " ".join(content.split())


def is_allowed(security: SecurityConfig, config: WeComConfig, chat_id: str, user_id: str) -> bool:
    """白名单校验：全局 security 与渠道级配置同时生效，任一命中不通过即拦截。

    每组白名单空列表 = 不限制（语义与钉钉/飞书渠道一致）。
    """
    for whitelist, value in (
        (security.allow_conversations, chat_id),
        (config.allow_chats, chat_id),
        (security.allow_senders, user_id),
        (config.allow_users, user_id),
    ):
        if whitelist and value not in whitelist:
            return False
    return True


@dataclass(frozen=True)
class _Incoming:
    """从企微回调中提取的轻量消息结构：后续业务逻辑只依赖它，便于测试。"""

    chat_type: str  # single=应用会话单聊；group=群聊会话
    session_key: str  # 会话隔离键（单聊 p2p:<userid>；群聊 group:<chatid>）
    user_id: str  # 发送者 userid（回复目标之一；旧形态群聊可能为空）
    chat_id: str  # 群聊会话 id（appchat/send 用；单聊为空）
    message_type: str  # text | image | voice ...
    text: str


class WecomChannel:
    """企业微信渠道：回调网关收消息，主动接口回复。"""

    name = "wecom"

    def __init__(
        self,
        config: WeComConfig,
        runner: ConversationRunner,
        security: SecurityConfig,
    ):
        self.config = config
        self.runner = runner
        self.security = security
        self._background_tasks: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None  # 主事件循环（start 时捕获）
        self._httpd: ThreadingHTTPServer | None = None
        self._token = ""
        self._token_expires_at = 0.0
        self._token_lock = threading.Lock()

    # ---------- 生命周期 ----------

    async def start(self) -> None:
        """启动回调网关：前置校验后监听 HTTP，本协程保持挂起（与钉钉阻塞语义一致）。"""
        self._aes_key()  # 配置前置校验：aes_key 合法性与 pycryptodome 可用性
        _load_aes()
        host, port = self._listen_address()
        self._loop = asyncio.get_running_loop()
        self._httpd = ThreadingHTTPServer((host, port), self._make_handler())
        threading.Thread(
            target=self._httpd.serve_forever, name="wecom-callback", daemon=True
        ).start()
        logger.info(
            "企微回调网关已监听 http://%s:%s%s（需公网反向代理指向该地址）",
            host,
            port,
            self.config.callback_path,
        )
        await asyncio.Event().wait()

    def _listen_address(self) -> tuple[str, int]:
        try:
            host, port_text = self.config.listen.rsplit(":", 1)
            return host or "127.0.0.1", int(port_text)
        except ValueError as e:
            raise ConfigError(
                f"渠道 wecom 的 listen 配置非法: {self.config.listen!r}（应形如 127.0.0.1:8080）"
            ) from e

    def _aes_key(self) -> bytes:
        try:
            key = base64.b64decode(self.config.aes_key + "=", validate=True)
        except ValueError as e:
            raise ConfigError("渠道 wecom 的 aes_key 不是合法 EncodingAESKey") from e
        if len(key) != 32:
            raise ConfigError("渠道 wecom 的 aes_key 解码后非 32 字节")
        return key

    # ---------- 回调协议（验签 / 解密 / 加密） ----------

    def verify_signature(self, signature: str, timestamp: str, nonce: str, encrypt: str) -> None:
        if _sha1_signature(self.config.token, timestamp, nonce, encrypt) != signature:
            raise ConfigError("回调签名校验失败")

    def decrypt(self, encrypt: str) -> str:
        """解密回调密文并校验 receiveid；失败转成带原因的 ConfigError。"""
        aes = _load_aes()
        key = self._aes_key()
        try:
            ciphertext = base64.b64decode(encrypt, validate=True)
        except ValueError as e:
            raise ConfigError("回调 encrypt 不是合法 Base64") from e
        if not ciphertext or len(ciphertext) % BLOCK != 0:
            raise ConfigError("回调密文长度非法")
        cipher = aes.new(key, aes.MODE_CBC, key[:16])
        plain = _pkcs7_unpad(cipher.decrypt(ciphertext))
        if len(plain) < 20:
            raise ConfigError("解密失败：明文结构过短")
        (msg_len,) = struct.unpack(">I", plain[16:20])
        end = 20 + msg_len
        if end > len(plain):
            raise ConfigError("解密失败：消息长度字段非法")
        receive_id = plain[end:].decode("utf-8", "replace")
        if receive_id != self.config.corp_id:
            raise ConfigError("解密失败：receiveid 与 corp_id 不匹配")
        return plain[20:end].decode("utf-8")

    def encrypt_text(self, message: str) -> str:
        """按回调协议加密文本（构造测试密文/被动回复时使用）。"""
        aes = _load_aes()
        key = self._aes_key()
        body = message.encode()
        raw = os.urandom(16) + struct.pack(">I", len(body)) + body + self.config.corp_id.encode()
        cipher = aes.new(key, aes.MODE_CBC, key[:16])
        return base64.b64encode(cipher.encrypt(_pkcs7_pad(raw))).decode()

    @staticmethod
    def _extract_encrypt(body: bytes) -> str:
        try:
            root = ET.fromstring(body)
        except ET.ParseError as e:
            raise ConfigError("回调 body 不是合法 XML") from e
        encrypt = (root.findtext("Encrypt") or "").strip()
        if not encrypt:
            raise ConfigError("回调 XML 缺少 Encrypt 字段")
        return encrypt

    def handle_callback(self, method: str, query: dict[str, str], body: bytes) -> tuple[int, str]:
        """处理一次回调请求（与 HTTP 服务器解耦，便于测试）。

        GET = URL 验证（返回解密后的 echostr 明文）；POST = 消息推送（返回空串）。
        协议校验失败返回 403，内部错误返回 500（响应体不含敏感信息）。
        """
        try:
            signature = query.get("msg_signature", "")
            timestamp = query.get("timestamp", "")
            nonce = query.get("nonce", "")
            if method == "GET":
                echo = query.get("echostr", "")
                self.verify_signature(signature, timestamp, nonce, echo)
                return 200, self.decrypt(echo)
            if method == "POST":
                encrypt = self._extract_encrypt(body)
                self.verify_signature(signature, timestamp, nonce, encrypt)
                self._dispatch(self.decrypt(encrypt))
                return 200, ""
            return 405, "method not allowed"
        except ConfigError as e:
            logger.warning("企微回调协议校验失败: %s", e)
            return 403, "forbidden"
        except Exception:
            logger.exception("企微回调处理异常")
            return 500, "internal error"

    def _dispatch(self, plain_xml: str) -> None:
        """解密后的消息投递主事件循环；本方法在 HTTP 线程执行，必须轻量。"""
        if self._loop is None:
            logger.error("企微回调到达时主事件循环未就绪，消息丢弃")
            return
        fields = parse_message_xml(plain_xml)
        chat_type = fields.get("ChatType", "single")
        from_user = fields.get("FromUserName", "")
        chat_id = fields.get("ChatId", "")
        user_id = from_user
        if chat_type == "group" and not chat_id:
            # 兼容旧推送形态：FromUserName 即群会话 id，发送者 userid 缺省
            chat_id, user_id = from_user, ""
        msg = _Incoming(
            chat_type=chat_type,
            session_key=f"group:{chat_id}" if chat_type == "group" else f"p2p:{user_id}",
            user_id=user_id,
            chat_id=chat_id,
            message_type=fields.get("MsgType", ""),
            text=clean_text(fields.get("Content", "")),
        )
        if not msg.text and msg.message_type == "text":
            return  # 空消息（仅 @ 无内容）：忽略，不回复
        asyncio.run_coroutine_threadsafe(self._process(msg), self._loop)

    # ---------- 消息处理（主事件循环执行，与飞书渠道同构） ----------

    async def _process(self, msg: _Incoming) -> None:
        """白名单 → 非文本提示 → 重置指令 → 即时回复 + 后台取证。"""
        scope_id = msg.chat_id or msg.user_id
        if not is_allowed(self.security, self.config, scope_id, msg.user_id):
            logger.info("[拒绝] 非白名单来源: 会话=%s 用户=%s", scope_id, msg.user_id)
            return

        if msg.message_type != "text":
            await asyncio.to_thread(self._reply_text, UNSUPPORTED_TYPE_REPLY, msg, "类型提示")
            return

        logger.info("[收到消息] %s: %s", msg.user_id or msg.chat_id, msg.text[:80])

        # 重置会话指令：删除该会话，下一条消息开启新会话（与钉钉/飞书一致）
        if msg.text in RESET_COMMANDS:
            try:
                self.runner.reset(self.name, msg.session_key)
                reply = "已重置 agent 会话，下一条消息将开启新会话。"
            except Exception as e:
                reply = f"重置失败: {e}"
            await asyncio.to_thread(self._reply_text, reply, msg, "重置")
            return

        # 先回复"正在处理"（按消息内容预估耗时），再后台执行
        await asyncio.to_thread(self._reply_text, estimate_ack(msg.text), msg, "即时回复")
        task = asyncio.create_task(self._handle_incoming(msg))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _handle_incoming(self, msg: _Incoming) -> None:
        """后台处理：调用 agent 并回复结果。串行由 ConversationRunner 的锁保证。"""
        logger.info("[开始处理] 消息: %s", msg.text[:60])
        reply = await self.runner.handle(self.name, msg.session_key, msg.text)
        logger.info("[处理完成] 回复长度: %d", len(reply))
        if len(reply) > REPLY_MAX_CHARS:
            reply = reply[:REPLY_MAX_CHARS] + "\n\n... (内容过长，已截断)"
        ok = await asyncio.to_thread(self._reply_text, reply, msg, "AI结果回复")
        if not ok:
            logger.error("[回复失败] AI 结果未能回复到企微会话，请查看上方错误日志")

    # ---------- 主动接口（access_token 缓存 + 发送） ----------

    def _fetch_token(self) -> tuple[str, int]:
        query = urllib.parse.urlencode(
            {"corpid": self.config.corp_id, "corpsecret": self.config.secret}
        )
        req = urllib.request.Request(f"{TOKEN_URL}?{query}")
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                data = json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"获取 access_token 失败: HTTP {e.code}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"获取 access_token 失败: 网络错误 {e.reason}") from e
        if data.get("errcode", -1) != 0 or not data.get("access_token"):
            raise RuntimeError(
                f"获取 access_token 失败: errcode={data.get('errcode')} errmsg={data.get('errmsg')}"
            )
        return str(data["access_token"]), int(data.get("expires_in", 7200))

    def _get_token(self, force: bool = False) -> str:
        """取 access_token：缓存有效期内直接复用，失效/强制时重新获取（线程安全）。"""
        with self._token_lock:
            if not force and self._token and time.time() < self._token_expires_at:
                return self._token
            token, expires = self._fetch_token()
            self._token = token
            self._token_expires_at = time.time() + expires - TOKEN_MARGIN
            return token

    @staticmethod
    def _request(url: str, payload: dict, token: str) -> dict:
        body = json.dumps(payload, ensure_ascii=False).encode()
        req = urllib.request.Request(
            f"{url}?access_token={token}",
            data=body,
            headers={"Content-Type": "application/json"},
        )
        try:
            with urllib.request.urlopen(req, timeout=HTTP_TIMEOUT) as resp:
                return json.loads(resp.read().decode())
        except urllib.error.HTTPError as e:
            raise RuntimeError(f"企微接口失败: HTTP {e.code}") from e
        except urllib.error.URLError as e:
            raise RuntimeError(f"企微接口失败: 网络错误 {e.reason}") from e

    def _post(self, url: str, payload: dict) -> dict:
        """调用企微接口：token 失效自动刷新重试一次；业务失败抛 RuntimeError。"""
        result = self._request(url, payload, self._get_token())
        if result.get("errcode") in _TOKEN_INVALID_CODES:
            result = self._request(url, payload, self._get_token(force=True))
        if result.get("errcode", -1) != 0:
            raise RuntimeError(
                f"企微接口失败: errcode={result.get('errcode')} errmsg={result.get('errmsg')}"
            )
        return result

    def _reply_text(self, text: str, msg: _Incoming, tag: str = "回复") -> bool:
        """主动接口发纯文本；失败记录错误日志并返回 False（不向上抛）。"""
        if not text or not text.strip():
            text = "处理完成，但未生成可回复的内容。"
            logger.warning("[%s] 原始回复为空，已替换为默认提示", tag)
        content = md_to_plain_text(text)
        try:
            if msg.chat_type == "group" and msg.chat_id:
                try:
                    self._post(
                        APPCHAT_SEND_URL,
                        {
                            "chatid": msg.chat_id,
                            "msgtype": "text",
                            "text": {"content": content},
                        },
                    )
                    logger.info("[%s] 群聊回复成功 chatid=%s", tag, msg.chat_id)
                    return True
                except RuntimeError as e:
                    if not msg.user_id:
                        raise
                    logger.warning("[%s] 群聊回复失败（%s），降级私聊回复 %s", tag, e, msg.user_id)
            if not msg.user_id:
                logger.error("[%s] 无可用回复目标（user_id 与 chat_id 均为空）", tag)
                return False
            self._post(
                SEND_URL,
                {
                    "touser": msg.user_id,
                    "msgtype": "text",
                    "agentid": self.config.agent_id,
                    "text": {"content": content},
                },
            )
            logger.info("[%s] 私聊回复成功 touser=%s", tag, msg.user_id)
            return True
        except Exception:
            logger.exception("[%s] 企微回复请求异常", tag)
            return False

    # ---------- HTTP 回调网关 ----------

    def _make_handler(self) -> type[BaseHTTPRequestHandler]:
        """构造回调请求处理器：只做路由与协议校验，重活不在请求线程执行。"""
        channel = self

        class _CallbackHandler(BaseHTTPRequestHandler):
            def do_GET(self) -> None:  # noqa: N802 - 标准库约定的方法名
                self._handle("GET")

            def do_POST(self) -> None:  # noqa: N802 - 标准库约定的方法名
                self._handle("POST")

            def _handle(self, method: str) -> None:
                parsed = urllib.parse.urlsplit(self.path)
                if parsed.path != channel.config.callback_path:
                    self._respond(404, "not found")
                    return
                length = int(self.headers.get("Content-Length") or 0)
                if length > MAX_BODY:
                    self._respond(413, "payload too large")
                    return
                body = self.rfile.read(length) if length > 0 else b""
                query = {k: v[0] for k, v in urllib.parse.parse_qs(parsed.query).items()}
                status, payload = channel.handle_callback(method, query, body)
                self._respond(status, payload)

            def _respond(self, status: int, payload: str) -> None:
                data = payload.encode("utf-8")
                self.send_response(status)
                self.send_header("Content-Type", "text/plain; charset=utf-8")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, format: str, *args) -> None:  # noqa: A002
                logger.debug("企微回调访问: %s", format % args)

        return _CallbackHandler
