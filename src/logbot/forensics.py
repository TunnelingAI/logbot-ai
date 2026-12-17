"""取证编排：从群消息确定性提取检索标识/时间窗，逐源拉取并汇总日志证据。

职责边界：本模块只做「确定性解析 + 同步拉取 + 结构化汇总 + 文案组装」，
不调用任何模型；证据行渲染复用 textfmt，「无证据不下结论」的最终表达
（交模型归因 / 转交模型补充排查 / 兜底回复无证据原因）由会话层决策。

确定性纪律：标识与时间窗解析全部基于显式规则（正则 + 固定时段表），
不猜、不回退到玄学；解析不出就明确返回 None，由上层走既定缺省策略。
"""

from __future__ import annotations

import logging
import re
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, time, timedelta
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from logbot.logsource.base import FetchResult, LogLine, LogSource, parse_line_timestamp
from logbot.textfmt import render_log_lines

logger = logging.getLogger(__name__)

# —— 检索标识：含数字的较长连续 token ——
# 刻意不含连字符/冒号/点：避免把「2026-12-11」「10:00:00」这类时间写法误吃成标识。
# ≥8 位且至少含一个数字：设备 SN / traceId / 订单号都能命中；
# 纯字母单词（无数字）与短 token（如 2026、v2）天然排除。
_IDENTIFIER_TOKEN = re.compile(r"[A-Za-z0-9_]{8,}")
_HAS_DIGIT = re.compile(r"\d")

# —— 时间窗解析 ——
# 钟点区间分隔符：~ - — 至 到（两侧允许空白）
_SEP = r"(?:[~\-—]|至|到)"

# 1) 绝对日期 + 钟点区间：「2026-12-11 10:00~11:00」（分钟两位，秒可选，日期分隔符兼容 /）
_ABS_RANGE = re.compile(
    rf"(?P<y>\d{{4}})[-/](?P<mo>\d{{1,2}})[-/](?P<d>\d{{1,2}})\s+"
    rf"(?P<h1>\d{{1,2}}):(?P<m1>\d{{2}})(?::(?P<s1>\d{{2}}))?\s*{_SEP}\s*"
    rf"(?P<h2>\d{{1,2}}):(?P<m2>\d{{2}})(?::(?P<s2>\d{{2}}))?"
)

# 相对日用词；「大前天」排在最前，避免被「前天」抢先匹配
_DAYS = "大前天|今天|今日|昨天|昨日|前天"

# 2) 相对日（+可选时段词）+ 钟点区间：「昨天 09:00-12:00」「今天下午 14:00-15:00」
#    钟点区间比时段词更精确，同一相对日两者都出现时优先采用钟点区间。
_REL_RANGE = re.compile(
    rf"(?P<day>{_DAYS})(?P<period>上午|中午|下午|晚上)?\s*"
    rf"(?P<h1>\d{{1,2}}):(?P<m1>\d{{2}})(?::(?P<s1>\d{{2}}))?\s*{_SEP}\s*"
    rf"(?P<h2>\d{{1,2}}):(?P<m2>\d{{2}})(?::(?P<s2>\d{{2}}))?"
)

# 3) 相对日 + 时段词：「今天下午」（固定时段表，见 _PERIOD_RANGES）
_REL_PERIOD = re.compile(rf"(?P<day>{_DAYS})(?P<period>上午|中午|下午|晚上)")

# 3.5) 时刻 + 约略词：「13:58左右」「昨天 13:58 前后」→ 该时刻前后 ±5 分钟。
#      可带相对日/时段词前缀；区间写法（含分隔符）优先级更高，已在上方命中。
_MOMENT_AROUND = re.compile(
    rf"(?P<day>{_DAYS})?\s*(?:上午|中午|下午|晚上)?\s*"
    rf"(?P<h>\d{{1,2}}):(?P<m>\d{{2}})\s*(?:左右|前后|上下|附近)"
)

