"""取证手册测试：发现/解析/frontmatter 校验、config 接线、prompt 注入（不调外部 CLI）。"""

import asyncio
from pathlib import Path

import pytest

from logbot.agent import create_agent
from logbot.agent.base import AgentBackend, AgentResult
from logbot.config import load_config
from logbot.conversation import ConversationRunner
from logbot.errors import SkillError
from logbot.models import BackendConfig
from logbot.session import SessionStore
from logbot.skills import Skill, load_skills, render_skills_context


def _write_skill(root: Path, name: str, frontmatter: str, body: str = "正文指令") -> Path:
    """在 root/<name>/SKILL.md 写一篇手册，返回 SKILL.md 路径。"""
    skill_dir = root / name
    skill_dir.mkdir(parents=True)
    path = skill_dir / "SKILL.md"
    path.write_text(f"---\n{frontmatter}---\n\n{body}\n", encoding="utf-8")
    return path


def _valid_skill(root: Path, name: str = "log-forensics") -> Path:
    return _write_skill(root, name, f"name: {name}\ndescription: 日志取证流程\n")


# ---------- 手册发现与解析 ----------


def test_load_valid_skill(tmp_path):
    """合法手册：frontmatter 解析为元数据，正文为指令，source_path 指向文件。"""
    path = _valid_skill(tmp_path / "skills")
    skills = load_skills(tmp_path / "skills")
    assert len(skills) == 1
    skill = skills[0]
    assert skill.name == "log-forensics"
    assert skill.description == "日志取证流程"
    assert skill.body == "正文指令"
    assert skill.source_path == path


def test_load_sorted_and_skips_non_skill_dirs(tmp_path):
    """按子目录名排序输出；无 SKILL.md 的子目录与散落文件被忽略。"""
    root = tmp_path / "skills"
    _valid_skill(root, "b-second")
    _valid_skill(root, "a-first")
    (root / "c-empty").mkdir()  # 子目录但没有 SKILL.md
    (root / "SKILL.md").write_text("---\nname: stray\n---\n", encoding="utf-8")  # 不在子目录内
    skills = load_skills(root)
    assert [s.name for s in skills] == ["a-first", "b-second"]
    assert all(s.source_path.parent.name in ("a-first", "b-second") for s in skills)


def test_missing_dir_returns_empty(tmp_path):
    """目录不存在/不是目录 → 空元组（可选配置，由上层记录，不抛异常）。"""
    assert load_skills(tmp_path / "nope") == ()
    assert load_skills(tmp_path / "plain.txt") == ()


@pytest.mark.parametrize("field", ["name", "description"])
def test_frontmatter_missing_required_field(tmp_path, field):
    """name/description 缺失或为空 → SkillError 并指明字段。"""
    lines = []
    if field != "name":
        lines.append("name: log-forensics")
    if field != "description":
        lines.append("description: 日志取证流程")
    _write_skill(tmp_path / "skills", "x", "\n".join(lines) + "\n")
    with pytest.raises(SkillError, match=field):
        load_skills(tmp_path / "skills")


@pytest.mark.parametrize(
    ("text", "keyword"),
    [
        ("name: x\ndescription: y\n", "frontmatter"),  # 无围栏
        ("---\nname: x\ndescription: y\n", "未闭合"),  # 只有开头围栏
    ],
)
def test_frontmatter_fence_errors(tmp_path, text, keyword):
    path = _write_skill(tmp_path / "skills", "x", "")
    path.write_text(text, encoding="utf-8")
    with pytest.raises(SkillError, match=keyword):
        load_skills(tmp_path / "skills")


def test_frontmatter_invalid_yaml_raises(tmp_path):
    _write_skill(tmp_path / "skills", "x", "name: [unclosed\n")
    with pytest.raises(SkillError, match="YAML 解析失败"):
        load_skills(tmp_path / "skills")


def test_empty_body_raises(tmp_path):
    _write_skill(tmp_path / "skills", "x", "name: x\ndescription: y\n", body="   \n")
    with pytest.raises(SkillError, match="正文为空"):
        load_skills(tmp_path / "skills")


