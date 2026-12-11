"""agent 后端工厂：按 backend.type 分发到具体适配器。

已支持：opencode（默认，开源模型中立）/ claude / codex / gemini / custom（命令模板兜底）。
新增 agent 只需实现 AgentBackend 并在 _BACKENDS 注册一行。
"""

from __future__ import annotations

from pathlib import Path

from logbot.agent.base import AgentBackend, AgentResult
from logbot.agent.claude import ClaudeAgent
from logbot.agent.codex import CodexAgent
from logbot.agent.custom import CustomAgent
from logbot.agent.gemini import GeminiAgent
from logbot.agent.opencode import OpenCodeAgent
from logbot.errors import ConfigError
from logbot.models import SUPPORTED_BACKENDS, BackendConfig

_BACKENDS = {
    "opencode": OpenCodeAgent,
    "claude": ClaudeAgent,
    "codex": CodexAgent,
    "gemini": GeminiAgent,
}

__all__ = [
    "AgentBackend",
    "AgentResult",
    "ClaudeAgent",
    "CodexAgent",
    "CustomAgent",
    "GeminiAgent",
    "OpenCodeAgent",
    "create_agent",
]


def create_agent(
    backend: BackendConfig,
    project_dir: Path | str,
    skills_context: str = "",
) -> AgentBackend:
    """按配置实例化 agent 适配器；type 非法时抛 ConfigError。

    skills_context 为渲染好的取证手册注入段（空 = 不注入），统一挂到基类属性上。
    """
    if backend.type == "custom":
        agent: AgentBackend = CustomAgent(project_dir, backend.command, timeout=backend.timeout)
    else:
        cls = _BACKENDS.get(backend.type)
        if cls is None:
            supported = "/".join(SUPPORTED_BACKENDS)
            raise ConfigError(f"不支持的 backend.type: {backend.type}（可选: {supported}）")
        kwargs = {
            "model": backend.model,
            "timeout": backend.timeout,
            "executable": backend.executable,
        }
        if backend.type == "opencode":
            kwargs["attach_port"] = backend.attach_port
        agent = cls(project_dir, **kwargs)
    agent.skills_context = skills_context
    return agent
