"""钉钉渠道：DingTalk Stream 长连接接收群消息，后台调用 agent 并回复。

与现网 dingtalk-bridge 行为保持一致：
- 收到消息立即回复"正在处理"（按内容预估取证耗时），处理放后台 task，不阻塞后续消息；
- 群/用户白名单 + "重置"指令清理会话；
- 统一 text 消息类型回复：钉钉 markdown 会被渲染成窄卡片（API 无宽度参数），
  发送前做 markdown→纯文本转换（textfmt.md_to_plain_text）。
"""

from __future__ import annotations

import asyncio
import logging
import re

import dingtalk_stream
import requests
from dingtalk_stream import AckMessage, CallbackMessage, ChatbotMessage

from logbot.conversation import ConversationRunner
from logbot.models import DingTalkConfig, SecurityConfig
from logbot.textfmt import md_to_plain_text

logger = logging.getLogger(__name__)

RESET_COMMANDS = ("重置", "/reset", "新会话")
REPLY_MAX_CHARS = 3000


def estimate_ack(text: str) -> str:
    """按消息内容预估取证耗时，生成即时回复文案。

    服务端日志为 SSH grep，秒级可拉；机器人端日志需下发上传指令+OSS 传输，分钟级。
    """
    lower = text.lower()
    has_sn = bool(re.search(r"\b[A-Za-z][A-Za-z0-9]{13,21}\b", text))
    robot_signals = (
        "机器人日志",
        "机器人端",
        "主板",
        "交互屏",
        "底盘",
        "嵌入式",
        "cloud_log",
        "车端",
        "app日志",
        "bag",
    )
    server_signals = (
        "服务端",
        "api日志",
        "protocol",
        "充电",
        "队列",
        "调度",
        "派发",
        "任务失败",
        "到点失败",
        "心跳",
    )
    if any(k in lower for k in robot_signals):
        return (
            "正在处理您的请求，请稍候...\n"
            "（含机器人端日志取证：需下发上传指令并等待 OSS 传输，预计 3~10 分钟）"
        )
    if has_sn:
        return (
            "正在处理您的请求，请稍候...\n"
            "（已识别机器人 SN：服务端日志约 1~3 分钟；若需机器人端日志，全程预计 3~10 分钟）"
        )
    if any(k in lower for k in server_signals):
        return "正在处理您的请求，请稍候...\n（服务端日志查询，预计 1~3 分钟）"
    return "正在处理您的请求，请稍候..."


def is_allowed(security: SecurityConfig, conversation_id: str, sender_id: str) -> bool:
    """群/用户白名单校验：空列表 = 不限制。"""
    if security.allow_conversations and conversation_id not in security.allow_conversations:
        return False
    if security.allow_senders and sender_id not in security.allow_senders:
        return False
    return True


class _DingTalkHandler(dingtalk_stream.ChatbotHandler):
    """SDK 回调处理器：仅做转发，业务逻辑都在 DingTalkChannel。"""

    def __init__(self, channel: DingTalkChannel):
        super().__init__()
        self.channel = channel

    async def process(self, callback_message: CallbackMessage):
        return await self.channel.process(callback_message)


