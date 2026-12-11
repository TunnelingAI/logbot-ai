"""Gemini CLI 适配器：gemini -p 无头模式。

- 新会话：gemini -p <prompt> --output-format json，输出 {response, stats, ...}
- 会话复用：--resume <session_id>；旧版本无此参数时会报错，
  由 ConversationRunner 自动降级为新会话重试，功能不受影响
- Windows .cmd shim 场景 prompt 改走 stdin（非 TTY 时 gemini 从 stdin 读取）
"""

from __future__ import annotations

import json
import logging
from pathlib import Path

from logbot.agent.base import (
    DEFAULT_TIMEOUT,
    AgentBackend,
    AgentResult,
    resolve_executable,
    run_process,
)

logger = logging.getLogger(__name__)

_CONTEXT_POINTER = """@AGENTS.md

本文件由 logbot-ai 自动生成：Gemini CLI 以 GEMINI.md 作为项目上下文入口，
角色与铁律请以 AGENTS.md 为准（已通过 @ 导入）。
"""


class GeminiAgent(AgentBackend):
    name = "gemini"
    context_file = "GEMINI.md"
    context_pointer = _CONTEXT_POINTER

    def __init__(
        self,
        project_dir: Path | str,
        model: str = "",
        timeout: int = DEFAULT_TIMEOUT,
        executable: str = "",
    ):
        super().__init__(project_dir, timeout)
        self.model = model
        self.executable, self.uses_shim = resolve_executable("gemini", executable)

    def run(self, prompt: str, session_id: str | None = None) -> AgentResult:
        args = []
        if self.model:
            args += ["--model", self.model]
        if session_id:
            args += ["--resume", session_id]
            logger.info("复用 gemini 会话: %s", session_id)
        else:
            logger.info("创建 gemini 新会话")
        args += ["--output-format", "json"]

        if self.uses_shim:
            cmd = ["cmd.exe", "/c", self.executable, *args]
            stdin_text: str | None = prompt
        else:
            cmd = [self.executable, "-p", prompt, *args]
            stdin_text = None

        logger.info("执行 gemini -p（消息长度 %d 字符）", len(prompt))
        result = run_process(cmd, self.project_dir, self.timeout, stdin_text=stdin_text)

        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            data = {}

        text = str(data.get("response") or "")
        new_session_id = data.get("session_id") or session_id
        res = AgentResult(text=text, session_id=new_session_id)

        if result.returncode != 0:
            res.ok = False
            res.retryable = True
            res.text = text or (
                f"gemini 执行失败（退出码 {result.returncode}）\n\nstderr:\n{result.stderr[:500]}"
            )
        elif not text.strip():
            res.ok = False
            res.retryable = True
            res.text = "处理完成，但 AI 未返回文本内容。"
        return res
