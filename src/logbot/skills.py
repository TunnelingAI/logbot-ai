"""取证手册（skills）加载：扫描 `.opencode/skills/*/SKILL.md` 并渲染为注入段。

职责边界：本模块只做「发现 + 解析 + 渲染注入段」，不负责拉日志；
「脚本拉证据、模型只归因、无证据不下结论」的行为约束经
render_skills_context 进入 agent 上下文（注入点见 agent/base.py）。
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

import yaml

from logbot.errors import SkillError

logger = logging.getLogger(__name__)

SKILL_FILE = "SKILL.md"

# 注入段头部：对所有手册生效的总约束（证据来源、归因边界、结论纪律）
_CONTEXT_HEADER = (
    "【取证手册（系统注入）】回答前先遵守以下约束，优先级高于你的默认习惯：\n"
    "- 所有证据必须来自日志源拉取结果（脚本/工具执行产出），"
    "引用时注明来源文件与行号；\n"
    "- 你只做归因分析：不臆测、不编造任何日志内容；\n"
    "- 无证据不下结论：拿不到证据时明确回复取证失败及原因。"
)


@dataclass(frozen=True)
class Skill:
    """一篇取证手册：frontmatter 元数据 + 正文指令。"""

    name: str
    description: str
    body: str  # 手册正文（去掉 frontmatter 后的指令内容）
    source_path: Path  # 手册文件路径（供上层日志/报错定位）


def load_skills(dir_path: Path | str) -> tuple[Skill, ...]:
    """扫描目录下各子目录的 SKILL.md 并解析。

    目录不存在或不是目录时返回空元组（skills 为可选配置，由上层记录即可）；
    单个手册解析失败（frontmatter 缺失/字段缺失/正文为空）抛 SkillError，
    报错信息指明文件与原因。
    """
    root = Path(dir_path)
    if not root.is_dir():
        logger.info("skills 目录不存在，跳过手册加载: %s", root)
        return ()
    skills = []
    for entry in sorted(root.iterdir()):
        path = entry / SKILL_FILE
        if entry.is_dir() and path.is_file():
            skills.append(_parse_skill(path))
    return tuple(skills)


def render_skills_context(skills: tuple[Skill, ...]) -> str:
    """把手册渲染为注入 prompt 的上下文段；无手册返回空串（行为与基线一致）。"""
    if not skills:
        return ""
    sections = "\n\n".join(
        f"## 手册：{skill.name}\n{skill.description}\n\n{skill.body}" for skill in skills
    )
    return f"{_CONTEXT_HEADER}\n\n{sections}"


def _parse_skill(path: Path) -> Skill:
    """解析单个 SKILL.md：`---` 围栏 frontmatter（name/description 必填）+ 正文。"""
    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError) as e:
        raise SkillError(f"{path}: 手册文件读取失败: {e}") from e
    front, body = _split_frontmatter(text, path)
    name = str(front.get("name", "") or "").strip()
    description = str(front.get("description", "") or "").strip()
    body = body.strip()
    if not name:
        raise SkillError(f"{path}: frontmatter 缺少必填字段 name")
    if not description:
        raise SkillError(f"{path}: frontmatter 缺少必填字段 description")
    if not body:
        raise SkillError(f"{path}: 手册正文为空（frontmatter 之后应有指令内容）")
    return Skill(name=name, description=description, body=body, source_path=path)


def _split_frontmatter(text: str, path: Path) -> tuple[dict, str]:
    """按 `---` 围栏切出 frontmatter（YAML 映射）与正文，返回 (front, body)。"""
    lines = text.splitlines()
    if not lines or lines[0].strip() != "---":
        raise SkillError(f"{path}: 缺少 frontmatter（首行必须是 '---' 围栏）")
    for i in range(1, len(lines)):
        if lines[i].strip() != "---":
            continue
        try:
            front = yaml.safe_load("\n".join(lines[1:i])) or {}
        except yaml.YAMLError as e:
            raise SkillError(f"{path}: frontmatter YAML 解析失败: {e}") from e
        if not isinstance(front, dict):
            raise SkillError(f"{path}: frontmatter 必须是映射（key: value）")
        return front, "\n".join(lines[i + 1 :])
    raise SkillError(f"{path}: frontmatter 未闭合（缺少结尾 '---' 围栏）")
