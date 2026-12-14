"""飞书渠道：lark-oapi WebSocket 长连接订阅 im.message.receive_v1，后台调用 agent 并回复。

与钉钉渠道（channels/dingtalk.py）行为同构：
- 收到消息立即回复"正在处理"（按内容预估取证耗时），处理放后台 task，不阻塞后续消息；
- 私聊（p2p）直接触发；群聊需 @机器人才触发（从事件 mentions 判断）；
- 全局 security 白名单 + 渠道级 allow_chats/allow_users 白名单 + "重置"指令清理会话；
- 统一 text 类型回复：回复走 im.v1.message.reply，发送前做 markdown→纯文本转换
  （textfmt.md_to_plain_text），回复失败记录错误日志。

SDK 接入要点（官方 SDK lark-oapi，可选 extra 安装）：
- 延迟导入：模块顶层不 import lark_oapi，未安装时启动报清晰的中文错误提示；
- SDK 的 ws.Client 自管事件循环且 start() 同步阻塞，不能混入主事件循环，
  因此把长连接放到独立 daemon 线程运行；事件回调在 ws 线程执行，
  通过 run_coroutine_threadsafe 把消息投递回主事件循环，回调本身即时返回
  （长连接模式下 ack 由 SDK 在回调返回后完成，天然规避飞书 3 秒超时问题）。
"""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import threading
from dataclasses import dataclass

from logbot.channels.dingtalk import REPLY_MAX_CHARS, RESET_COMMANDS, estimate_ack
from logbot.conversation import ConversationRunner
from logbot.errors import ConfigError
from logbot.models import FeishuConfig, SecurityConfig
from logbot.textfmt import md_to_plain_text

logger = logging.getLogger(__name__)

# 非文本消息（图片/文件/富文本等）的礼貌提示
UNSUPPORTED_TYPE_REPLY = "暂仅支持文本消息，请改用文本发送（图片/文件/富文本等暂不处理）。"


@dataclass(frozen=True)
class _Incoming:
    """从飞书事件中提取的轻量消息结构：后续业务逻辑只依赖它，便于测试。"""

    message_id: str
    chat_id: str
    chat_type: str  # group | p2p
    message_type: str  # text | image | post ...
    text: str
    sender_id: str  # 发送者 open_id
    mention_keys: tuple[str, ...]  # @占位符列表（仅用户/机器人类型 mention）


def is_allowed(
    security: SecurityConfig, config: FeishuConfig, chat_id: str, open_id: str
) -> bool:
    """白名单校验：全局 security 与渠道级配置同时生效，任一命中不通过即拦截。

    每组白名单空列表 = 不限制（语义与钉钉渠道一致）。
    """
    for whitelist, value in (
        (security.allow_conversations, chat_id),
        (config.allow_chats, chat_id),
        (security.allow_senders, open_id),
        (config.allow_users, open_id),
    ):
        if whitelist and value not in whitelist:
            return False
    return True


def should_trigger(chat_type: str, mention_keys: tuple[str, ...]) -> bool:
    """触发判断：私聊（p2p）直接触发；群聊必须 @机器人才触发。

    注：mentions 中同时包含 @其他人 的占位符，这里按"事件里有用户类 mention"
    近似判断（机器人未被 @ 时飞书通常不下发群消息，且 @他人 场景极少误触发取证）。
    """
    if chat_type == "p2p":
        return True
    return bool(mention_keys)


def extract_text(content: str, mention_keys: tuple[str, ...] = ()) -> str:
    """从 text 类型消息的 content（JSON 串）提取纯文本，并剔除 @占位符。

    content 形如 {"text":"@_user_1 帮我查日志"}；JSON 解析失败时按原文返回。
    """
    try:
        payload = json.loads(content) if content else {}
    except ValueError:
        return content.strip()
    if not isinstance(payload, dict):
        return ""
    text = str(payload.get("text", "") or "")
    for key in mention_keys:
        text = text.replace(key, "")
    return text.strip()


