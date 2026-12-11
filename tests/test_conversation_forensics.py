"""P2-3 全链路集成测试：群消息 → 取证编排 → 证据链 prompt → agent 回复。

用 tmp_path 造 local_dir 日志 + RecordingAgent（假 agent 后端，记录收到的
prompt 与 session_id），验证：证据块含文件路径/行号/时间戳、无证据不调模型、
无日志源或无标识走原对话路径、手册上下文仍在、降级重试不被破坏。
"""

import asyncio
from datetime import datetime
from pathlib import Path

import logbot.forensics as forensics_mod
from logbot.agent.base import AgentBackend, AgentResult
from logbot.conversation import ConversationRunner
from logbot.logsource.local_dir import LocalDirLogSource
from logbot.models import LogSourceConfig
from logbot.session import SessionStore

SN = "X100B123456789012345"
# 消息自带显式时间窗，保证测试不依赖真实时钟
MSG = f"{SN} 2026-12-11 10:00~11:00 为什么失败"


class RecordingAgent(AgentBackend):
    """假 agent 后端：记录每次调用的 prompt 与 session_id，按脚本出队返回结果。"""

    name = "recording"

    def __init__(self, results=None, skills_context=""):
        super().__init__(Path("."), timeout=5, skills_context=skills_context)
        self.results = list(results or [])
        self.prompts: list[str] = []
        self.calls: list[str | None] = []

    def run(self, prompt, session_id=None):
        self.prompts.append(prompt)
        self.calls.append(session_id)
        if self.results:
            return self.results.pop(0)
        return AgentResult(text="已基于证据完成归因", session_id="s-new")


def _store(tmp_path) -> SessionStore:
    return SessionStore(f"sqlite:///{(tmp_path / 's.db').as_posix()}")


def _log_file(tmp_path, name="app.log", text="") -> Path:
    path = tmp_path / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(text, encoding="utf-8")
    return path


def _source(tmp_path, **overrides) -> LocalDirLogSource:
    kwargs = {"name": "server-local", "type": "local_dir", "path": str(tmp_path)}
    kwargs.update(overrides)
    return LocalDirLogSource(LogSourceConfig(**kwargs))


def test_evidence_prompt_full_chain(tmp_path):
    """有证据：agent 收到「用户消息+证据块」；块内含路径/行号/时间戳；窗口外行被过滤。"""
    log = _log_file(
        tmp_path,
        text=(
            "2026-12-11 10:00:00 INFO boot ok\n"
            "2026-12-11 10:01:00 ERROR sn=X100B123456789012345 task failed\n"
            "2026-12-11 11:30:00 ERROR sn=X100B123456789012345 out of window\n"
        ),
    )
    store = _store(tmp_path)
    agent = RecordingAgent()
    runner = ConversationRunner(agent, store, logsources=(_source(tmp_path),))

    reply = asyncio.run(runner.handle("dingtalk", "c1", MSG))

    assert reply == "已基于证据完成归因"
    assert agent.calls == [None]  # 新会话首轮
    assert store.get("dingtalk", "c1") == "s-new"
    prompt = agent.prompts[0]
    assert prompt.startswith(MSG)  # 用户消息在前
    assert "以下为系统拉取的日志证据" in prompt
    assert "结论只能基于这些证据" in prompt
    # 证据行带 文件路径:行号 + 时间戳 + 原文
    assert f"[server-local] {log}:2 2026-12-11 10:01:00" in prompt
    assert "task failed" in prompt
    # 时间窗 10:00~11:00：窗口外行与不含标识的行都不进证据块
    assert "out of window" not in prompt
    assert "boot ok" not in prompt


def test_no_evidence_reply_without_agent_call(tmp_path):
    """扫描成功但零匹配：逐源转述原因直接回复，不调模型（无证据不下结论）。"""
    _log_file(tmp_path, text="hello\nworld\n")
    agent = RecordingAgent()
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(_source(tmp_path),))

    reply = asyncio.run(runner.handle("dingtalk", "c1", MSG))

    assert agent.prompts == []  # agent 未被调用
    assert f"未在配置的日志源中检索到「{SN}」的证据" in reply
    assert "扫描完成但无匹配" in reply
    assert "[server-local]" in reply
    assert "不做推测" in reply


def test_fetch_failure_reply(tmp_path):
    """拉取失败（目录不存在）：回复点名来源与失败原因，不臆测、不调模型。"""
    agent = RecordingAgent()
    src = _source(tmp_path, path=str(tmp_path / "nope"))
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(src,))

    reply = asyncio.run(runner.handle("dingtalk", "c1", MSG))

    assert agent.prompts == []
    assert "拉取失败" in reply
    assert "目录不存在" in reply


