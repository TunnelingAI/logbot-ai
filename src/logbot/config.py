"""配置加载：config.yaml + 同目录 .env（${VAR} 环境变量插值）。

凭据一律不写进 yaml，通过 ${VAR} 引用 .env；未定义的变量插值为空字符串，
由 doctor / 启动校验报告缺失项。
"""

from __future__ import annotations

import os
import re
from pathlib import Path
from typing import Any

import yaml
from dotenv import load_dotenv

from logbot.errors import ConfigError
from logbot.models import (
    DEFAULT_LOG_BACKUP_COUNT,
    DEFAULT_LOG_MAX_BYTES,
    PLANNED_LOGSOURCE_TYPES,
    SUPPORTED_BACKENDS,
    SUPPORTED_LOGSOURCE_TYPES,
    SUPPORTED_STORE_TYPES,
    BackendConfig,
    ChannelsConfig,
    Config,
    ContextConfig,
    DingTalkConfig,
    FeishuConfig,
    LogConfig,
    LoggingConfig,
    LogSourceConfig,
    SecurityConfig,
    SessionConfig,
    SkillsConfig,
    WeComConfig,
)

_ENV_PATTERN = re.compile(r"\$\{([A-Za-z_][A-Za-z0-9_]*)\}")


def _interpolate(value: Any) -> Any:
    """递归替换 ${VAR}；未定义的环境变量替换为空字符串。"""
    if isinstance(value, str):
        return _ENV_PATTERN.sub(lambda m: os.environ.get(m.group(1), ""), value)
    if isinstance(value, dict):
        return {k: _interpolate(v) for k, v in value.items()}
    if isinstance(value, list):
        return [_interpolate(v) for v in value]
    return value


def load_config(path: str | Path = "config.yaml") -> Config:
    """读取并解析配置文件；文件缺失或取值非法时抛 ConfigError。"""
    path = Path(path)
    if not path.is_file():
        raise ConfigError(f"配置文件不存在: {path}")
    # 同目录 .env 提供凭据；不覆盖已存在的环境变量
    load_dotenv(path.parent / ".env", override=False)
    try:
        raw = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    except yaml.YAMLError as e:
        raise ConfigError(f"配置文件 YAML 解析失败: {e}") from e
    if not isinstance(raw, dict):
        raise ConfigError("配置文件顶层必须是映射（key: value）")
    return build_config(_interpolate(raw), source=path)


def build_config(raw: dict, source: Path | None = None) -> Config:
    """把（已插值的）原始字典解析为强类型配置，校验必填项与取值。"""
    return Config(
        backend=_parse_backend(raw.get("backend") or {}),
        context=_parse_context(raw.get("context") or {}),
        channels=_parse_channels(raw.get("channels") or {}),
        security=_parse_security(raw.get("security") or {}),
        skills=_parse_skills(raw.get("skills") or {}),
        session=_parse_session(raw.get("session") or {}),
        log=_parse_log(raw.get("log") or {}),
        logging=_parse_logging(raw.get("logging")),
        logsources=_parse_logsources(raw.get("logsource")),
        path=source,
    )


def _section(data: dict, key: str) -> dict:
    value = data.get(key)
    if value is None:
        return {}
    if not isinstance(value, dict):
        raise ConfigError(f"{key} 必须是映射（key: value）")
    return value


def _str_map(value: Any, key: str) -> tuple[tuple[str, str], ...]:
    """字符串映射 → 有序键值对元组（保持可哈希）；值已由 _interpolate 展开 ${VAR}。"""
    if value is None:
        return ()
    if not isinstance(value, dict):
        raise ConfigError(f"{key} 必须是映射（key: value）")
    return tuple((str(k).strip(), str(v)) for k, v in value.items() if str(k).strip())


def _int_field(data: dict, key: str, default: int, prefix: str) -> int:
    """正整数字段；缺省取 default，非法或非正数一律 ConfigError。"""
    try:
        value = int(data.get(key, default))
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{prefix}.{key} 必须是整数: {e}") from e
    if value <= 0:
        raise ConfigError(f"{prefix}.{key} 必须大于 0")
    return value


