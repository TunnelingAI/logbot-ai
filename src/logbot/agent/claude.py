"""Claude Code 适配器：claude -p 无头模式。

- prompt 统一走 stdin（官方支持），彻底规避各平台 shell 引号问题；
- --output-format json 输出单个 JSON 对象：{result, session_id, is_error, ...}；
- 会话复用：--resume <session_id>。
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

本文件由 logbot-ai 自动生成：Claude 以 CLAUDE.md 作为项目上下文入口，
角色与铁律请以 AGENTS.md 为准（已通过 @ 导入）。
"""


class ClaudeAgent(AgentBackend):
    name = "claude"
    context_file = "CLAUDE.md"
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
        self.executable, self.uses_shim = resolve_executable("claude", executable)

    def run(self, prompt: str, session_id: str | None = None) -> AgentResult:
        args = ["-p", "--output-format", "json"]
        if self.model:
            args += ["--model", self.model]
        if session_id:
            args += ["--resume", session_id]
            logger.info("复用 claude 会话: %s", session_id)
        else:
            logger.info("创建 claude 新会话")

        if self.uses_shim:
            cmd = ["cmd.exe", "/c", self.executable, *args]
        else:
            cmd = [self.executable, *args]

        logger.info("执行 claude -p（消息长度 %d 字符）", len(prompt))
        result = run_process(cmd, self.project_dir, self.timeout, stdin_text=prompt)

        try:
            data = json.loads(result.stdout)
        except json.JSONDecodeError:
            data = {}
        if not isinstance(data, dict):
            data = {}

        text = str(data.get("result") or "")
        new_session_id = data.get("session_id") or session_id
        res = AgentResult(text=text, session_id=new_session_id)

        if result.returncode != 0 or data.get("is_error"):
            res.ok = False
            res.retryable = True
            res.text = text or (
                f"claude 执行失败（退出码 {result.returncode}）\n\nstderr:\n{result.stderr[:500]}"
            )
        elif not text.strip():
            res.ok = False
            res.retryable = True
            res.text = "处理完成，但 AI 未返回文本内容。"
        return res