def test_plain_path_without_forensics(tmp_path):
    """未配置日志源 / 消息无标识：prompt 原样透传，行为与基线一致。"""
    _log_file(tmp_path, text=f"2026-12-11 10:01:00 sn={SN}\n")
    # 场景 A：没有日志源配置
    agent_a = RecordingAgent()
    runner_a = ConversationRunner(agent_a, _store(tmp_path))
    reply_a = asyncio.run(runner_a.handle("dingtalk", "c1", MSG))
    assert agent_a.prompts == [MSG]
    assert reply_a == "已基于证据完成归因"
    # 场景 B：配置了日志源，但消息无检索标识
    agent_b = RecordingAgent()
    runner_b = ConversationRunner(agent_b, _store(tmp_path), logsources=(_source(tmp_path),))
    asyncio.run(runner_b.handle("dingtalk", "c2", "机器人今天怎么了，帮我看看"))
    assert agent_b.prompts == ["机器人今天怎么了，帮我看看"]


def test_skills_context_still_prepended(tmp_path):
    """手册上下文仍在新会话首轮最前（基类 build_prompt 行为不因取证编排改变）。"""
    _log_file(tmp_path, text=f"2026-12-11 10:01:00 ERROR sn={SN} task failed\n")
    agent = RecordingAgent(skills_context="【取证手册（系统注入）】总约束标记")
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(_source(tmp_path),))

    asyncio.run(runner.handle("dingtalk", "c1", MSG))

    prompt = agent.prompts[0]
    assert prompt.startswith("【取证手册（系统注入）】")  # 手册在最前
    assert "以下为系统拉取的日志证据" in prompt  # 证据块仍在
    assert SN in prompt


def test_degrade_retry_preserved_with_evidence(tmp_path):
    """有证据时复用会话失败 → 降级新会话重试一次，降级逻辑不被取证编排破坏。"""
    _log_file(tmp_path, text=f"2026-12-11 10:01:00 ERROR sn={SN} task failed\n")
    store = _store(tmp_path)
    store.save("dingtalk", "c1", "old")
    agent = RecordingAgent(
        [
            AgentResult(text="失败", ok=False, retryable=True),
            AgentResult(text="成功", session_id="new"),
        ]
    )
    runner = ConversationRunner(agent, store, logsources=(_source(tmp_path),))

    reply = asyncio.run(runner.handle("dingtalk", "c1", MSG))

    assert reply == "成功"
    assert agent.calls == ["old", None]
    assert store.get("dingtalk", "c1") == "new"
    assert len(agent.prompts) == 2  # 两次调用都携带证据块
    assert "以下为系统拉取的日志证据" in agent.prompts[1]


def test_evidence_truncated_at_limit(tmp_path):
    """证据超过 200 行：只展示前 200 行，块尾注明总行数（不静默丢弃）。"""
    rows = [f"2026-12-11 10:{i // 60:02d}:{i % 60:02d} sn={SN} event {i}" for i in range(250)]
    _log_file(tmp_path, text="\n".join(rows) + "\n")
    agent = RecordingAgent()
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(_source(tmp_path),))

    asyncio.run(runner.handle("dingtalk", "c1", f"{SN} 2026-12-11 00:00~23:59 大面积失败"))

    prompt = agent.prompts[0]
    assert prompt.count("[server-local]") == 200  # 截断到上限
    assert "共 250 行" in prompt
    assert "已截断" in prompt
    assert "event 0" in prompt  # 保留前 200 行
    assert "event 249" not in prompt


def test_default_full_day_window(tmp_path, monkeypatch):
    """消息未给出可解析时间窗 → 缺省取当天全天窗口（注入固定 now 保证确定性）。"""
    monkeypatch.setattr(forensics_mod, "_cn_now", lambda: datetime(2026, 12, 11, 15, 0))
    _log_file(tmp_path, text=f"2026-12-11 08:00:00 ERROR sn={SN} morning crash\n")
    agent = RecordingAgent()
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(_source(tmp_path),))

    asyncio.run(runner.handle("dingtalk", "c1", f"{SN} 挂了帮我看看"))

    prompt = agent.prompts[0]
    assert "时间窗: 2026-12-11 00:00:00 ~ 2026-12-11 23:59:59" in prompt
    assert "morning crash" in prompt  # 当天全天窗口命中
