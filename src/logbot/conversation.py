"""会话编排：取证编排 + agent 调用 + 会话存取 + 失败降级，与具体渠道解耦。

消息先经确定性取证编排（forensics.collect_evidence）：提取到检索标识且配置了
日志源时逐源拉取证据——有证据则把证据块拼进 prompt 交模型归因；无证据则把
逐源原因拼进 prompt 交模型补充排查（模型仍取不到证据时须如实说明，不臆测），
模型调用失败时才退回确定性的逐源原因回复。
同一 agent 调用串行执行（asyncio.Lock）；复用会话异常时自动降级新会话重试一次。
"""

from __future__ import annotations

import asyncio
import logging
import subprocess

from logbot.agent.base import AgentBackend
from logbot.forensics import (
    ForensicsContext,
    build_evidence_prompt,
    build_no_evidence_prompt,
    build_no_evidence_reply,
    collect_evidence,
)
from logbot.logsource.base import LogSource
from logbot.session import SessionStore

logger = logging.getLogger(__name__)


class ConversationRunner:
    """按 渠道+群 隔离会话，串行执行 agent 调用，异常统一转为可回复文案。"""

    def __init__(
        self,
        agent: AgentBackend,
        sessions: SessionStore,
        logsources: tuple[LogSource, ...] = (),
    ):
        self.agent = agent
        self.sessions = sessions
        self.logsources = logsources  # 空元组 = 纯对话模式（消息不做取证编排）
        self._lock = asyncio.Lock()

    async def handle(self, channel: str, conversation_id: str, prompt: str) -> str:
        """处理一条用户消息，返回要回复的文本（不抛异常）。"""
        async with self._lock:
            return await asyncio.to_thread(self._run_sync, channel, conversation_id, prompt)

    def reset(self, channel: str, conversation_id: str) -> None:
        """删除该群会话，下一条消息开启新会话。"""
        self.sessions.delete(channel, conversation_id)

    def _run_sync(self, channel: str, conversation_id: str, prompt: str) -> str:
        forensics: ForensicsContext | None = None
        try:
            # 取证编排（确定性解析+拉取，不调模型）：消息含检索标识且配置了日志源才介入
            forensics = collect_evidence(prompt, self.logsources)
            if forensics is not None:
                if forensics.has_evidence:
                    prompt = build_evidence_prompt(prompt, forensics)
                else:
                    # 管线未命中：把逐源原因交模型，让它用自己的技能/工具补充排查
                    logger.info("取证无证据，转交模型补充排查: 标识=%s", forensics.identifier)
                    prompt = build_no_evidence_prompt(prompt, forensics)
            reused = self.sessions.get(channel, conversation_id)
            result = self.agent.invoke(prompt, reused)
            if reused and result.retryable:
                # 复用会话响应异常（执行失败或无文本回复）：会话污染自愈
                logger.warning("复用会话响应异常，自动降级为新会话重试")
                self.sessions.delete(channel, conversation_id)
                result = self.agent.invoke(prompt, None)
            if result.session_id:
                self.sessions.save(channel, conversation_id, result.session_id)
            if not result.ok:
                return self._no_evidence_fallback(forensics, result.text)
            return result.text
        except subprocess.TimeoutExpired:
            logger.error("agent 调用超时（%s 秒）", self.agent.timeout)
            return self._no_evidence_fallback(
                forensics,
                f"处理超时（超过 {self.agent.timeout} 秒）。取证类任务需拉取机器人日志，"
                "耗时较长，建议缩小时间范围后重试。",
            )
        except FileNotFoundError:
            logger.error("未找到 %s 命令", self.agent.name)
            return self._no_evidence_fallback(
                forensics,
                f"未找到 {self.agent.name} 命令，请确认已安装并在 PATH 中"
                "（或通过 backend.executable 指定可执行文件路径）。",
            )
        except Exception as e:
            logger.exception("agent 调用异常")
            return self._no_evidence_fallback(forensics, f"处理出错: {e}")

    @staticmethod
    def _no_evidence_fallback(forensics: ForensicsContext | None, error: str) -> str:
        """管线未命中且模型没能给出答复：先给确定性的逐源原因，再附模型失败说明。"""
        if forensics is None or forensics.has_evidence:
            return error
        return f"{build_no_evidence_reply(forensics)}\n\n（模型补充排查未完成：{error}）"
