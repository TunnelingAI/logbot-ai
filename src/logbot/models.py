"""配置数据模型：轻量 dataclass，只承载解析后的配置，不含 IO 逻辑。"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

# 支持的 agent 后端类型（custom = 命令模板接入任意无头 CLI）
SUPPORTED_BACKENDS = ("opencode", "claude", "codex", "gemini", "custom")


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
class SessionConfig:
    db: str = "sqlite:///logbot.db"  # 会话库：按 渠道+群ID 隔离多会话


@dataclass(frozen=True)
class LogConfig:
    level: str = "INFO"
    file: str = ""  # 落盘路径（5MB 轮转 ×3），留空则仅输出控制台


@dataclass(frozen=True)
class Config:
    backend: BackendConfig = field(default_factory=BackendConfig)
    context: ContextConfig = field(default_factory=ContextConfig)
    channels: ChannelsConfig = field(default_factory=ChannelsConfig)
    security: SecurityConfig = field(default_factory=SecurityConfig)
    session: SessionConfig = field(default_factory=SessionConfig)
    log: LogConfig = field(default_factory=LogConfig)
    logsources: tuple[dict, ...] = ()  # 日志源原始配置（拉取能力后续版本提供）
    path: Path | None = None  # 配置文件来源路径（doctor 提示用）