# 4) 相对日单独出现：「昨天」「前天」→ 该日全天（最后匹配，避免抢更精确的写法）
_REL_DAY = re.compile(rf"(?P<day>{_DAYS})")

# 相对日偏移（天）
_DAY_OFFSETS = {"大前天": 3, "今天": 0, "今日": 0, "昨天": 1, "昨日": 1, "前天": 2}
# 固定时段表（确定性，不做日出日落之类的动态推断）
_PERIOD_RANGES = {
    "上午": (time(6, 0), time(12, 0)),
    "中午": (time(11, 0), time(13, 0)),
    "下午": (time(12, 0), time(18, 0)),
    "晚上": (time(18, 0), time(23, 59, 59)),
}

_TZ_CN = "Asia/Shanghai"


def _cn_now() -> datetime:
    """当前 Asia/Shanghai 墙上时间（naive）；本机无 tz 数据库时退回系统本地时区。"""
    try:
        return datetime.now(ZoneInfo(_TZ_CN)).replace(tzinfo=None)
    except ZoneInfoNotFoundError:
        return datetime.now().astimezone().replace(tzinfo=None)


def extract_identifier(text: str) -> str | None:
    """提取消息中最明显的检索标识（设备 SN / traceId / 订单号等）。

    规则（确定性）：切出 [A-Za-z0-9_]+ 连续 token，保留「长度 ≥8 且至少含
    一个数字」的候选，取最长者（并列取先出现者）。提取不到返回 None。
    """
    candidates = [t for t in _IDENTIFIER_TOKEN.findall(text or "") if _HAS_DIGIT.search(t)]
    if not candidates:
        return None
    return max(candidates, key=len)  # max 并列时保留先出现者


def extract_time_window(
    text: str, now: datetime | None = None
) -> tuple[datetime, datetime] | None:
    """从消息解析时间窗，返回 (start, end)（naive 墙上时间，end 为含右边界）。

    按优先级依次尝试，命中即返回：
    1. 绝对日期+钟点区间：「2026-12-11 10:00~11:00」「2026-12-11 10:00-11:30:00」；
    2. 相对日（+时段词）+钟点区间：「昨天 09:00-12:00」「今天下午 14:00-15:00」
       （相对日按 Asia/Shanghai 本地时间解析，参考时刻由 now 或 _cn_now() 给出）；
    3. 时刻+约略词：「13:58左右」「昨天 13:58 前后」→ 该时刻前后 ±5 分钟；
    4. 相对日+时段词：「今天下午」（下午=12:00-18:00；上午/中午/晚上同理）；
    5. 相对日单独出现：「昨天」「前天」→ 该日 00:00–23:59:59（优先级最低）。
    非法取值（13 月、25 时、start > end 等）一律视为解析不出返回 None；
    上层对 None 的缺省策略是「当天 00:00–24:00」全天窗口。
    """
    today = (now or _cn_now()).date()
    m = _ABS_RANGE.search(text or "")
    if m:
        start = _compose(int(m["y"]), int(m["mo"]), int(m["d"]), m["h1"], m["m1"], m["s1"])
        end = _compose(int(m["y"]), int(m["mo"]), int(m["d"]), m["h2"], m["m2"], m["s2"])
        return _validated(start, end)
    m = _REL_RANGE.search(text or "")
    if m:
        day = today - timedelta(days=_DAY_OFFSETS[m["day"]])
        start = _compose(day.year, day.month, day.day, m["h1"], m["m1"], m["s1"])
        end = _compose(day.year, day.month, day.day, m["h2"], m["m2"], m["s2"])
        return _validated(start, end)
    m = _MOMENT_AROUND.search(text or "")
    if m:
        # 时刻 ± 左右/前后/上下/附近 → 前后 ±5 分钟；可带相对日前缀（昨天 13:58 前后）
        day = today - timedelta(days=_DAY_OFFSETS.get(m["day"], 0))
        moment = _compose(day.year, day.month, day.day, m["h"], m["m"], None)
        start, end = moment - timedelta(minutes=5), moment + timedelta(minutes=5)
        return _validated(start, end)
    m = _REL_PERIOD.search(text or "")
    if m:
        day = today - timedelta(days=_DAY_OFFSETS[m["day"]])
        lo, hi = _PERIOD_RANGES[m["period"]]
        return datetime.combine(day, lo), datetime.combine(day, hi)
    m = _REL_DAY.search(text or "")
    if m:
        day = today - timedelta(days=_DAY_OFFSETS[m["day"]])
        return datetime.combine(day, time(0, 0)), datetime.combine(day, time(23, 59, 59))
    return None


