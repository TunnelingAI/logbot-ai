"""Codex CLI 适配器：codex exec 无头模式。

- 新会话：codex exec --json <prompt>；复用：codex exec resume <session_id> --json <prompt>
- --json 逐行输出事件：thread.started 带 thread_id；item.completed(agent_message) 带回复文本
- prompt 优先走 argv；Windows .cmd shim 场景改走 stdin（未给位置参数时从 stdin 读取）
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


def parse_events(stdout: str) -> tuple[str, str | None]:
    """解析 codex exec --json 的 NDJSON 输出，返回 (回复文本, thread_id)。"""
    reply = ""
    session_id = None
    for raw_line in stdout.split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            continue
        if session_id is None:
            session_id = event.get("thread_id") or event.get("session_id")
        item = event.get("item") or {}
        text = ""
        if event.get("type") == "item.completed" and item.get("type") == "agent_message":
            text = item.get("text", "")
        elif event.get("type") == "agent_message":
            text = event.get("text") or item.get("text") or ""
        if text:
            reply = text  # 取最后一条 agent 消息
    return reply, session_id


class CodexAgent(AgentBackend):
    name = "codex"

    def __init__(
        self,
        project_dir: Path | str,
        model: str = "",
        timeout: int = DEFAULT_TIMEOUT,
        executable: str = "",
    ):
        super().__init__(project_dir, timeout)
        self.model = model
        self.executable, self.uses_shim = resolve_executable("codex", executable)

    def run(self, prompt: str, session_id: str | None = None) -> AgentResult:
        args = ["exec"]
        if session_id:
            args += ["resume", session_id]
            logger.info("复用 codex 会话: %s", session_id)
        else:
            logger.info("创建 codex 新会话")
        args.append("--json")
        if self.model:
            args += ["--model", self.model]

        if self.uses_shim:
            cmd = ["cmd.exe", "/c", self.executable, *args]
            stdin_text: str | None = prompt
        else:
            cmd = [self.executable, *args, prompt]
            stdin_text = None

        logger.info("执行 codex exec（消息长度 %d 字符）", len(prompt))
        result = run_process(cmd, self.project_dir, self.timeout, stdin_text=stdin_text)
        reply, new_session_id = parse_events(result.stdout)
        res = AgentResult(text=reply, session_id=new_session_id)

        if result.returncode != 0:
            res.ok = False
            res.retryable = True
            res.text = reply or (
                f"codex 执行失败（退出码 {result.returncode}）\n\nstderr:\n{result.stderr[:500]}"
            )
        elif not reply.strip():
            res.ok = False
            res.retryable = True
            res.text = "处理完成，但 AI 未返回文本内容。"
        return res
