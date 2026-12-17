"""opencode 适配器（默认后端）：开源、模型中立的编码 agent。

与现网 dingtalk-bridge 实现保持一致：
- Windows 下优先真实 opencode.exe 直调，绕开 .cmd shim + cmd.exe 的引号转义链；
- argv 数组 + shell=False，消息含空格/换行/引号/% 均安全；
- --format json 逐行输出事件，取最后一个 text part 作为回复，并记录 sessionID。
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

NPM_PACKAGE = "opencode-ai"
NPM_EXE = "opencode.exe"

# Windows CreateProcess 命令行总长上限 32767 字符；超过阈值改走 stdin
# （opencode run 不带位置参数时从 stdin 读 prompt，与 .cmd shim 场景一致）
STDIN_PROMPT_LIMIT = 8000


def parse_events(stdout: str) -> tuple[str, str | None]:
    """解析 opencode run --format json 的 NDJSON 输出，返回 (回复文本, sessionID)。"""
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
            session_id = event.get("sessionID")
        if event.get("type") == "text":
            text = (event.get("part") or {}).get("text", "")
            if text:
                reply = text  # 取最后一个 text part（与现网行为一致）
    return reply, session_id


class OpenCodeAgent(AgentBackend):
    name = "opencode"

    def __init__(
        self,
        project_dir: Path | str,
        model: str = "",
        timeout: int = DEFAULT_TIMEOUT,
        executable: str = "",
        attach_port: int = 0,
    ):
        super().__init__(project_dir, timeout)
        self.model = model
        self.attach_port = attach_port
        self.executable, self.uses_shim = resolve_executable(
            "opencode", executable, NPM_PACKAGE, NPM_EXE
        )
        logger.info(
            "opencode 可执行文件: %s%s",
            self.executable,
            "（.cmd shim，经 cmd.exe 调用）" if self.uses_shim else "",
        )

    def run(self, prompt: str, session_id: str | None = None) -> AgentResult:
        args = ["run"]
        if self.model:
            args += ["--model", self.model]
        args += ["--dir", str(self.project_dir), "--format", "json"]
        if session_id:
            args += ["--session", session_id]
            logger.info("复用会话: %s", session_id)
        else:
            logger.info("创建新会话")
        if self.attach_port:
            args += ["--attach", f"http://localhost:{self.attach_port}"]

        if self.uses_shim:
            # .cmd shim 无法被 CreateProcess 直接执行：经 cmd.exe /c，
            # prompt 改走 stdin，避免含空格/引号的消息被 cmd 拆散
            cmd = ["cmd.exe", "/c", self.executable, *args]
            stdin_text: str | None = prompt
        elif len(prompt) > STDIN_PROMPT_LIMIT:
            # 证据块可能很大（200 行 DTO 日志可达 MB 级），超出 CreateProcess
            # 32767 字符上限会导致 spawn 失败；超长 prompt 一律走 stdin
            cmd = [self.executable, *args]
            stdin_text = prompt
        else:
            cmd = [self.executable, *args, prompt]
            stdin_text = None

        logger.info("执行 opencode run（消息长度 %d 字符）", len(prompt))
        result = run_process(cmd, self.project_dir, self.timeout, stdin_text=stdin_text)
        reply, new_session_id = parse_events(result.stdout)
        res = AgentResult(text=reply, session_id=new_session_id)

        if result.returncode != 0:
            res.ok = False
            res.retryable = True
            res.text = (
                f"opencode 执行失败（退出码 {result.returncode}）\n\nstderr:\n{result.stderr[:500]}"
            )
            return res

        if not reply.strip():
            # 退出码 0 但无文本：常见于复用了失效/跨项目的会话导致上下文异常
            logger.warning("opencode 退出码 0 但无文本回复")
            res.ok = False
            res.retryable = True
            res.text = (
                "处理完成，但 AI 未返回文本内容。可能只执行了文件操作而无文字回复，请检查代码变更。"
            )
        return res
