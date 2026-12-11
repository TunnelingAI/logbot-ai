"""markdown→纯文本转换测试（钉钉 text 消息排版）。"""

from logbot.textfmt import md_to_plain_text


def test_heading_to_brackets():
    assert md_to_plain_text("## 结论\n内容") == "【结论】\n内容"


def test_bold_italic_stripped():
    assert md_to_plain_text("**重点** 和 *斜体* 和 __下划线__") == "重点 和 斜体 和 下划线"


def test_inline_code_backticks_removed():
    assert md_to_plain_text("执行 `logbot doctor` 检查") == "执行 logbot doctor 检查"


def test_fenced_code_block_prefixed():
    md = "证据：\n```log\n2026-01-01 ERROR x=1\n2026-01-01 WARN  y=2\n```\n结束"
    out = md_to_plain_text(md)
    assert "│ 2026-01-01 ERROR x=1" in out
    assert "│ 2026-01-01 WARN  y=2" in out
    assert "```" not in out


def test_table_to_rows():
    md = "| 时间 | 事件 |\n|---|---|\n| 10:00 | 心跳丢失 |\n| 10:01 | 重连 |"
    out = md_to_plain_text(md)
    assert "时间 ｜ 事件" in out
    assert "10:00 ｜ 心跳丢失" in out
    assert "---" not in out


def test_link_expanded():
    assert md_to_plain_text("见 [文档](https://example.com/a)") == "见 文档（https://example.com/a）"


def test_list_and_quote_markers():
    out = md_to_plain_text("- 第一项\n> 引用内容")
    assert "• 第一项" in out
    assert "引用内容" in out
    assert ">" not in out


def test_empty_input():
    assert md_to_plain_text("") == ""
    assert md_to_plain_text(None) == ""


def test_html_and_excessive_blank_lines():
    out = md_to_plain_text("a<br>b\n\n\n\nc")
    assert out == "a\nb\n\nc"
