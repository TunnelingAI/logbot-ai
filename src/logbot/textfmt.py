"""文本格式化：把 LLM 输出的 markdown 转成可读的纯文本。

钉钉 markdown 消息类型会被客户端固定渲染为窄卡片且无宽度参数，
因此统一走 text 类型（气泡与普通对话等宽），发送前做语法转换：
标题→【】、加粗/斜体去标记、代码块→│ 引用、表格→行式、链接→文本（URL）。
"""

from __future__ import annotations

import re
from collections.abc import Iterable

from logbot.logsource.base import LogLine


def render_log_lines(lines: Iterable[LogLine], max_lines: int = 200) -> str:
    """把 LogLine 序列渲染为证据文本块（markdown 围栏代码块，供 prompt 与回复复用）。

    每行格式：[来源] 文件路径:行号 时间戳 行原文（行首无时间戳时省略该段）；
    超过 max_lines 行时仅保留前 max_lines 行，并在块尾注明总行数（不静默丢弃）。
    """
    rows = []
    for line in lines:
        head = f"[{line.source}] {line.file_path}:{line.line_no}"
        if line.timestamp:
            head += f" {line.timestamp}"
        rows.append(f"{head} {line.content}")
    total = len(rows)
    if total > max_lines:
        rows = rows[:max_lines]
        rows.append(f"...（共 {total} 行，超出展示上限 {max_lines} 行，已截断）")
    body = "\n".join(rows) if rows else "（无证据行）"
    return f"```log\n{body}\n```"


def md_to_plain_text(md_text: str) -> str:
    """把 markdown 转成适合 IM text 消息展示的纯文本。"""
    text = md_text or ""

    # 1) 围栏代码块 → 每行加 │ 前缀（日志/证据行的引用视觉效果）
    def _fence_repl(m: re.Match[str]) -> str:
        lines = m.group(1).rstrip("\n").split("\n")
        return "\n".join(("│ " + line).rstrip() for line in lines) + "\n"

    text = re.sub(r"```[a-zA-Z0-9_-]*\s*\n(.*?)```", _fence_repl, text, flags=re.S)
    text = re.sub(r"^```.*$", "", text, flags=re.M)  # 未闭合残留

    # 2) 表格 → 行式（列1 ｜ 列2），并剔除 |---|---| 对齐行
    def _table_repl(m: re.Match[str]) -> str:
        rows = [r for r in m.group(0).strip().split("\n") if r.strip()]
        align = rows[1] if len(rows) >= 2 else ""
        if align and not align.replace("|", "").replace("-", "").replace(":", "").strip():
            rows.pop(1)
        out = [" ｜ ".join(c.strip() for c in r.strip().strip("|").split("|")) for r in rows]
        return "\n".join(out) + "\n"

    text = re.sub(r"(?:^\|.*\|\s*$\n?){2,}", _table_repl, text, flags=re.M)

    # 3) 标题 → 【标题】
    text = re.sub(r"^#{1,6}\s*(.+?)\s*#{0,6}\s*$", r"【\1】", text, flags=re.M)

    # 4) 加粗/斜体 → 去标记留内容
    text = re.sub(r"\*\*([^*]+)\*\*", r"\1", text)
    text = re.sub(r"(?<!\*)\*([^*\n]+)\*(?!\*)", r"\1", text)
    text = re.sub(r"__([^_]+)__", r"\1", text)

    # 5) 行内代码 → 去反引号
    text = re.sub(r"`([^`\n]+)`", r"\1", text)

    # 6) 链接 [文本](url) → 文本（url）
    def _link_repl(m: re.Match[str]) -> str:
        label, url = m.group(1).strip(), m.group(2).strip()
        return label if label == url or not url else f"{label}（{url}）"

    text = re.sub(r"\[([^\]]*)\]\(([^)]+)\)", _link_repl, text)

    # 7) 引用 > → 去标记；无序列表 -/*/+ → •
    text = re.sub(r"^>\s?", "", text, flags=re.M)
    text = re.sub(r"^\s*[-*+]\s+", "• ", text, flags=re.M)

    # 8) 分隔线 → 长破折线
    text = re.sub(r"^\s*(-{3,}|={3,}|\*{3,})\s*$", "──────────", text, flags=re.M)

    # 9) HTML 清理
    text = re.sub(r"<br\s*/?>", "\n", text, flags=re.I)
    text = re.sub(r"</?[a-zA-Z][^>]*>", "", text)

    # 10) 压缩 3+ 连续空行为 1 行
    text = re.sub(r"\n{3,}", "\n\n", text)
    return text.strip()
