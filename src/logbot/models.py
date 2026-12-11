"""配置数据模型：轻量 dataclass，只承载解析后的配置，不含 IO 逻辑。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# 支持的 agent 后端类型（custom = 命令模板接入任意无头 CLI）
SUPPORTED_BACKENDS = ("opencode", "claude", "codex", "gemini", "custom")

# 支持的日志源类型（http / oss_object 规划中，后续版本提供）
SUPPORTED_LOGSOURCE_TYPES = ("local_dir", "ssh_dir")
PLANNED_LOGSOURCE_TYPES = ("http", "oss_object")

# logging 段默认轮转参数：单文件 10MB、保留 5 份
DEFAULT_LOG_MAX_BYTES = 10 * 1024 * 1024
DEFAULT_LOG_BACKUP_COUNT = 5


@dataclass(frozen=True)
class BackendConfig:
    type: str = "opencode"
    model: str = ""  # 为空表示使用 agent 自身默认模型
    command: tuple[str, ...] = ()  # 仅 custom：命令模板，支持 {project_dir}/{prompt} 占位
    executable: str = ""  # 显式指定 CLI 可执行文件路径（可选，默认从 PATH 查找）
    timeout: int = 600  # 单次调用超时（秒）
    attach_port: int = 0  # 仅 opencode：attach 到已运行的 opencode serve 端口（0=不启用）


@dataclass(frozen=True)
class ContextConfig:
    project_dir: Path = Path(".")


@dataclass(frozen=True)
class DingTalkConfig:
    enabled: bool = False
    client_id: str = ""
    client_secret: str = ""


@dataclass(frozen=True)
class FeishuConfig:
    enabled: bool = False
    app_id: str = ""
    app_secret: str = ""


@dataclass(frozen=True)
class WeComConfig:
    enabled: bool = False
    corp_id: str = ""
    secret: str = ""
    token: str = ""
    aes_key: str = ""
    listen: str = "127.0.0.1:8080"  # 回调网关监听地址（需公网反代）


@dataclass(frozen=True)
class ChannelsConfig:
    dingtalk: DingTalkConfig = field(default_factory=DingTalkConfig)
    feishu: FeishuConfig = field(default_factory=FeishuConfig)
    wecom: WeComConfig = field(default_factory=WeComConfig)


@dataclass(frozen=True)
class SecurityConfig:
    allow_conversations: tuple[str, ...] = ()  # 空元组 = 不限制
    allow_senders: tuple[str, ...] = ()
    deny_edit: bool = True  # LLM 禁止修改文件（取证场景保持 true）


@dataclass(frozen=True)
class SkillsConfig:
    """取证手册段：加载 <dir>/*/SKILL.md 注入 agent 上下文（可选，缺省即启用）。"""

    enabled: bool = True
    dir: str = ".opencode/skills"  # 相对路径基于 context.project_dir 解析


@dataclass(frozen=True)
class SessionConfig:
    db: str = "sqlite:///logbot.db"  # 会话库：按 渠道+群ID 隔离多会话


@dataclass(frozen=True)
class LogConfig:
    level: str = "INFO"
    file: str = ""  # 落盘路径（5MB 轮转 ×3），留空则仅输出控制台


@dataclass(frozen=True)
class LoggingConfig:
    """文件日志段（logging，可选）：整段未配置时不启用文件日志，保持 stdout 现状。

    file 相对路径基于 context.project_dir 解析；启用后 file/level/max_bytes/
    backup_count 缺省即取下方默认值。
    """

    enabled: bool = False  # 仅当 yaml 出现 logging 段时置 True
    file: str = "logs/logbot.log"
    level: str = "INFO"
    max_bytes: int = DEFAULT_LOG_MAX_BYTES
    backup_count: int = DEFAULT_LOG_BACKUP_COUNT


@dataclass(frozen=True)
class LogSourceConfig:
    """单个日志源配置（logsource 列表项）；凭据经 ${VAR} 从 .env 注入。"""

    name: str = ""  # 来源名（证据行展示）；缺省用 type
    type: str = ""  # local_dir | ssh_dir（http / oss_object 后续版本提供）
    # —— local_dir ——
    path: str = ""  # 本地日志根目录（递归扫描）
    path_template: str = ""  # 标识 → 路径模板（{identifier} 占位，可含通配符）
    pattern: str = ""  # 文件名匹配（path 模式默认 *；ssh 远端默认 *）
    encoding: str = "utf-8"  # 日志文件编码
    # —— ssh_dir ——
    host: str = ""
    port: int = 22
    username: str = ""
    password: str = ""  # 命令行 SSH 不使用，保留给后续 paramiko
    key_file: str = ""  # 私钥路径（命令行 SSH 走密钥认证）
    remote_dir: str = ""  # 远端日志目录
    timeout: int = 30  # 单次拉取超时（秒）
    fetch_mode: str = "sync"  # sync | async（async 为设备 OSS 回传预留）


@dataclass(frozen=True)
class Config:
    backend: BackendConfig = field(default_factory=BackendConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    channels: ChannelsConfig = field(default_factory=ChannelsConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    skills: SkillsConfig = field(default_factory=SkillsConfig)  # 取证手册（P2-2 起注入上下文）
    session: SessionConfig = field(default_factory=SessionConfig)
    log: LogConfig = field(default_factory=LogConfig)
    logging: LoggingConfig = field(default_factory=LoggingConfig)  # 文件日志轮转（P2-4 起可选）
    logsources: tuple[LogSourceConfig, ...] = ()  # 日志源列表（P2-1 起提供同步拉取）
    path: Path | None = None  # 配置文件来源路径（doctor 提示用）
