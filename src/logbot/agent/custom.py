"""custom 适配器：命令模板接入任意支持无头模式的 CLI agent。

backend.command 为 argv 模板列表，支持占位符：
- {project_dir} → context.project_dir
- {prompt}      → 用户消息原文
模板不含 {prompt} 时，prompt 自动追加为最后一个参数。
始终 shell=False 执行（Windows 下建议模板首项直接指向真实 .exe，避免 .cmd shim 引号问题）。
不支持会话复用（每次均为全新上下文）。
"""

from __future__ import annotations

import logging
from pathlib import Path

from logbot.agent.base import DEFAULT_TIMEOUT, AgentBackend, AgentResult, run_process
from logbot.errors import ConfigError

logger = logging.getLogger(__name__)


class CustomAgent(AgentBackend):
    name = "custom"

    def __init__(
        self,
        project_dir: Path | str,
        command: tuple[str, ...] | list[str],
        timeout: int = DEFAULT_TIMEOUT,
    ):
        super().__init__(project_dir, timeout)
        if not command:
            raise ConfigError("backend.type=custom 必须配置 backend.command 命令模板")
        self.command = [str(part) for part in command]
        self.executable = self.command[0]

    def run(self, prompt: str, session_id: str | None = None) -> AgentResult:
        cmd: list[str] = []
        has_prompt_slot = False
        for part in self.command:
            if "{prompt}" in part:
                has_prompt_slot = True
                part = part.replace("{prompt}", prompt)
            cmd.append(part.replace("{project_dir}", str(self.project_dir)))
        if not has_prompt_slot:
            cmd.append(prompt)

        logger.info("执行 custom agent 命令模板: %s", " ".join(self.command))
        result = run_process(cmd, self.project_dir, self.timeout)
        res = AgentResult(text=result.stdout.strip())

        if result.returncode != 0:
            res.ok = False
            res.text = (
                f"custom agent 执行失败（退出码 {result.returncode}）\n\nstderr:\n"
                f"{result.stderr[:500]}"
            )
        elif not res.text:
            res.ok = False
            res.text = "处理完成，但 custom agent 未返回文本内容。"
        return res
