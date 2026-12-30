from __future__ import annotations

import hashlib

from docdev.frontends.markdown import MarkdownFrontend
from docdev.ir.model import SourceFile


def parse(text: str, uri: str = "doc.md"):
    source = SourceFile(
        uri=uri,
        format="markdown",
        text=text,
        hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
    return source, MarkdownFrontend().parse(source)


def test_raw_coverage_and_block_kinds():
    text = (
        "---\n"
        "title: 示例\n"
        "custom: [a, b]\n"
        "---\n"
        "\n"
        "# 标题\n"
        "\n"
        "段落[链接](#anchor){role=basis}。\n"
        "\n"
        "```python\n"
        "print(1)\n"
        "```\n"
        "\n"
        "| 名称 | 值 |\n"
        "| --- | --- |\n"
        "| a | b |\n"
        "\n"
        "- 一\n"
        "- 二\n"
        "\n"
        "> 引用\n"
        "\n"
        "![[other.md#part]]\n"
        "\n"
        ":::note\n"
        "未知指令\n"
        ":::\n"
    )
    source, parsed = parse(text)
    nodes = parsed.ast.nodes

    assert [node.kind for node in nodes] == [
        "front_matter",
        "heading",
        "paragraph",
        "code",
        "table",
        "list",
        "quote",
        "include",
        "raw",
    ]
    assert "".join(node.raw for node in nodes) == text
    assert nodes[0].span.start == 0
    assert nodes[-1].span.end == len(text.encode("utf-8"))
    assert nodes[0].attrs["pairs"] == [
        {"key": "title", "value": "示例"},
        {"key": "custom", "value": "[a, b]"},
    ]

    heading = nodes[1]
    assert heading.attrs["level"] == 1
    assert heading.attrs["text"] == "标题"
    assert heading.attrs["explicit_id"] is None

    inlines = nodes[2].attrs["inlines"]
    assert [(item.kind, item.text) for item in inlines] == [
        ("text", "段落"),
        ("link", "链接"),
        ("text", "。"),
    ]
    link = inlines[1]
    assert link.target == "#anchor"
    assert link.role == "basis"
    assert source.text.encode("utf-8")[link.span.start : link.span.end].decode("utf-8") == (
        "[链接](#anchor){role=basis}"
    )

    assert nodes[3].attrs == {"language": "python", "code": "print(1)"}
    assert nodes[4].attrs == {"header": ["名称", "值"], "rows": [["a", "b"]], "links": []}
    assert nodes[5].attrs["ordered"] is False
    assert nodes[5].attrs["items"] == ["一", "二"]
    assert nodes[6].attrs["text"] == "引用"
    assert nodes[7].attrs["target"] == "other.md#part"
    assert nodes[8].raw.startswith(":::note")
    assert [item.code for item in parsed.diagnostics] == ["PARSE001"]


def test_heading_explicit_anchor_and_closing_hashes():
    _, parsed = parse("## 步骤 {#steps} ##\n\n# C#\n")
    heading, second = parsed.ast.nodes
    assert heading.attrs["text"] == "步骤"
    assert heading.attrs["explicit_id"] == "steps"
    assert second.attrs["text"] == "C#"
    assert second.attrs["explicit_id"] is None


def test_inline_rules_roles_and_notes():
    text = (
        "[x](a.md){role=basis} ![alt](img.png) `[no](link)` "
        "\\[esc](x) [bad](b.md){role=unknown}\n"
    )
    _, parsed = parse(text)
    node = parsed.ast.nodes[0]
    inlines = node.attrs["inlines"]
    links = [item for item in inlines if item.kind == "link"]
    images = [item for item in inlines if item.kind == "image"]
    codes = [item for item in inlines if item.kind == "code"]

    assert [(item.text, item.target, item.role) for item in links] == [
        ("x", "a.md", "basis"),
        ("bad", "b.md", None),
    ]
    assert [(item.text, item.target) for item in images] == [("alt", "img.png")]
    assert [item.text for item in codes] == ["[no](link)"]
    assert any("esc" in item.text for item in inlines if item.kind == "text")
    assert [item.code for item in parsed.diagnostics] == ["PARSE002"]


def test_front_matter_fence_and_crlf():
    text = "---\r\ntitle: X\r\n---\r\n\r\n# T\r\n\r\nBody\r\n"
    source, parsed = parse(text)
    nodes = parsed.ast.nodes
    assert [node.kind for node in nodes] == ["front_matter", "heading", "paragraph"]
    assert "".join(node.raw for node in nodes) == text
    assert source.line_col(source.char_to_byte(text.index("Body"))) == (7, 1)

    _, unclosed = parse("```\nabc\n")
    code = unclosed.ast.nodes[0]
    assert code.kind == "code"
    assert code.attrs["code"] == "abc"


def test_table_without_separator_is_paragraph():
    _, parsed = parse("| a | b |\n| c | d |\n")
    assert [node.kind for node in parsed.ast.nodes] == ["paragraph"]


def test_empty_and_whitespace_only_documents_keep_raw_coverage():
    _, parsed = parse("")
    assert parsed.ast.nodes == []

    source, whitespace = parse(" \n\n\t\n")
    assert [node.kind for node in whitespace.ast.nodes] == ["trivia"]
    assert whitespace.ast.nodes[0].raw == source.text

def test_inline_emphasis_and_strong():
    _, parsed = parse("**bold** and *em* and 3 * 4 * 5\n")
    node = parsed.ast.nodes[0]
    marked = [
        (item.kind, item.text)
        for item in node.attrs["inlines"]
        if item.kind != "text"
    ]
    assert marked == [("strong", "bold"), ("emphasis", "em")]
    assert "3 * 4 * 5" in "".join(item.text for item in node.attrs["inlines"])
