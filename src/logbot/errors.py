"""logbot 自定义异常。"""


class ConfigError(ValueError):
    """配置文件缺失、格式错误或取值非法时抛出。"""
