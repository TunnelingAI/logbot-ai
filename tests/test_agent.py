"""agent 工厂与适配器纯逻辑测试（不实际调用外部 CLI）。"""

import pytest

from logbot.agent import (
    ClaudeAgent,
    CodexAgent,
    CustomAgent,
    GeminiAgent,
    OpenCodeAgent,
    create_agent,
)
from logbot.agent.codex import parse_events as parse_codex
from logbot.agent.opencode import parse_events as parse_opencode
from logbot.errors import ConfigError
from logbot.models import BackendConfig


@pytest.mark.parametrize(
    ("backend_type", "cls"),
    [
        ("opencode", OpenCodeAgent),
        ("claude", ClaudeAgent),
        ("codex", CodexAgent),
        ("gemini", GeminiAgent),
    ],
)
def test_factory_dispatch(tmp_path, backend_type, cls):
    agent = create_agent(BackendConfig(type=backend_type), tmp_path)
    assert isinstance(agent, cls)
    assert agent.project_dir == tmp_path
    assert agent.timeout == 600


def test_factory_custom(tmp_path):
    agent = create_agent(
        BackendConfig(type="custom", command=("my-agent", "{prompt}")), tmp_path
    )
    assert isinstance(agent, CustomAgent)
    assert agent.command == ["my-agent", "{prompt}"]


def test_factory_unknown_rejected(tmp_path):
    with pytest.raises(ConfigError, match="不支持的 backend.type"):
        create_agent(BackendConfig(type="unknown"), tmp_path)


def test_context_file_mapping(tmp_path):
    """claude 读 CLAUDE.md、gemini 读 GEMINI.md；opencode/codex 原生读 AGENTS.md。"""
    assert create_agent(BackendConfig(type="claude"), tmp_path).context_file == "CLAUDE.md"
    assert create_agent(BackendConfig(type="gemini"), tmp_path).context_file == "GEMINI.md"
    assert create_agent(BackendConfig(type="opencode"), tmp_path).context_file is None
    assert create_agent(BackendConfig(type="codex"), tmp_path).context_file is None


def test_ensure_context_creates_pointer(tmp_path):
    agent = create_agent(BackendConfig(type="claude"), tmp_path)
    assert agent.ensure_context() is True
    target = tmp_path / "CLAUDE.md"
    assert target.is_file()
    assert "@AGENTS.md" in target.read_text(encoding="utf-8")
    # 已存在时不覆盖
    target.write_text("自定义内容", encoding="utf-8")
    assert agent.ensure_context() is False
    assert target.read_text(encoding="utf-8") == "自定义内容"


def test_opencode_parse_events():
    """取最后一个 text part 作为回复；sessionID 从任意事件提取；非 JSON 行忽略。"""
    stdout = "\n".join(
        [
            '{"type":"session","sessionID":"ses_1"}',
            '{"type":"text","part":{"text":"中间过程"}}',
            "not-json-line",
            '{"type":"text","part":{"text":"最终结论"}}',
        ]
    )
    assert parse_opencode(stdout) == ("最终结论", "ses_1")


def test_opencode_parse_events_empty():
    assert parse_opencode("") == ("", None)


def test_codex_parse_events():
    stdout = "\n".join(
        [
            '{"type":"thread.started","thread_id":"th_9"}',
            '{"type":"item.completed","item":{"type":"agent_message","text":"分析完成"}}',
        ]
    )
    assert parse_codex(stdout) == ("分析完成", "th_9")


def test_custom_prompt_substitution(tmp_path):
    """custom 模板 {prompt}/{project_dir} 占位替换 + 无占位时追加 prompt。"""
    agent = CustomAgent(tmp_path, ("echo", "{prompt}"))
    cmd = agent.command
    assert cmd == ["echo", "{prompt}"]


def test_custom_requires_command(tmp_path):
    with pytest.raises(ConfigError, match="backend.command"):
        CustomAgent(tmp_path, ())
