"""取证要素确定性解析测试：检索标识提取与时间窗解析（不含模型调用、不含 IO）。"""

from datetime import datetime

import pytest

from logbot.forensics import extract_identifier, extract_time_window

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


def test_window_unparseable_returns_none():
    """无日期钟点结构 / 非法月份 / 逆序窗口一律视为解析不出。"""
    assert extract_time_window("下午三点左右挂的", now=_NOW) is None
    assert extract_time_window("最近老是出问题", now=_NOW) is None
    assert extract_time_window("2026-13-40 10:00-11:00", now=_NOW) is None
    assert extract_time_window("今天 15:00-14:00", now=_NOW) is None