class DingTalkChannel:
    """钉钉群消息渠道。"""

    name = "dingtalk"

    def __init__(
        self,
        config: DingTalkConfig,
        runner: ConversationRunner,
        security: SecurityConfig,
    ):
        self.config = config
        self.runner = runner
        self.security = security
        self._background_tasks: set[asyncio.Task] = set()

    async def start(self) -> None:
        """启动 Stream 长连接（阻塞直到连接退出）。"""
        credential = dingtalk_stream.Credential(self.config.client_id, self.config.client_secret)
        client = dingtalk_stream.DingTalkStreamClient(credential)
        client.register_callback_handler(
            dingtalk_stream.chatbot.ChatbotMessage.TOPIC,
            _DingTalkHandler(self),
        )
        logger.info("钉钉渠道已启动，等待群 @机器人 消息...")
        await client.start()

    async def process(self, callback_message: CallbackMessage):
        incoming = ChatbotMessage.from_dict(callback_message.data)
        incoming_text = ((incoming.text.content if incoming.text else "") or "").strip()
        sender_id = incoming.sender_staff_id or ""
        sender_nick = incoming.sender_nick or sender_id
        conversation_id = incoming.conversation_id or ""

        logger.info("[收到消息] %s: %s", sender_nick, incoming_text[:80])

        if not is_allowed(self.security, conversation_id, sender_id):
            logger.info("[拒绝] 非白名单来源: 群=%s 用户=%s", conversation_id, sender_nick)
            return AckMessage.STATUS_OK, "ok"

        # 重置会话指令：删除该群会话，下一条消息开启新会话
        if incoming_text in RESET_COMMANDS:
            try:
                self.runner.reset(self.name, conversation_id)
                msg = "已重置 agent 会话，下一条消息将开启新会话。"
                await asyncio.to_thread(self._reply_text, msg, incoming, "重置")
            except Exception as e:
                await asyncio.to_thread(self._reply_text, f"重置失败: {e}", incoming, "重置")
            return AckMessage.STATUS_OK, "ok"

        # 先回复"正在处理"（按消息内容预估耗时），再后台执行
        await asyncio.to_thread(self._reply_text, estimate_ack(incoming_text), incoming, "即时回复")

        task = asyncio.create_task(self._handle_incoming(incoming, conversation_id, incoming_text))
        self._background_tasks.add(task)
        task.add_done_callback(self._background_tasks.discard)
        return AckMessage.STATUS_OK, "ok"

    async def _handle_incoming(
        self, incoming: ChatbotMessage, conversation_id: str, incoming_text: str
    ) -> None:
        """后台处理：调用 agent 并回复结果。串行由 ConversationRunner 的锁保证。"""
        logger.info("[开始处理] 消息: %s", incoming_text[:60])
        reply = await self.runner.handle(self.name, conversation_id, incoming_text)
        logger.info("[处理完成] 回复长度: %d", len(reply))

        if len(reply) > REPLY_MAX_CHARS:
            reply = reply[:REPLY_MAX_CHARS] + "\n\n... (内容过长，已截断)"

        ok = await asyncio.to_thread(self._reply_text, reply, incoming, "AI结果回复")
        if ok:
            logger.info("[已回复] AI 结果已成功回复到钉钉群")
        else:
            logger.error("[回复失败] AI 结果未能回复到钉钉群，请查看上方错误日志")

    def _reply_text(self, text: str, incoming_message: ChatbotMessage, tag: str = "回复") -> bool:
        """HTTP POST 到 session_webhook，以 text 类型发送（气泡与普通对话等宽）。"""
        webhook = incoming_message.session_webhook
        if not webhook:
            logger.error("[%s] session_webhook 为空，无法回复", tag)
            return False

        # 空内容保护：钉钉消息 content 不能为空，否则返回 400202
        if not text or not text.strip():
            text = "处理完成，但未生成可回复的内容。"
            logger.warning("[%s] 原始回复为空，已替换为默认提示", tag)

        payload = {
            "msgtype": "text",
            "text": {"content": md_to_plain_text(text)},
            "at": {"atUserIds": [incoming_message.sender_staff_id]},
        }
        logger.info("[%s] webhook=%s..., 内容前200字: %s", tag, webhook[:60], text[:200])
        try:
            resp = requests.post(
                webhook,
                headers={"Content-Type": "application/json", "Accept": "*/*"},
                json=payload,
                timeout=10,
            )
            logger.info("[%s] text HTTP %s, 响应: %s", tag, resp.status_code, resp.text[:300])
            resp.raise_for_status()
            # 钉钉约定：HTTP 200 但 errcode!=0 表示业务失败（如 400202 空内容）
            try:
                errcode = int(resp.json().get("errcode", -1))
            except Exception:
                errcode = -1
            if errcode != 0:
                logger.warning("[%s] 发送失败 errcode=%s", tag, errcode)
            return errcode == 0
        except requests.exceptions.Timeout:
            logger.error("[%s] HTTP 请求超时", tag)
        except requests.exceptions.ConnectionError as e:
            logger.error("[%s] HTTP 连接失败: %s", tag, e)
        except requests.exceptions.HTTPError as e:
            logger.error("[%s] HTTP 错误: %s", tag, e)
        except Exception as e:
            logger.error("[%s] 未知异常: %s", tag, e, exc_info=True)
        return False
