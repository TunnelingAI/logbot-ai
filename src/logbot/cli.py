"""logbot 命令行入口：run 启动机器人，doctor 环境自检。"""

from __future__ import annotations

import argparse
import asyncio
import logging
import shutil
import sys
from logging.handlers import RotatingFileHandler
from pathlib import Path

from logbot import __version__
from logbot.agent import create_agent
from logbot.channels.dingtalk import DingTalkChannel
from logbot.channels.feishu import FeishuChannel
from logbot.channels.wecom import WecomChannel
from logbot.config import load_config
from logbot.conversation import ConversationRunner
from logbot.doctor_checks import (
    CheckResult,
    check_dingtalk_connectivity,
    check_dingtalk_credentials,
    check_feishu_connectivity,
    check_feishu_credentials,
    check_http,
    check_local_dir,
    check_oss_object,
    check_ssh_dir,
    check_wecom_connectivity,
    check_wecom_credentials,
)
from logbot.errors import ConfigError, SkillError
from logbot.logsource import create_logsource
from logbot.logsource.base import LogSource
from logbot.models import DEFAULT_LOG_BACKUP_COUNT, DEFAULT_LOG_MAX_BYTES, Config
from logbot.session import SessionStore
from logbot.skills import load_skills, render_skills_context

logger = logging.getLogger(__name__)

# 旧 log 段（向后兼容）的轮转参数：单文件 5MB、保留 3 份
_LEGACY_MAX_BYTES = 5 * 1024 * 1024
_LEGACY_BACKUP_COUNT = 3


