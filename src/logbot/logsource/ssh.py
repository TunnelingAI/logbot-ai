"""SSH 远端日志源：在远程主机执行 grep 拉取匹配行（命令执行器可注入）。

不引入新依赖：默认用 subprocess 调系统 ssh 命令行（密钥认证、非交互）；
测试注入 fake runner 即可覆盖解析与容错逻辑，不做真实 SSH 连接。
paramiko 等 SDK（含密码认证）留给后续按需引入，password 字段先预留。
"""

from __future__ import annotations

import posixpath
import shlex
import subprocess
from collections.abc import Callable
from datetime import datetime

from logbot.logsource.base import (
    FetchResult,
    LogLine,
    LogSource,
    filter_by_window,
    parse_line_timestamp,
    render_path_template,
)
from logbot.models import LogSourceConfig

# 命令执行器契约：argv + 超时秒 → CompletedProcess（stdout/stderr 已解码文本）
Runner = Callable[[list[str], int], subprocess.CompletedProcess]


def _subprocess_runner(cmd: list[str], timeout: int) -> subprocess.CompletedProcess:
    """默认执行器：subprocess 直调 ssh 命令行，捕获 stdout/stderr 文本。"""
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        timeout=timeout,
    )


class SshDirLogSource(LogSource):
    """SSH 远端目录适配器（type=ssh_dir）。

    远端执行 grep -n -F 按标识检索（文件名通配交给远端 shell 展开）；
    grep 不解析时间，时间窗在本地过滤。命令行方式依赖密钥认证
    （BatchMode=yes 非交互，不弹密码/host key 提问）。
    """

    source_type = "ssh_dir"

    def __init__(self, cfg: LogSourceConfig, runner: Runner | None = None):
        super().__init__(cfg)
        self._runner = runner or _subprocess_runner

    def build_argv(self, identifier: str) -> list[str]:
        """构造 ssh 命令行 argv；远端 grep 命令作为单个元素交给远端 shell。"""
        cfg = self.cfg
        argv = ["ssh", "-p", str(cfg.port)]
        if cfg.key_file:
            argv += ["-i", cfg.key_file]
        argv += ["-o", "BatchMode=yes", "-o", "StrictHostKeyChecking=accept-new"]
        argv += [f"{cfg.username}@{cfg.host}", "--", self._remote_grep(identifier)]
        return argv

    def fetch(
        self,
        identifier: str,
        start: datetime | None = None,
        end: datetime | None = None,
    ) -> FetchResult:
        if not identifier:
            return FetchResult(self.name, identifier, ok=False, reason="检索标识为空，无法拉取")
        if self.cfg.path_template:
            _, leftover = render_path_template(self.cfg.path_template, identifier)
            if leftover:
                names = ", ".join(f"{{{name}}}" for name in leftover)
                return FetchResult(
                    self.name,
                    identifier,
                    ok=False,
                    reason=f"path_template 含未支持的占位符: {names}（当前仅支持 {{identifier}}）",
                )
        try:
            proc = self._runner(self.build_argv(identifier), self.cfg.timeout)
        except subprocess.TimeoutExpired:
            return FetchResult(
                self.name,
                identifier,
                ok=False,
                reason=f"SSH 命令超时（超过 {self.cfg.timeout} 秒）",
            )
        except OSError as e:
            return FetchResult(self.name, identifier, ok=False, reason=f"SSH 命令执行失败: {e}")

        # grep 退出码约定：0=有匹配，1=无匹配，≥2=出错
        rc = proc.returncode
        if rc not in (0, 1):
            stderr = (proc.stderr or "").strip()
            detail = stderr.splitlines()[-1] if stderr else "无 stderr 输出"
            return FetchResult(
                self.name,
                identifier,
                ok=False,
                reason=f"远端检索失败（exit={rc}）: {detail}",
            )

        matches = []
        for raw in (proc.stdout or "").splitlines():
            line = self._parse_grep_line(raw)
            if line is not None:
                matches.append(line)
        kept, skipped_no_ts = filter_by_window(matches, start, end)
        reason = ""
        if not kept:
            if not matches:
                reason = f"远端未发现含 '{identifier}' 的行"
            elif skipped_no_ts == len(matches):
                reason = (
                    f"远端命中 {len(matches)} 行，但行首均无时间戳，无法纳入时间窗过滤"
                )
            else:
                reason = (
                    f"时间窗过滤后无剩余行（远端命中 {len(matches)} 行，"
                    f"无时间戳跳过 {skipped_no_ts} 行，其余超出窗口）"
                )
        return FetchResult(
            source=self.name,
            identifier=identifier,
            ok=True,
            lines=tuple(kept),
            scanned_files=len({line.file_path for line in matches}),
            reason=reason,
        )

    def _remote_grep(self, identifier: str) -> str:
        """远端 grep 命令：标识经 shlex.quote 转义，目标通配保持裸露由远端 shell 展开。"""
        return f"grep -n -F -e {shlex.quote(identifier)} {self._remote_target(identifier)}"

    def _remote_target(self, identifier: str) -> str:
        """远端检索目标：remote_dir + pattern 通配，或 path_template 渲染结果。"""
        if self.cfg.path_template:
            rendered, _ = render_path_template(self.cfg.path_template, identifier)
            return rendered
        return posixpath.join(self.cfg.remote_dir, self.cfg.pattern or "*")

    def _parse_grep_line(self, raw: str) -> LogLine | None:
        """解析 grep -n 输出行 `path:line_no:content`；格式不符返回 None。"""
        file_path, sep1, rest = raw.partition(":")
        if not sep1:
            return None
        line_no_text, sep2, content = rest.partition(":")
        if not sep2 or not line_no_text.isdigit():
            return None
        ts = parse_line_timestamp(content)
        return LogLine(
            source=self.name,
            file_path=file_path,
            line_no=int(line_no_text),
            timestamp=ts.text if ts else "",
            content=content,
        )