def _compose(
    year: int, month: int, day: int, h: str, m: str, s: str | None
) -> datetime | None:
    """拼装 naive datetime；非法取值（13 月/25 时等）返回 None。"""
    try:
        return datetime(year, month, day, int(h), int(m), int(s or 0))
    except ValueError:
        return None


def _validated(
    start: datetime | None, end: datetime | None
) -> tuple[datetime, datetime] | None:
    """窗口合法性：两端均可解析且 start <= end（逆序窗视为解析不出）。"""
    if start is None or end is None or start > end:
        return None
    return start, end


@dataclass(frozen=True)
class ForensicsContext:
    """一次取证编排的结构化汇总（会话层据此决定走证据归因还是转交补充排查）。"""

    identifier: str
    start: datetime
    end: datetime
    window_from_message: bool  # False = 消息未给出可解析时间窗，使用了当天全天缺省窗口
    results: tuple[FetchResult, ...]  # 与日志源配置顺序一致，逐源保留（含失败与空结果）

    @property
    def has_evidence(self) -> bool:
        return any(r.has_evidence for r in self.results)

    @property
    def lines(self) -> tuple[LogLine, ...]:
        """跨源合并的证据行：按行首时间戳升序（解析不出者排尾部，同键保持原序）。"""
        merged: list[LogLine] = []
        for r in self.results:
            merged.extend(r.lines)
        return tuple(sorted(merged, key=_ts_sort_key))


def _ts_sort_key(line: LogLine) -> datetime:
    ts = parse_line_timestamp(line.timestamp) if line.timestamp else None
    return ts.value if ts else datetime.max


def collect_evidence(prompt: str, logsources: Sequence[LogSource]) -> ForensicsContext | None:
    """取证编排入口：消息 → 要素提取 → 逐源拉取 → 结构化汇总。

    无检索标识或未配置日志源时返回 None（会话层走纯对话路径，行为不变）；
    时间窗解析不出时使用缺省策略：当天 00:00–24:00（Asia/Shanghai）。
    注意：指定窗口时行首无时间戳的日志行会被适配器跳过（FetchResult.reason
    有说明），这是日志源「无证据不下结论」契约的一部分。
    """
    identifier = extract_identifier(prompt)
    if not identifier or not logsources:
        return None
    window = extract_time_window(prompt)
    if window is None:
        day = _cn_now().date()
        start, end = datetime.combine(day, time.min), datetime.combine(day, time.max)
        from_message = False
    else:
        start, end = window
        from_message = True
    results = tuple(_fetch_one(src, identifier, start, end) for src in logsources)
    logger.info(
        "取证编排完成: 标识=%s 窗口=%s~%s 逐源=%s",
        identifier,
        start,
        end,
        [(r.source, r.ok, len(r.lines)) for r in results],
    )
    return ForensicsContext(
        identifier=identifier,
        start=start,
        end=end,
        window_from_message=from_message,
        results=results,
    )