def setup_logging(
    level: str,
    file: str = "",
    *,
    project_dir: Path | None = None,
    max_bytes: int = DEFAULT_LOG_MAX_BYTES,
    backup_count: int = DEFAULT_LOG_BACKUP_COUNT,
) -> None:
    """日志初始化：始终输出控制台；file 非空时额外落盘并按大小轮转。

    相对路径基于 project_dir 解析；文件初始化失败（目录不可写等）时
    降级为仅控制台并告警，不影响进程启动。
    """
    handlers: list[logging.Handler] = [logging.StreamHandler(sys.stdout)]
    degraded = ""
    if file:
        file_path = Path(file).expanduser()
        if not file_path.is_absolute() and project_dir is not None:
            file_path = project_dir / file_path
        try:
            file_path.parent.mkdir(parents=True, exist_ok=True)
            handlers.append(
                RotatingFileHandler(
                    file_path, maxBytes=max_bytes, backupCount=backup_count, encoding="utf-8"
                )
            )
        except OSError as e:
            # 目录不可写/磁盘满等：降级为仅控制台，服务照常启动
            degraded = f"日志文件 {file_path} 初始化失败，降级为仅控制台输出: {e}"
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)s [%(module)s] %(message)s",
        handlers=handlers,
    )
    if degraded:
        logger.warning(degraded)
    # 底层连接心跳日志降噪
    for noisy in ("websockets", "aiohttp", "dingtalk_stream"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


def setup_logging_from_config(config: Config) -> None:
    """按配置初始化日志：logging 段优先；整段未配置时回退旧 log 段（兼容原轮转参数）。"""
    if config.logging.enabled:
        setup_logging(
            config.logging.level,
            config.logging.file,
            project_dir=config.context.project_dir,
            max_bytes=config.logging.max_bytes,
            backup_count=config.logging.backup_count,
        )
    else:
        setup_logging(
            config.log.level,
            config.log.file,
            project_dir=config.context.project_dir,
            max_bytes=_LEGACY_MAX_BYTES,
            backup_count=_LEGACY_BACKUP_COUNT,
        )


def _build_logsources(config: Config) -> tuple[LogSource, ...]:
    """按配置实例化全部日志源；任一加载失败抛 ConfigError（启动即报错，不带病运行）。"""
    sources = []
    for cfg in config.logsources:
        try:
            sources.append(create_logsource(cfg))
        except ConfigError as e:
            raise ConfigError(f"日志源 [{cfg.name}]（type={cfg.type}）加载失败: {e}") from e
    return tuple(sources)


def _build_channels(config: Config, runner: ConversationRunner) -> list:
    """按启用状态实例化渠道。

    渠道启用但凭据未配置齐全时不启动（告警提示，不带病运行）。
    """
    channels = []
    if config.channels.dingtalk.enabled:
        channels.append(DingTalkChannel(config.channels.dingtalk, runner, config.security))
    feishu_cfg = config.channels.feishu
    if feishu_cfg.enabled:
        if not feishu_cfg.app_id or not feishu_cfg.app_secret:
            logger.warning(
                "渠道 feishu 已启用但 app_id/app_secret 未配置，不启动（检查 config.yaml 与 .env）"
            )
        else:
            channels.append(FeishuChannel(feishu_cfg, runner, config.security))
    wecom_cfg = config.channels.wecom
    if wecom_cfg.enabled:
        if not (
            wecom_cfg.corp_id
            and wecom_cfg.secret
            and wecom_cfg.agent_id
            and wecom_cfg.token
            and wecom_cfg.aes_key
        ):
            logger.warning(
                "渠道 wecom 已启用但 corp_id/secret/agent_id/token/aes_key 未配置齐全，"
                "不启动（检查 config.yaml 与 .env）"
            )
        else:
            channels.append(WecomChannel(wecom_cfg, runner, config.security))
    return channels


def _load_skills_context(config: Config) -> str:
    """按配置加载取证手册并渲染注入段；未启用返回空串（不扫描目录）。

    相对 dir 基于 context.project_dir 解析（手册随目标项目仓库走）；
    解析失败抛 SkillError，由调用方转成清晰的启动错误。
    """
    if not config.skills.enabled:
        return ""
    dir_path = Path(config.skills.dir).expanduser()
    if not dir_path.is_absolute():
        dir_path = config.context.project_dir / dir_path
    skills = load_skills(dir_path)
    if skills:
        logger.info("已加载取证手册 %d 篇: %s", len(skills), ", ".join(s.name for s in skills))
    else:
        logger.warning("skills 已启用但目录下无手册: %s", dir_path)
    return render_skills_context(skills)


def cmd_run(args: argparse.Namespace) -> int:
    try:
        config = load_config(args.config)
    except ConfigError as e:
        print(f"配置错误: {e}", file=sys.stderr)
        return 1

    setup_logging_from_config(config)

    try:
        skills_context = _load_skills_context(config)
    except SkillError as e:
        print(f"取证手册加载失败: {e}", file=sys.stderr)
        return 1

    try:
        agent = create_agent(
            config.backend, config.context.project_dir, skills_context=skills_context
        )
    except ConfigError as e:
        logger.error("agent 初始化失败: %s", e)
        return 1

    # 生成 agent 对应的上下文入口文件（如 CLAUDE.md/GEMINI.md → AGENTS.md 指针）
    if agent.ensure_context():
        logger.info("已生成 agent 上下文入口文件: %s", agent.context_file)

    try:
        logsources = _build_logsources(config)
    except ConfigError as e:
        logger.error("日志源加载失败: %s", e)
        return 1
    if logsources:
        names = ", ".join(s.name for s in logsources)
        logger.info("已加载日志源 %d 个: %s", len(logsources), names)

    sessions = SessionStore(config.session.db)
    runner = ConversationRunner(agent, sessions, logsources=logsources)

    channels = _build_channels(config, runner)
    if not channels:
        logger.error("未启用任何渠道（channels.*.enabled 均为 false），退出")
        return 1

    print("=" * 60)
    print("logbot-ai 已启动")
    print(f"  agent 后端:  {agent.name}")
    print(f"  项目目录:    {config.context.project_dir}")
    print(f"  会话库:      {config.session.db}")
    source_names = ", ".join(s.name for s in logsources) if logsources else "未配置（纯对话模式）"
    print(f"  日志源:      {source_names}")
    print(f"  已启渠道:    {', '.join(ch.name for ch in channels)}")
    if any(ch.name == "feishu" for ch in channels):
        print("  飞书渠道:    长连接已就绪（私聊直接触发；群聊需 @机器人）")
    if any(ch.name == "wecom" for ch in channels):
        wecom_listen = config.channels.wecom.listen
        wecom_path = config.channels.wecom.callback_path or "/wecom/callback"
        print(f"  企微渠道:    回调网关 http://{wecom_listen}{wecom_path}（需公网反向代理）")
    print("等待群 @机器人 消息...")
    print("=" * 60)

    async def _run_all() -> None:
        await asyncio.gather(*(channel.start() for channel in channels))

    try:
        asyncio.run(_run_all())
    except ConfigError as e:
        # 如飞书渠道 SDK 未安装：启动即报错，不带病运行
        logger.error("渠道启动失败: %s", e)
        return 1
    except KeyboardInterrupt:
        logger.info("收到退出信号，logbot-ai 已停止")
    return 0


def cmd_doctor(args: argparse.Namespace) -> int:
    """环境自检：配置/agent/项目上下文/会话库/渠道凭据与连通性/日志源可达性逐项检查。"""
    failed = False

    def report(name: str, passed: bool | None, detail: str = "") -> None:
        nonlocal failed
        # passed=None 表示仅提示，不影响退出码
        mark = "✔" if passed else ("!" if passed is None else "✘")
        if passed is False:
            failed = True
        print(f"{mark} {name}" + (f": {detail}" if detail else ""))

    try:
        config = load_config(args.config)
        report("配置文件", True, str(args.config))
    except ConfigError as e:
        report("配置文件", False, str(e))
        return 1

    # doctor 同样接入文件日志轮转（容器 healthcheck 走 doctor 时可留痕排查）
    setup_logging_from_config(config)

    try:
        agent = create_agent(config.backend, config.context.project_dir)
        report("backend.type", True, config.backend.type)
    except ConfigError as e:
        report("backend.type", False, str(e))
        return 1

    # agent 可执行文件（custom 检查命令模板首项）
    exe = getattr(agent, "executable", "")
    if exe:
        found = shutil.which(exe) or (exe if Path(exe).is_file() else None)
        shim_note = "（.cmd shim，经 cmd.exe 调用）" if getattr(agent, "uses_shim", False) else ""
        detail = found or f"未找到 {exe}，请安装或配置 backend.executable"
        report("agent 可执行文件", bool(found), detail + shim_note)

    # 项目目录与上下文文件
    project_dir = config.context.project_dir
    report("项目目录", project_dir.is_dir(), str(project_dir))
    if project_dir.is_dir():
        agents_md = project_dir / "AGENTS.md"
        report(
            "AGENTS.md（角色与铁律）",
            True if agents_md.is_file() else None,
            str(agents_md) if agents_md.is_file() else "缺失：agent 将缺少角色约束，建议补充",
        )
        context_file = getattr(agent, "context_file", None)
        if context_file:
            target = project_dir / context_file
            report(
                f"agent 上下文入口（{context_file}）",
                True if target.is_file() else None,
                str(target) if target.is_file() else "缺失：logbot run 首次启动时自动生成",
            )

    # 会话库可写
    try:
        SessionStore(config.session.db)
        report("会话库", True, config.session.db)
    except Exception as e:
        report("会话库", False, str(e))

    # 渠道检查：凭据齐备性 + 连通性（检查之间互不阻断，单项异常不中断整体）
    offline = getattr(args, "offline", False)
    enabled_channels: list[str] = []
    if config.channels.dingtalk.enabled:
        enabled_channels.append("dingtalk")
        try:
            cred = check_dingtalk_credentials(config.channels.dingtalk)
            report(cred.name, cred.passed, cred.detail)
            if cred.passed:
                if offline:
                    report("渠道 dingtalk 连通性", None, "已跳过（--offline），凭据未实测")
                else:
                    conn = check_dingtalk_connectivity(
                        config.channels.dingtalk.client_id,
                        config.channels.dingtalk.client_secret,
                    )
                    report(conn.name, conn.passed, conn.detail)
        except Exception as e:  # 单项检查异常不中断整体
            report("渠道 dingtalk", False, f"检查异常: {e}")
    if config.channels.feishu.enabled:
        enabled_channels.append("feishu")
        try:
            cred = check_feishu_credentials(config.channels.feishu)
            report(cred.name, cred.passed, cred.detail)
            if cred.passed:
                if offline:
                    report("渠道 feishu 连通性", None, "已跳过（--offline），凭据未实测")
                else:
                    conn = check_feishu_connectivity(
                        config.channels.feishu.app_id,
                        config.channels.feishu.app_secret,
                    )
                    report(conn.name, conn.passed, conn.detail)
        except Exception as e:  # 单项检查异常不中断整体
            report("渠道 feishu", False, f"检查异常: {e}")
    if config.channels.wecom.enabled:
        enabled_channels.append("wecom")
        try:
            cred = check_wecom_credentials(config.channels.wecom)
            report(cred.name, cred.passed, cred.detail)
            if cred.passed:
                if offline:
                    report("渠道 wecom 连通性", None, "已跳过（--offline），凭据未实测")
                else:
                    conn = check_wecom_connectivity(
                        config.channels.wecom.corp_id,
                        config.channels.wecom.secret,
                    )
                    report(conn.name, conn.passed, conn.detail)
        except Exception as e:  # 单项检查异常不中断整体
            report("渠道 wecom", False, f"检查异常: {e}")
    if not enabled_channels:
        report("渠道", None, "无可用渠道启用，logbot run 将直接退出")

    # 日志源可达性（逐项互不阻断；单项异常转成失败项，不中断整体）
    if not config.logsources:
        report("日志源", None, "未配置（纯对话模式）")
    for source_cfg in config.logsources:
        try:
            if source_cfg.type == "local_dir":
                results = check_local_dir(source_cfg)
            elif source_cfg.type == "ssh_dir":
                results = check_ssh_dir(source_cfg, probe_network=not offline)
            elif source_cfg.type == "http":
                results = check_http(source_cfg)
            elif source_cfg.type == "oss_object":
                results = check_oss_object(source_cfg)
            else:
                results = [
                    CheckResult(
                        f"日志源 {source_cfg.name}（{source_cfg.type}）",
                        None,
                        "未支持的日志源类型，跳过检查",
                    )
                ]
        except Exception as e:  # 单项检查异常不中断整体
            results = [CheckResult(f"日志源 {source_cfg.name}", False, f"检查异常: {e}")]
        for item in results:
            report(item.name, item.passed, item.detail)

    # 白名单提示
    if not config.security.allow_conversations and not config.security.allow_senders:
        report("访问控制", None, "群/用户白名单为空 = 不限制，生产环境建议配置")

    print("-" * 60)
    print("自检结果: " + ("存在失败项" if failed else "全部通过"))
    return 1 if failed else 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="logbot",
        description="群机器人形态的 AI 日志取证助手（ChatOps log triage bot）",
    )
    parser.add_argument("--version", action="version", version=f"logbot {__version__}")
    sub = parser.add_subparsers(dest="command")

    run_p = sub.add_parser("run", help="启动机器人")
    run_p.add_argument("-c", "--config", default="config.yaml", help="配置文件路径")

    doctor_p = sub.add_parser("doctor", help="环境自检")
    doctor_p.add_argument("-c", "--config", default="config.yaml", help="配置文件路径")
    doctor_p.add_argument(
        "--offline",
        action="store_true",
        help="跳过网络类检查（钉钉连通性/日志源网络探测），其余检查照常",
    )

    args = parser.parse_args(argv)
    if args.command == "run":
        return cmd_run(args)
    if args.command == "doctor":
        return cmd_doctor(args)
    parser.print_help()
    return 0


if __name__ == "__main__":
    sys.exit(main())