def _str_list(value: Any, key: str) -> tuple[str, ...]:
    """字符串列表；兼容逗号分隔字符串写法。"""
    if value is None or value == "":
        return ()
    if isinstance(value, str):
        return tuple(v.strip() for v in value.split(",") if v.strip())
    if isinstance(value, list):
        return tuple(str(v).strip() for v in value if str(v).strip())
    raise ConfigError(f"{key} 必须是字符串列表")


def _parse_backend(data: dict) -> BackendConfig:
    btype = str(data.get("type", "opencode")).strip()
    if btype not in SUPPORTED_BACKENDS:
        raise ConfigError(f"不支持的 backend.type: {btype}（可选: {'/'.join(SUPPORTED_BACKENDS)}）")
    command = data.get("command") or ()
    if isinstance(command, str):
        raise ConfigError("backend.command 必须是字符串列表（argv 模板）")
    command = tuple(str(c) for c in command)
    if btype == "custom" and not command:
        raise ConfigError("backend.type=custom 必须配置 backend.command 命令模板")
    try:
        timeout = int(data.get("timeout", 600))
        attach_port = int(data.get("attach_port", 0))
    except (TypeError, ValueError) as e:
        raise ConfigError(f"backend.timeout / attach_port 必须是整数: {e}") from e
    if timeout <= 0:
        raise ConfigError("backend.timeout 必须大于 0")
    return BackendConfig(
        type=btype,
        model=str(data.get("model", "") or ""),
        command=command,
        executable=str(data.get("executable", "") or ""),
        timeout=timeout,
        attach_port=attach_port,
    )


def _parse_context(data: dict) -> ContextConfig:
    project_dir = str(data.get("project_dir", "") or "").strip()
    if not project_dir:
        raise ConfigError("context.project_dir 未配置：模型需要一个项目目录来工作")
    return ContextConfig(project_dir=Path(project_dir).expanduser())


def _parse_channels(data: dict) -> ChannelsConfig:
    dingtalk = _section(data, "dingtalk")
    feishu = _section(data, "feishu")
    wecom = _section(data, "wecom")
    try:
        agent_id = int(wecom.get("agent_id", 0) or 0)
    except (TypeError, ValueError) as e:
        raise ConfigError(f"channels.wecom.agent_id 必须是整数: {e}") from e
    return ChannelsConfig(
        dingtalk=DingTalkConfig(
            enabled=bool(dingtalk.get("enabled", False)),
            client_id=str(dingtalk.get("client_id", "") or ""),
            client_secret=str(dingtalk.get("client_secret", "") or ""),
        ),
        feishu=FeishuConfig(
            enabled=bool(feishu.get("enabled", False)),
            app_id=str(feishu.get("app_id", "") or ""),
            app_secret=str(feishu.get("app_secret", "") or ""),
            allow_chats=_str_list(feishu.get("allow_chats"), "channels.feishu.allow_chats"),
            allow_users=_str_list(feishu.get("allow_users"), "channels.feishu.allow_users"),
        ),
        wecom=WeComConfig(
            enabled=bool(wecom.get("enabled", False)),
            corp_id=str(wecom.get("corp_id", "") or ""),
            secret=str(wecom.get("secret", "") or ""),
            token=str(wecom.get("token", "") or ""),
            agent_id=agent_id,
            aes_key=str(wecom.get("aes_key", "") or ""),
            listen=str(wecom.get("listen", "127.0.0.1:8080") or "127.0.0.1:8080"),
            callback_path=str(wecom.get("callback_path", "/wecom/callback") or ""),
            allow_chats=_str_list(wecom.get("allow_chats"), "channels.wecom.allow_chats"),
            allow_users=_str_list(wecom.get("allow_users"), "channels.wecom.allow_users"),
        ),
    )


