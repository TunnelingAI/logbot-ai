"""会话编排测试：复用/降级/异常转文案（用假 agent，不调外部 CLI）。"""

import asyncio
from pathlib import Path

from logbot.agent.base import AgentBackend, AgentResult
from logbot.conversation import ConversationRunner
from logbot.session import SessionStore


class FakeAgent(AgentBackend):
    name = "fake"

    def __init__(self, script):
        super().__init__(Path("."), timeout=5)
        self.script = list(script)
        self.calls: list[str | None] = []

    def run(self, prompt, session_id=None):
        self.calls.append(session_id)
        return self.script.pop(0)


def _store(tmp_path):
    return SessionStore(f"sqlite:///{(tmp_path / 's.db').as_posix()}")


def test_degrade_to_new_session_on_retryable(tmp_path):
    """复用会话失败 → 删除旧会话 → 以新会话重试一次 → 保存新 session。"""
    store = _store(tmp_path)
    store.save("dingtalk", "c1", "old")
    agent = FakeAgent(
        [
            AgentResult(text="失败", ok=False, retryable=True),
            AgentResult(text="成功", session_id="new", ok=True),
        ]
    )
    runner = ConversationRunner(agent, store)

    reply = asyncio.run(runner.handle("dingtalk", "c1", "查日志"))

    assert reply == "成功"
    assert agent.calls == ["old", None]
    assert store.get("dingtalk", "c1") == "new"


def test_no_degrade_when_ok(tmp_path):
    store = _store(tmp_path)
    store.save("dingtalk", "c1", "sid")
    agent = FakeAgent([AgentResult(text="正常", session_id="sid", ok=True)])
    runner = ConversationRunner(agent, store)

    reply = asyncio.run(runner.handle("dingtalk", "c1", "查日志"))

    assert reply == "正常"
    assert agent.calls == ["sid"]
    assert store.get("dingtalk", "c1") == "sid"


def test_new_session_failure_not_retried(tmp_path):
    """新会话本身就失败时不重试（reused 为空）。"""
    store = _store(tmp_path)
    agent = FakeAgent([AgentResult(text="失败", ok=False, retryable=True)])
    runner = ConversationRunner(agent, store)

    reply = asyncio.run(runner.handle("dingtalk", "c1", "查日志"))

    assert reply == "失败"
    assert agent.calls == [None]


def test_reset_clears_session(tmp_path):
    store = _store(tmp_path)
    store.save("dingtalk", "c1", "sid")
    runner = ConversationRunner(FakeAgent([]), store)
    runner.reset("dingtalk", "c1")
    assert store.get("dingtalk", "c1") is None


def test_file_not_found_turned_into_friendly_text(tmp_path):
    class MissingAgent(FakeAgent):
        def run(self, prompt, session_id=None):
            raise FileNotFoundError("not found")

    runner = ConversationRunner(MissingAgent([]), _store(tmp_path))
    reply = asyncio.run(runner.handle("dingtalk", "c1", "查日志"))
    assert "未找到 fake 命令" in reply