# ---------- 渲染注入段 ----------


def test_render_includes_manual_and_constraint():
    """注入段含手册名/描述/正文与总约束（无证据不下结论）。"""
    skill = Skill(
        name="log-forensics",
        description="日志取证流程",
        body="第一步：确认线索要素",
        source_path=Path("SKILL.md"),
    )
    ctx = render_skills_context((skill,))
    assert "## 手册：log-forensics" in ctx
    assert "日志取证流程" in ctx
    assert "第一步：确认线索要素" in ctx
    assert "无证据不下结论" in ctx


def test_render_empty_returns_empty():
    assert render_skills_context(()) == ""


# ---------- config 接线 ----------


def _write_config(tmp_path, body: str):
    path = tmp_path / "config.yaml"
    path.write_text(body, encoding="utf-8")
    return path


def test_config_skills_defaults(tmp_path):
    """无 skills 段 → 默认启用、目录 .opencode/skills（向后兼容基线行为）。"""
    cfg = load_config(_write_config(tmp_path, f"context:\n  project_dir: {tmp_path.as_posix()}\n"))
    assert cfg.skills.enabled is True
    assert cfg.skills.dir == ".opencode/skills"


def test_config_skills_enabled_disabled(tmp_path):
    cfg = load_config(
        _write_config(
            tmp_path,
            f"context:\n  project_dir: {tmp_path.as_posix()}\n"
            "skills:\n  enabled: false\n  dir: manuals/skills\n",
        )
    )
    assert cfg.skills.enabled is False
    assert cfg.skills.dir == "manuals/skills"


# ---------- agent 上下文注入 ----------


class _CaptureAgent(AgentBackend):
    """记录收到的 prompt 的假 agent，验证注入逻辑用。"""

    name = "capture"

    def __init__(self, skills_context: str = ""):
        super().__init__(Path("."), timeout=5, skills_context=skills_context)
        self.prompts: list[str] = []
        self.session_ids: list[str | None] = []

    def run(self, prompt, session_id=None):
        self.prompts.append(prompt)
        self.session_ids.append(session_id)
        return AgentResult(text="ok", session_id="sid1")


def test_agent_prompt_injection_new_session_only():
    """新会话首轮注入手册段；复用会话不重复注入；run 收到的 session_id 保持不变。"""
    agent = _CaptureAgent(skills_context="【手册】无证据不下结论")
    agent.invoke("查日志")
    agent.invoke("继续分析", session_id="sid9")
    assert agent.prompts[0] == "【手册】无证据不下结论\n\n---\n\n查日志"
    assert agent.prompts[1] == "继续分析"
    assert agent.session_ids == [None, "sid9"]


def test_agent_no_skills_prompt_unchanged():
    """无手册（skills_context 为空）→ prompt 原样透传，行为与基线一致。"""
    agent = _CaptureAgent()
    agent.invoke("原样消息")
    assert agent.prompts == ["原样消息"]


def test_conversation_injects_manual_through_runner(tmp_path):
    """ConversationRunner 走 invoke 注入：新会话首轮 prompt 含手册段。"""
    store = SessionStore(f"sqlite:///{(tmp_path / 's.db').as_posix()}")
    agent = _CaptureAgent(skills_context="手册段X")
    runner = ConversationRunner(agent, store)
    reply = asyncio.run(runner.handle("dingtalk", "c1", "查日志"))
    assert reply == "ok"
    assert agent.prompts == ["手册段X\n\n---\n\n查日志"]
    assert store.get("dingtalk", "c1") == "sid1"


def test_create_agent_wires_skills_context(tmp_path):
    """工厂把注入段挂到所有实现（含 custom）的基类属性上；缺省为空。"""
    agent = create_agent(BackendConfig(type="claude"), tmp_path, skills_context="CTX")
    assert agent.skills_context == "CTX"
    custom = create_agent(BackendConfig(type="custom", command=("x",)), tmp_path)
    assert custom.skills_context == ""