def _parse_security(data: dict) -> SecurityConfig:
    return SecurityConfig(
        allow_conversations=_str_list(
            data.get("allow_conversations"), "security.allow_conversations"
        ),
        allow_senders=_str_list(data.get("allow_senders"), "security.allow_senders"),
        deny_edit=bool(data.get("deny_edit", True)),
    )


def _parse_skills(data: dict) -> SkillsConfig:
    dir_path = str(data.get("dir", "") or "").strip() or ".opencode/skills"
    return SkillsConfig(enabled=bool(data.get("enabled", True)), dir=dir_path)


def _parse_session(data: dict) -> SessionConfig:
    db = str(data.get("db", "") or "").strip() or "sqlite:///logbot.db"
    return SessionConfig(db=db)


def _parse_log(data: dict) -> LogConfig:
    level = str(data.get("level", "INFO") or "INFO").strip().upper()
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise ConfigError(f"log.level 取值非法: {level}（可选 DEBUG/INFO/WARNING/ERROR）")
    return LogConfig(level=level, file=str(data.get("file", "") or ""))


def _parse_logging(data: dict | None) -> LoggingConfig:
    """logging 段（可选）：整段未配置 = 不启用文件日志（保持 stdout 现状）。

    段存在时各项取默认值：file=logs/logbot.log（显式置空串可只用控制台）、
    level=INFO、max_bytes=10MB、backup_count=5。
    """
    if data is None:
        return LoggingConfig()
    level = str(data.get("level", "INFO") or "INFO").strip().upper()
    if level not in ("DEBUG", "INFO", "WARNING", "ERROR"):
        raise ConfigError(f"logging.level 取值非法: {level}（可选 DEBUG/INFO/WARNING/ERROR）")
    try:
        max_bytes = int(data.get("max_bytes", DEFAULT_LOG_MAX_BYTES))
        backup_count = int(data.get("backup_count", DEFAULT_LOG_BACKUP_COUNT))
    except (TypeError, ValueError) as e:
        raise ConfigError(f"logging.max_bytes / backup_count 必须是整数: {e}") from e
    if max_bytes <= 0:
        raise ConfigError("logging.max_bytes 必须大于 0")
    if backup_count < 0:
        raise ConfigError("logging.backup_count 不能为负数")
    return LoggingConfig(
        enabled=True,
        file=str(data.get("file", "logs/logbot.log") or "").strip(),
        level=level,
        max_bytes=max_bytes,
        backup_count=backup_count,
    )


def _parse_logsources(value: Any) -> tuple[LogSourceConfig, ...]:
    """logsource 列表；逐项校验类型与必填字段。"""
    if value is None:
        return ()
    if not isinstance(value, list):
        raise ConfigError("logsource 必须是列表（每项一个日志源）")
    return tuple(_parse_logsource(item, i) for i, item in enumerate(value))


