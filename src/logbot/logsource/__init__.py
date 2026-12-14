"""日志源工厂：按 logsource.type 分发到具体适配器。

已支持：local_dir（本地目录递归扫描）/ ssh_dir（远端 grep 拉取）/
http（HTTP 接口拉取）/ oss_object（对象存储，含设备日志异步回传模式）。
新增日志源只需实现 LogSource 并在 _LOGSOURCES 注册一行。
"""

from __future__ import annotations

from logbot.errors import ConfigError
from logbot.logsource.base import FetchResult, LogLine, LogSource
from logbot.logsource.http import HttpLogSource
from logbot.logsource.local_dir import LocalDirLogSource
from logbot.logsource.oss import OssObjectLogSource
from logbot.logsource.ssh import SshDirLogSource
from logbot.models import PLANNED_LOGSOURCE_TYPES, SUPPORTED_LOGSOURCE_TYPES, LogSourceConfig

_LOGSOURCES = {
    "local_dir": LocalDirLogSource,
    "ssh_dir": SshDirLogSource,
    "http": HttpLogSource,
    "oss_object": OssObjectLogSource,
}

__all__ = [
    "FetchResult",
    "HttpLogSource",
    "LocalDirLogSource",
    "LogLine",
    "LogSource",
    "LogSourceConfig",
    "OssObjectLogSource",
    "SUPPORTED_LOGSOURCE_TYPES",
    "SshDirLogSource",
    "create_logsource",
]


def create_logsource(cfg: LogSourceConfig, **kwargs) -> LogSource:
    """按配置实例化日志源适配器；type 非法时抛 ConfigError。

    kwargs 透传给适配器构造函数（如 ssh 的 runner 注入）。
    """
    cls = _LOGSOURCES.get(cfg.type)
    if cls is None:
        planned = "（规划中，后续版本提供）" if cfg.type in PLANNED_LOGSOURCE_TYPES else ""
        raise ConfigError(
            f"不支持的 logsource.type: {cfg.type}{planned}"
            f"（当前可选: {'/'.join(SUPPORTED_LOGSOURCE_TYPES)}）"
        )
    return cls(cfg, **kwargs)