def _import_sdk():
    """延迟导入飞书官方 SDK；未安装时抛出带安装指引的 ImportError。

    只允许在 ws 线程内调用：lark_oapi.ws 在导入时会抓取/创建当前线程的事件循环，
    在主事件循环运行中导入会污染模块级 loop 引用。
    """
    try:
        import lark_oapi
        from lark_oapi.api.im.v1 import ReplyMessageRequest, ReplyMessageRequestBody
        from lark_oapi.event.dispatcher_handler import EventDispatcherHandler
        from lark_oapi.ws import Client as WsClient
    except ImportError as e:
        raise ImportError(
            "飞书渠道需要官方 SDK：请先安装 pip install 'logbot-ai[feishu]'，再重新启动"
        ) from e
    return lark_oapi, EventDispatcherHandler, WsClient, ReplyMessageRequest, ReplyMessageRequestBody


class FeishuChannel:
    """飞书群消息渠道。"""

    name = "feishu"

    def __init__(
        self,
        config: FeishuConfig,
        runner: ConversationRunner,
        security: SecurityConfig,
    ):
        self.config = config
        self.runner = runner
        self.security = security
        self._background_tasks: set[asyncio.Task] = set()
        self._loop: asyncio.AbstractEventLoop | None = None  # 主事件循环（start 时捕获）
        self._api_client = None  # lark_oapi.Client，ws 线程构建后缓存
        self._reply_types: tuple | None = None  # (ReplyMessageRequest, ReplyMessageRequestBody)

    async def start(self) -> None:
        """启动飞书渠道：SDK 可用性前置校验后，把长连接放到独立线程运行。

        ws 线程为 daemon 线程并阻塞运行 SDK start()；本协程保持挂起（与钉钉渠道
        阻塞语义一致），保证 asyncio.gather 不会提前退出。
        """
        if importlib.util.find_spec("lark_oapi") is None:
            raise ConfigError(
                "渠道 feishu 需要官方 SDK：请先安装 pip install 'logbot-ai[feishu]'"
            )
        self._loop = asyncio.get_running_loop()
        threading.Thread(target=self._run_ws, name="feishu-ws", daemon=True).start()
        await asyncio.Event().wait()

    def _run_ws(self) -> None:
        """ws 线程主体：构建 API 客户端与事件分发器，阻塞运行长连接。"""
        try:
            lark_oapi, dispatcher_cls, ws_client_cls, request_cls, body_cls = _import_sdk()
        except ImportError as e:
            logger.error("%s", e)
            return
        self._reply_types = (request_cls, body_cls)
        self._api_client = (
            lark_oapi.Client.builder()
            .app_id(self.config.app_id)
            .app_secret(self.config.app_secret)
            .build()
        )
        dispatcher = (
            dispatcher_cls.builder("", "")
            .register_p2_im_message_receive_v1(self._on_event)
            .build()
        )
        ws = ws_client_cls(
            self.config.app_id, self.config.app_secret, event_handler=dispatcher
        )
        logger.info("飞书渠道已启动，等待消息（私聊直接触发；群聊需 @机器人）...")
        try:
            ws.start()
        except Exception as e:  # 长连接断开/凭据错误等：日志可见，线程退出
            logger.error("飞书长连接异常退出: %s", e, exc_info=True)

    def _on_event(self, data) -> None:
        """SDK 事件回调（ws 线程执行）：只做轻量解析与投递，尽快返回以完成 ack。

        重活（白名单/回复/取证）全部经 run_coroutine_threadsafe 转投主事件循环。
        """
        event = getattr(data, "event", None)
        message = getattr(event, "message", None)
        if message is None or self._loop is None:
            return
        mention_keys = tuple(
            m.key
            for m in (message.mentions or [])
            if getattr(m, "mentioned_type", "") == "user"
        )
        msg = _Incoming(
            message_id=message.message_id or "",
            chat_id=message.chat_id or "",
            chat_type=message.chat_type or "",
            message_type=message.message_type or "",
            text=extract_text(message.content or "", mention_keys)
            if (message.message_type or "") == "text"
            else "",
            sender_id=getattr(
                getattr(getattr(event, "sender", None), "sender_id", None), "open_id", ""
            )
            or "",
            mention_keys=mention_keys,
        )
        if not should_trigger(msg.chat_type, msg.mention_keys):
            return  # 群聊未 @机器人：忽略，不回复
        asyncio.run_coroutine_threadsafe(self._process(msg), self._loop)

    async def _process(self, msg: _Incoming) -> None:
        """主事件循环处理：白名单 → 非文本提示 → 重置指令 → 即时回复 + 后台取证。"""
        if not is_allowed(self.security, self.config, msg.chat_id, msg.sender_id):
            logger.info("[拒绝] 非白名单来源: 群=%s 用户=%s", msg.chat_id, msg.sender_id)
            return

        # 非文本消息：礼貌提示不支持（文本消息优先）
        if msg.message_type != "text":
            ok = await asyncio.to_thread(self._reply_text, UNSUPPORTED_TYPE_REPLY, msg, "类型提示")
            if not ok:
                logger.error("[类型提示] 不支持消息类型的提示回复失败")
            return

        logger.info("[收到消息] %s: %s", msg.sender_id, msg.text[:80])

        # 重置会话指令：删除该群会话，下一条消息开启新会话（与钉钉渠道一致）
        if msg.text in RESET_COMMANDS:
            try:
                self.runner.reset(self.name, msg.chat_id)
                reply = "已重置 agent 会话，下一条消息将开启新会话。"
                await asyncio.to_thread(self._reply_text, reply, msg, "重置")
            except Exception as e:
                await asyncio.to_thread(self._reply_text, f"重置失败: {e}", msg, "重置")
            return

        # 先回复"正在处理"（按消息内容预估耗时），再后台执行
        await asyncio.to_thread(self._reply_text, estimate_ack(msg.text), msg, "即时回复")

        task = asyncio.create_task(self._handle_incoming(msg))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)

    async def _handle_incoming(self, msg: _Incoming) -> None:
        """后台处理：调用 agent 并回复结果。串行由 ConversationRunner 的锁保证。"""
        logger.info("[开始处理] 消息: %s", msg.text[:60])
        reply = await self.runner.handle(self.name, msg.chat_id, msg.text)
        logger.info("[处理完成] 回复长度: %d", len(reply))

        if len(reply) > REPLY_MAX_CHARS:
            reply = reply[:REPLY_MAX_CHARS] + "\n\n... (内容过长，已截断)"

        ok = await asyncio.to_thread(self._reply_text, reply, msg, "AI结果回复")
        if ok:
            logger.info("[已回复] AI 结果已成功回复到飞书会话")
        else:
            logger.error("[回复失败] AI 结果未能回复到飞书会话，请查看上方错误日志")

    def _reply_text(self, text: str, msg: _Incoming, tag: str = "回复") -> bool:
        """im.v1.message.reply 回纯文本；失败记录错误日志并返回 False。"""
        if self._api_client is None or self._reply_types is None or not msg.message_id:
            logger.error("[%s] 飞书 API 客户端未就绪或 message_id 为空，无法回复", tag)
            return False

        # 空内容保护：避免发出空气泡
        if not text or not text.strip():
            text = "处理完成，但未生成可回复的内容。"
            logger.warning("[%s] 原始回复为空，已替换为默认提示", tag)

        request_cls, body_cls = self._reply_types
        content = json.dumps({"text": md_to_plain_text(text)}, ensure_ascii=False)
        request = (
            request_cls.builder()
            .message_id(msg.message_id)
            .request_body(body_cls.builder().content(content).msg_type("text").build())
            .build()
        )
        try:
            resp = self._api_client.im.v1.message.reply(request)
        except Exception as e:
            logger.error("[%s] 回复请求异常: %s", tag, e, exc_info=True)
            return False
        if resp is None or not getattr(resp, "success", False):
            logger.error(
                "[%s] 回复失败 code=%s msg=%s",
                tag,
                getattr(resp, "code", "?"),
                getattr(resp, "msg", "?"),
            )
            return False
        logger.info("[%s] 回复成功 message_id=%s", tag, msg.message_id)
        return True