def _parse_logsource(data: dict, index: int) -> LogSourceConfig:
    prefix = f"logsource[{index}]"
    stype = str(data.get("type", "") or "").strip()
    if not stype:
        raise ConfigError(f"{prefix}.type 未配置（可选: {'/'.join(SUPPORTED_LOGSOURCE_TYPES)}）")
    if stype not in SUPPORTED_LOGSOURCE_TYPES:
        planned = "（规划中，后续版本提供）" if stype in PLANNED_LOGSOURCE_TYPES else ""
        raise ConfigError(
            f"不支持的 {prefix}.type: {stype}{planned}"
            f"（当前可选: {'/'.join(SUPPORTED_LOGSOURCE_TYPES)}）"
        )
    try:
        port = int(data.get("port", 22))
        timeout = int(data.get("timeout", 30))
    except (TypeError, ValueError) as e:
        raise ConfigError(f"{prefix}.port / timeout 必须是整数: {e}") from e
    if not 0 < port <= 65535:
        raise ConfigError(f"{prefix}.port 取值非法: {port}（应为 1-65535）")
    if timeout <= 0:
        raise ConfigError(f"{prefix}.timeout 必须大于 0")
    fetch_mode = str(data.get("fetch_mode", "sync") or "sync").strip().lower()
    if fetch_mode not in ("sync", "async"):
        raise ConfigError(f"{prefix}.fetch_mode 取值非法: {fetch_mode}（可选 sync/async）")
    cfg = LogSourceConfig(
        name=str(data.get("name", "") or "").strip() or stype,
        type=stype,
        path=str(data.get("path", "") or "").strip(),
        path_template=str(data.get("path_template", "") or "").strip(),
        pattern=str(data.get("pattern", "") or "").strip(),
        encoding=str(data.get("encoding", "") or "").strip() or "utf-8",
        host=str(data.get("host", "") or "").strip(),
        port=port,
        username=str(data.get("username", "") or "").strip(),
        password=str(data.get("password", "") or ""),
        key_file=str(data.get("key_file", "") or "").strip(),
        remote_dir=str(data.get("remote_dir", "") or "").strip(),
        timeout=timeout,
        fetch_mode=fetch_mode,
        url_template=str(data.get("url_template", "") or "").strip(),
        method=str(data.get("method", "GET") or "GET").strip().upper(),
        headers=_str_map(data.get("headers"), f"{prefix}.headers"),
        response_format=str(data.get("response_format", "text") or "text").strip().lower(),
        store=str(data.get("store", "oss") or "oss").strip().lower(),
        bucket=str(data.get("bucket", "") or "").strip(),
        endpoint=str(data.get("endpoint", "") or "").strip(),
        access_key_id=str(data.get("access_key_id", "") or ""),
        access_key_secret=str(data.get("access_key_secret", "") or ""),
        trigger_url=str(data.get("trigger_url", "") or "").strip(),
        trigger_method=str(data.get("trigger_method", "POST") or "POST").strip().upper(),
        wait_timeout=_int_field(data, "wait_timeout", 60, prefix),
        poll_interval=_int_field(data, "poll_interval", 3, prefix),
    )
    if stype == "local_dir" and not cfg.path and not cfg.path_template:
        raise ConfigError(f"{prefix}（local_dir）必须配置 path 或 path_template")
    if stype == "ssh_dir":
        if not cfg.host or not cfg.username:
            raise ConfigError(f"{prefix}（ssh_dir）必须配置 host 与 username")
        if not cfg.remote_dir and not cfg.path_template:
            raise ConfigError(f"{prefix}（ssh_dir）必须配置 remote_dir 或 path_template")
    if stype == "http":
        if not cfg.url_template:
            raise ConfigError(f"{prefix}（http）必须配置 url_template")
        if cfg.method not in ("GET", "POST"):
            raise ConfigError(f"{prefix}.method 取值非法: {cfg.method}（可选 GET/POST）")
        if cfg.response_format not in ("text", "json"):
            raise ConfigError(
                f"{prefix}.response_format 取值非法: {cfg.response_format}（可选 text/json）"
            )
    if stype == "oss_object":
        if cfg.store not in SUPPORTED_STORE_TYPES:
            raise ConfigError(
                f"{prefix}.store 取值非法: {cfg.store}"
                f"（可选 {'/'.join(SUPPORTED_STORE_TYPES)}）"
            )
        if cfg.store == "local" and not cfg.path:
            raise ConfigError(f"{prefix}（oss_object/local）必须配置 path 作为存储根目录")
        if cfg.store == "oss":
            missing = [
                label
                for label, value in (
                    ("bucket", cfg.bucket),
                    ("endpoint", cfg.endpoint),
                    ("access_key_id", cfg.access_key_id),
                    ("access_key_secret", cfg.access_key_secret),
                )
                if not value
            ]
            if missing:
                raise ConfigError(f"{prefix}（oss_object/oss）缺少必填配置: {', '.join(missing)}")
        if cfg.trigger_method not in ("GET", "POST"):
            raise ConfigError(
                f"{prefix}.trigger_method 取值非法: {cfg.trigger_method}（可选 GET/POST）"
            )
    if fetch_mode == "async" and stype != "oss_object":
        raise ConfigError(f"{prefix}.fetch_mode=async 目前仅支持 oss_object 类型")
    return cfg
