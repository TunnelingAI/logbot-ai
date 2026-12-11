"""logbot 自定义异常。"""


class ConfigError(ValueError):
    """配置文件缺失、格式错误或取值非法时抛出。"""


class SkillError(ValueError):
    """取证手册（SKILL.md）缺失 frontmatter、字段缺失或解析失败时抛出。"""
