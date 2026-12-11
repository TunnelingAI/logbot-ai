"""会话编排：agent 调用 + 会话存取 + 失败降级，与具体渠道解耦。

同一 agent 调用串行执行（asyncio.Lock）；复用会话异常时自动降级新会话重试一次。
"""

from __future__ import annotations

import asyncio
import logging
import subprocess

from logbot.agent.base import AgentBackend
from logbot.session import SessionStore

logger = logging.getLogger(__name__)


class ConversationRunner:
    """按 渠道+群 隔离会话，串行执行 agent 调用，异常统一转为可回复文案。"""

    def __init__(self, agent: AgentBackend, sessions: SessionStore):
        self.agent = agent
        self.sessions = sessions
        self._lock = asyncio.Lock()

    async def handle(self, channel: str, conversation_id: str, prompt: str) -> str:
        """处理一条用户消息，返回要回复的文本（不抛异常）。"""
        async with self._lock:
            return await asyncio.to_thread(self._run_sync, channel, conversation_id, prompt)

    def reset(self, channel: str, conversation_id: str) -> None:
        """删除该群会话，下一条消息开启新会话。"""
        self.sessions.delete(channel, conversation_id)

    def _run_sync(self, channel: str, conversation_id: str, prompt: str) -> str:
        try:
            reused = self.sessions.get(channel, conversation_id)
            result = self.agent.invoke(prompt, reused)
            if reused and result.retryable:
                # 复用会话响应异常（执行失败或无文本回复）：会话污染自愈
                logger.warning("复用会话响应异常，自动降级为新会话重试")
                self.sessions.delete(channel, conversation_id)
                result = self.agent.invoke(prompt, None)
            if result.session_id:
                self.sessions.save(channel, conversation_id, result.session_id)
            return result.text
        except subprocess.TimeoutExpired:
            logger.error("agent 调用超时（%s 秒）", self.agent.timeout)
            return (
                f"处理超时（超过 {self.agent.timeout} 秒）。取证类任务需拉取机器人日志，"
                "耗时较长，建议缩小时间范围后重试。"
            )
        except FileNotFoundError:
            logger.error("未找到 %s 命令", self.agent.name)
            return (
                f"未找到 {self.agent.name} 命令，请确认已安装并在 PATH 中"
                "（或通过 backend.executable 指定可执行文件路径）。"
            )
        except Exception as e:
            logger.exception("agent 调用异常")
            return f"处理出错: {e}"
