from __future__ import annotations

from docdev.ir.model import SourceFile


def test_span_is_utf8_byte_range_and_line_col_is_codepoint_based():
    text = "# 标题\n\n段落[链接](#锚点)\n"
    source = SourceFile(uri="a.md", format="markdown", text=text, hash="h")
    index = text.index("链接")
    span = source.span(index, index + 2)
    assert source.text.encode("utf-8")[span.start : span.end].decode("utf-8") == "链接"
    assert source.line_col(source.char_to_byte(text.index("段落"))) == (3, 1)
    assert source.line_col(span.start) == (3, 4)


def test_crlf_line_positions():
    source = SourceFile(uri="b.md", format="markdown", text="a\r\n中文\r\n", hash="h")
    offset = source.char_to_byte(source.text.index("中文"))
    assert source.line_col(offset) == (2, 1)
    assert source.span(0, len(source.text)).end == len(source.text.encode("utf-8"))