def _fetch_one(
    src: LogSource, identifier: str, start: datetime, end: datetime
) -> FetchResult:
    """单源拉取；适配器承诺不抛拉取类异常，这里再兜底转为失败结果（不中断编排）。"""
    try:
        return src.fetch(identifier, start, end)
    except Exception as e:  # 编排层兜底：任何异常都降级为显式失败结果，不让单源拖垮全局
        logger.exception("日志源 %s 拉取异常", src.name)
        return FetchResult(
            source=src.name, identifier=identifier, ok=False, reason=f"拉取异常: {e}"
        )


def build_evidence_prompt(prompt: str, ctx: ForensicsContext) -> str:
    """组装带证据块的 agent prompt：用户消息在前，证据块显式标注来源与使用纪律。"""
    header = (
        f"以下为系统拉取的日志证据（检索标识: {ctx.identifier}；"
        f"时间窗: {_fmt_window(ctx)}）。结论只能基于这些证据："
        "引用需注明来源文件与行号，不得臆测或编造任何日志内容。"
    )
    parts = [prompt, "---", header, render_log_lines(ctx.lines)]
    failures = [r for r in ctx.results if not r.ok]
    if failures:
        detail = "；".join(f"[{r.source}] {r.reason}" for r in failures)
        parts.append(f"另有 {len(failures)} 个日志源未取得证据: {detail}")
    return "\n\n".join(parts)


def _window_note(ctx: ForensicsContext) -> str:
    """时间窗缺省说明：消息没给可解析时间窗时，提示当前用的是当天全天。"""
    return "" if ctx.window_from_message else "（消息未指定时间窗，取当天全天）"


def _no_evidence_rows(ctx: ForensicsContext) -> list[str]:
    """逐源结果行：点名来源 + 无匹配/失败 + 原因（兜底回复与补充排查 prompt 共用）。"""
    rows = []
    for r in ctx.results:
        label = "拉取失败" if not r.ok else "扫描完成但无匹配"
        rows.append(f"• [{r.source}] {label}：{r.reason or '（无补充说明）'}")
    return rows


def build_no_evidence_reply(ctx: ForensicsContext) -> str:
    """无证据的确定性回复：逐源转述无匹配/失败原因，不做任何推测。

    仅在「管线未命中、且模型补充排查也没能给出答复」时作为兜底文案使用。
    """
    return "\n".join(
        [
            f"未在配置的日志源中检索到「{ctx.identifier}」的证据，不做推测。",
            f"检索标识: {ctx.identifier}",
            f"时间窗: {_fmt_window(ctx)}{_window_note(ctx)}",
            "逐源结果:",
            *_no_evidence_rows(ctx),
            "建议: 确认标识/时间窗是否正确后重试，或直接粘贴关键日志片段。",
        ]
    )


def build_no_evidence_prompt(prompt: str, ctx: ForensicsContext) -> str:
    """组装「管线未命中」的 agent prompt：转述逐源结果，交模型补充排查。

    管线只按「标识 + 时间窗」扫一遍；模型可以换关键词、放宽时间窗，或到管线
    没覆盖的位置继续查。日志内容只能来自真实拉取结果，取不到证据时须如实说明。
    """
    note = "\n".join(
        [
            f"系统已按「{ctx.identifier}」在 {_fmt_window(ctx)}{_window_note(ctx)} "
            "检索了配置的日志源，未取得任何证据。逐源结果:",
            *_no_evidence_rows(ctx),
            "要求: 你可以换关键词、放宽时间窗，或用项目里的技能/工具到其他位置继续排查；"
            "日志内容只能来自实际拉取结果，禁止编造。若仍取不到相关日志，"
            "先转述上述逐源原因，再明确回复未取到证据，不要给出推测性结论。",
        ]
    )
    return "\n\n".join([prompt, "---", note])


def _fmt_window(ctx: ForensicsContext) -> str:
    fmt = "%Y-%m-%d %H:%M:%S"
    return f"{ctx.start.strftime(fmt)} ~ {ctx.end.strftime(fmt)}"
