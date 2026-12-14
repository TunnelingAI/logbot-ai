"""P2-3 全链路集成测试：群消息 → 取证编排 → 证据链 prompt → agent 回复。

用 tmp_path 造 local_dir 日志 + RecordingAgent（假 agent 后端，记录收到的
prompt 与 session_id），验证：证据块含文件路径/行号/时间戳、无证据转交模型
补充排查且模型失败时确定性兜底、无日志源或无标识走原对话路径、手册上下文
仍在、降级重试不被破坏。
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
    """假 agent 后端：记录每次调用的 prompt 与 session_id，按脚本出队返回结果。

    error 非空时抛出该异常，用于模拟 agent 命令缺失/超时等调用失败。
    """

    name = "recording"

    def __init__(self, results=None, skills_context="", error=None):
        super().__init__(Path("."), timeout=5, skills_context=skills_context)
        self.results = list(results or [])
        self.error = error
        self.prompts: list[str] = []
        self.calls: list[str | None] = []

    def run(self, prompt, session_id=None):
        self.prompts.append(prompt)
        self.calls.append(session_id)
        if self.error is not None:
            raise self.error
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


def test_no_evidence_handed_to_agent(tmp_path):
    """扫描成功但零匹配：逐源原因拼进 prompt 交模型补充排查，回复取模型文本。"""
    _log_file(tmp_path, text="hello\nworld\n")
    agent = RecordingAgent(
        results=[AgentResult(text="已换关键词复查，仍无相关日志", session_id="s2")]
    )
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(_source(tmp_path),))

    reply = asyncio.run(runner.handle("dingtalk", "c1", MSG))

    assert reply == "已换关键词复查，仍无相关日志"
    assert len(agent.prompts) == 1  # 调用模型一次
    prompt = agent.prompts[0]
    assert prompt.startswith(MSG)  # 用户原消息在前
    assert f"系统已按「{SN}」在 2026-12-11 10:00:00 ~ 2026-12-11 11:00:00 " in prompt
    assert "未取得任何证据" in prompt
    assert "逐源结果:" in prompt
    assert "[server-local] 扫描完成但无匹配" in prompt
    assert "禁止编造" in prompt
    assert "未取到证据" in prompt


def test_fetch_failure_handed_to_agent(tmp_path):
    """拉取失败（目录不存在）：失败来源与原因交模型，由模型决定换途径排查或如实告知。"""
    agent = RecordingAgent(results=[AgentResult(text="请确认服务器目录配置", session_id="s2")])
    src = _source(tmp_path, path=str(tmp_path / "nope"))
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(src,))

    reply = asyncio.run(runner.handle("dingtalk", "c1", MSG))

    assert reply == "请确认服务器目录配置"
    prompt = agent.prompts[0]
    assert "未取得任何证据" in prompt
    assert "[server-local] 拉取失败" in prompt
    assert "目录不存在" in prompt


def test_no_evidence_fallback_when_agent_fails(tmp_path):
    """管线未命中且模型失败：确定性逐源原因兜底并注明模型未完成，不留空回复、不推测。"""
    _log_file(tmp_path, text="hello\n")
    # 路径 A：agent 返回 ok=False（执行失败或无文本回复）
    agent = RecordingAgent(results=[AgentResult(text="", ok=False)])
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(_source(tmp_path),))
    reply = asyncio.run(runner.handle("dingtalk", "c1", MSG))
    assert reply.startswith(f"未在配置的日志源中检索到「{SN}」的证据")
    assert "扫描完成但无匹配" in reply
    assert "不做推测" in reply
    assert "模型补充排查未完成" in reply

    # 路径 B：agent 命令缺失（抛 FileNotFoundError）
    agent_b = RecordingAgent(error=FileNotFoundError("recording"))
    runner_b = ConversationRunner(agent_b, _store(tmp_path), logsources=(_source(tmp_path),))
    reply_b = asyncio.run(runner_b.handle("dingtalk", "c2", MSG))
    assert reply_b.startswith("未在配置的日志源中检索到")
    assert "模型补充排查未完成：未找到 recording 命令" in reply_b


def test_model_failure_with_evidence_keeps_error_text(tmp_path):
    """有证据但模型失败：仍只回复失败说明，不误报「未检索到证据」。"""
    _log_file(tmp_path, text=f"2026-12-11 10:01:00 ERROR sn={SN} task failed\n")
    agent = RecordingAgent(error=FileNotFoundError("recording"))
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(_source(tmp_path),))

    reply = asyncio.run(runner.handle("dingtalk", "c1", MSG))

    assert "未找到 recording 命令" in reply
    assert "未在配置的日志源中检索到" not in reply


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


def test_degrade_retry_preserved_without_evidence(tmp_path):
    """无证据时复用会话失败：降级新会话重试一次，两次 prompt 都带逐源原因。"""
    _log_file(tmp_path, text="hello\n")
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
    assert len(agent.prompts) == 2
    assert all("未取得任何证据" in p for p in agent.prompts)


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


def test_no_evidence_prompt_notes_default_window(tmp_path, monkeypatch):
    """无证据且消息无时间窗：prompt 注明「取当天全天」，模型据此判断是否放宽/收窄窗口。"""
    monkeypatch.setattr(forensics_mod, "_cn_now", lambda: datetime(2026, 12, 11, 15, 0))
    _log_file(tmp_path, text="hello\n")
    agent = RecordingAgent()
    runner = ConversationRunner(agent, _store(tmp_path), logsources=(_source(tmp_path),))

    asyncio.run(runner.handle("dingtalk", "c1", f"{SN} 挂了帮我看看"))

    prompt = agent.prompts[0]
    assert "系统已按" in prompt
    assert "（消息未指定时间窗，取当天全天）" in prompt
    assert "未取得任何证据" in prompt
