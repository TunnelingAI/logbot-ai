"""取证要素确定性解析测试：检索标识提取与时间窗解析（不含模型调用、不含 IO）。"""

from datetime import datetime

import pytest

from logbot.forensics import (
    ForensicsContext,
    build_no_evidence_prompt,
    build_no_evidence_reply,
    extract_identifier,
    extract_time_window,
)
from logbot.logsource.base import FetchResult

# 相对时间统一用固定「现在」，测试不依赖真实时钟
_NOW = datetime(2026, 12, 11, 15, 30)


def test_identifier_sn():
    """设备 SN（字母开头、含数字的长 token）被完整提取。"""
    assert extract_identifier("X100B123456789012345 今天下午一直报错") == "X100B123456789012345"


def test_identifier_trace_and_order():
    """traceId（十六进制串）与订单号（纯数字长串）都能命中。"""
    assert extract_identifier("帮我查一下 traceId=a1b2c3d4e5f67890 的请求") == "a1b2c3d4e5f67890"
    assert extract_identifier("订单 20261211987654321 支付失败了") == "20261211987654321"


def test_identifier_prefers_longest():
    """多个候选取最长者：短 SN 让位于长 traceId。"""
    text = "sn=X100B123 短的 traceId=abc123def4567890 长的"
    assert extract_identifier(text) == "abc123def4567890"


def test_identifier_none_cases():
    """纯中文消息 / 不含数字的单词 / 短 token（时间碎片、版本号）都不构成标识。"""
    assert extract_identifier("今天服务好像有点慢，帮忙看看") is None
    assert extract_identifier("the authentication module seems broken") is None
    assert extract_identifier("版本 v2.3 build 5566 都试过了") is None


def test_identifier_ignores_time_fragments():
    """时间写法的碎片（2026/12/11、10、00）不构成候选，真正的 SN 正常胜出。"""
    assert extract_identifier("2026-12-11 10:00~11:00 X100B123456789012345 异常") == (
        "X100B123456789012345"
    )


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        (
            "X挂了 2026-12-11 10:00~11:00 帮我看看",
            (datetime(2026, 12, 11, 10, 0), datetime(2026, 12, 11, 11, 0)),
        ),
        (
            "2026-12-11 10:00-11:30 接口超时",
            (datetime(2026, 12, 11, 10, 0), datetime(2026, 12, 11, 11, 30)),
        ),
        (
            "2026/12/11 10:00:30~10:05:40 精确到秒",
            (datetime(2026, 12, 11, 10, 0, 30), datetime(2026, 12, 11, 10, 5, 40)),
        ),
    ],
)
def test_window_absolute(text, expected):
    """绝对日期+钟点区间：支持 ~ 与 - 分隔、/ 日期、可选秒。"""
    assert extract_time_window(text, now=_NOW) == expected


def test_window_relative_day_clock_range():
    """相对日+钟点区间：昨天/前天 按 Asia/Shanghai 本地日期回退。"""
    assert extract_time_window("昨天 09:00-12:00 机器人失联", now=_NOW) == (
        datetime(2026, 12, 10, 9, 0),
        datetime(2026, 12, 10, 12, 0),
    )
    assert extract_time_window("前天 08:00~09:00", now=_NOW) == (
        datetime(2026, 12, 9, 8, 0),
        datetime(2026, 12, 9, 9, 0),
    )


def test_window_this_afternoon():
    """「今天下午」按固定时段表展开为 12:00-18:00。"""
    assert extract_time_window("今天下午", now=_NOW) == (
        datetime(2026, 12, 11, 12, 0),
        datetime(2026, 12, 11, 18, 0),
    )


def test_window_afternoon_with_clock_range_wins():
    """「今天下午 14:00-15:00」：钟点区间比时段词更精确，优先采用。"""
    assert extract_time_window("今天下午 14:00-15:00", now=_NOW) == (
        datetime(2026, 12, 11, 14, 0),
        datetime(2026, 12, 11, 15, 0),
    )


def test_window_bare_relative_day_whole_day():
    """相对日单独出现：昨天/前天/大前天 → 该日全天，不再静默回退到今天。"""
    assert extract_time_window("昨天为什么离线", now=_NOW) == (
        datetime(2026, 12, 10, 0, 0),
        datetime(2026, 12, 10, 23, 59, 59),
    )
    assert extract_time_window("前天掉线了", now=_NOW) == (
        datetime(2026, 12, 9, 0, 0),
        datetime(2026, 12, 9, 23, 59, 59),
    )
    # 「大前天」不被「前天」抢先匹配：带时段词时按大前天计算
    assert extract_time_window("大前天下午重启过", now=_NOW) == (
        datetime(2026, 12, 8, 12, 0),
        datetime(2026, 12, 8, 18, 0),
    )


def test_window_unparseable_returns_none():
    """无日期钟点结构 / 非法月份 / 逆序窗口一律视为解析不出。"""
    assert extract_time_window("下午三点左右挂的", now=_NOW) is None
    assert extract_time_window("最近老是出问题", now=_NOW) is None
    assert extract_time_window("2026-13-40 10:00-11:00", now=_NOW) is None
    assert extract_time_window("今天 15:00-14:00", now=_NOW) is None


def _no_evidence_ctx(window_from_message: bool) -> ForensicsContext:
    return ForensicsContext(
        identifier="X100B123456789012345",
        start=datetime(2026, 12, 11, 0, 0),
        end=datetime(2026, 12, 11, 23, 59, 59),
        window_from_message=window_from_message,
        results=(
            FetchResult(
                source="server-local", identifier="X100B123456789012345", reason="无匹配行"
            ),
            FetchResult(
                source="robot-oss", identifier="X100B123456789012345", ok=False, reason="超时"
            ),
        ),
    )


def test_no_evidence_prompt_keeps_user_message_and_per_source_reasons():
    """补充排查 prompt：用户原消息在前，逐源点名无匹配/失败与原因，并写明禁止编造。"""
    ctx = _no_evidence_ctx(window_from_message=True)
    prompt = build_no_evidence_prompt("X100B123456789012345 为什么离线", ctx)

    assert prompt.startswith("X100B123456789012345 为什么离线\n\n---\n\n")
    assert "系统已按「X100B123456789012345」在 2026-12-11 00:00:00 ~ 2026-12-11 23:59:59" in prompt
    assert "未取得任何证据" in prompt
    assert "• [server-local] 扫描完成但无匹配：无匹配行" in prompt
    assert "• [robot-oss] 拉取失败：超时" in prompt
    assert "禁止编造" in prompt
    assert "不要给出推测性结论" in prompt
    assert "取当天全天" not in prompt  # 时间窗来自消息时不加缺省说明


def test_no_evidence_prompt_and_reply_note_default_window():
    """消息未给时间窗：补充排查 prompt 与兜底回复都注明「取当天全天」。"""
    ctx = _no_evidence_ctx(window_from_message=False)

    assert "（消息未指定时间窗，取当天全天）" in build_no_evidence_prompt("why", ctx)
    reply = build_no_evidence_reply(ctx)
    assert "（消息未指定时间窗，取当天全天）" in reply
    assert "未在配置的日志源中检索到" in reply
    assert "• [robot-oss] 拉取失败：超时" in reply
