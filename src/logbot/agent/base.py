"""agent 后端协议：无头 CLI 的统一调用契约。

契约：cwd + prompt → stdout（非交互、自动执行、不等待人工输入）。
各适配器只负责"怎么调命令、怎么解析输出"；会话复用/失败降级重试
由 ConversationRunner 统一处理，适配器保持无状态。

上下文入口文件差异（同一份 AGENTS.md 角色铁律，各 agent 读取入口不同）：
- opencode / codex：直接读 AGENTS.md
- claude：读 CLAUDE.md → 首次启动生成指向 AGENTS.md 的 @ 导入指针
- gemini：读 GEMINI.md → 同上
"""

from __future__ import annotations

import abc
import os
import shutil
import subprocess
from dataclasses import dataclass
from pathlib import Path

DEFAULT_TIMEOUT = 600


@dataclass
class AgentResult:
    """一次 agent 调用的结果。text 永远是"要回复给用户的话"。"""

    text: str = ""
    session_id: str | None = None
    ok: bool = True
    retryable: bool = False  # True 表示复用会话异常，值得降级为新会话重试


class AgentBackend(abc.ABC):
    """所有 agent 适配器的基类。"""

    name: str = "agent"
    # 该 agent 读取的项目上下文入口文件（None 表示直接读 AGENTS.md，无需桥接）
    context_file: str | None = None
    context_pointer: str = ""

    def __init__(
        self,
        project_dir: Path | str,
        timeout: int = DEFAULT_TIMEOUT,
        skills_context: str = "",
    ):
        self.project_dir = Path(project_dir)
        self.timeout = timeout
        self.executable: str = ""  # 解析后的可执行文件
        self.uses_shim: bool = False  # Windows .cmd shim（经 cmd.exe /c 调用，prompt 走 stdin）
        self.skills_context = skills_context  # 取证手册注入段（空 = 不注入，行为与基线一致）

    def build_prompt(self, prompt: str, session_id: str | None = None) -> str:
        """组装最终发给模型的 prompt：新会话首轮前置换入取证手册段。

        复用会话时手册已随首轮进入会话上下文，不重复注入；
        无手册（skills_context 为空）时原样返回，与基线行为完全一致。
        """
        if not self.skills_context or session_id:
            return prompt
        return f"{self.skills_context}\n\n---\n\n{prompt}"

    def invoke(self, prompt: str, session_id: str | None = None) -> AgentResult:
        """统一调用入口：注入上下文后执行 run（调用方应使用 invoke 而非直接 run）。"""
        return self.run(self.build_prompt(prompt, session_id), session_id)

    def ensure_context(self) -> bool:
        """确保上下文入口文件存在；缺失时生成指向 AGENTS.md 的指针文件。返回是否新建。"""
        if not self.context_file or not self.project_dir.is_dir():
            return False
        target = self.project_dir / self.context_file
        if target.exists():
            return False
        try:
            target.write_text(self.context_pointer, encoding="utf-8")
        except OSError:
            return False
        return True

    @abc.abstractmethod
    def run(self, prompt: str, session_id: str | None = None) -> AgentResult:
        """执行一次无头调用。prompt 为用户消息原文（可含空格/换行/引号）。"""


def run_process(
    cmd: list[str],
    cwd: Path | str,
    timeout: int,
    stdin_text: str | None = None,
) -> subprocess.CompletedProcess:
    """argv 数组 + shell=False 执行子进程。

    OS 原生传参：消息含空格/换行/引号/%/& 均安全，
    绕开 Windows .cmd shim + cmd.exe 的引号转义链。
    """
    return subprocess.run(
        cmd,
        input=stdin_text,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
        cwd=str(cwd),
        env=os.environ.copy(),
        shell=False,
    )


def resolve_executable(
    name: str,
    explicit: str = "",
    npm_package: str = "",
    npm_exe: str = "",
) -> tuple[str, bool]:
    """定位 CLI 可执行文件，返回 (路径, 是否为 Windows 脚本 shim)。

    npm 全局安装的 CLI 在 Windows 上通常是 .cmd shim，CreateProcess 无法直接执行，
    需经 cmd.exe /c 包一层（此时 prompt 改走 stdin，避免被 cmd 拆散引号）。
    能找到包内真实 exe 时优先直调（最稳路径）。
    """
    if explicit:
        candidate = Path(explicit)
        if candidate.is_file():
            return str(candidate), _is_shim(candidate.name)
        found = shutil.which(explicit)
        if found:
            return found, _is_shim(found)
        raise FileNotFoundError(f"backend.executable 配置的路径不存在: {explicit}")

    found = shutil.which(name)
    if not found:
        return name, False  # 交给 subprocess 报"未找到命令"
    if _is_shim(found) and npm_package:
        real = _npm_real_exe(found, npm_package, npm_exe or f"{name}.exe")
        if real:
            return real, False
    return found, _is_shim(found)


def _is_shim(path: str) -> bool:
    return os.name == "nt" and str(path).lower().endswith((".cmd", ".bat", ".ps1"))


def _npm_real_exe(shim: str, package: str, exe_name: str) -> str | None:
    """从 .cmd shim 推导 npm 全局包内的真实 exe（<npm根>/node_modules/<包>/bin/<exe>）。"""
    root = Path(shim).resolve().parent
    for base in (root, root.parent):
        pkg_dir = base / "node_modules" / package
        if not pkg_dir.is_dir():
            continue
        for candidate in (pkg_dir / "bin" / exe_name, pkg_dir / exe_name):
            if candidate.is_file():
                return str(candidate)
    return None
