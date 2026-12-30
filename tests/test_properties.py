from __future__ import annotations

import itertools
import json

import pytest

from docdev.frontends.markdown import MarkdownFrontend
from docdev.ir.model import SourceFile
from docdev.normalize.rules import normalize

FRAGMENTS = [
    "# 标题\n",
    "## 小节\n",
    "### 跳级\n",
    "段落[链接](#anchor){role=basis}\n",
    "```py\nprint('x')\n```\n",
    "| a | b |\n| --- | --- |\n| 1 | 2 |\n",
    "- 一\n- 二\n",
    "> 引用\n",
    "![[other.md#part]]\n",
    ":::note\n未知\n:::\n",
    "[b](#b) [c](other.md)\n",
    "\n",
]


def make_source(text: str) -> SourceFile:
    return SourceFile(uri="f.md", format="markdown", text=text, hash="h")


@pytest.mark.parametrize(
    ("first", "second"),
    list(itertools.product(range(len(FRAGMENTS)), repeat=2))[:80],
)
def test_fragment_pairs_preserve_source_and_are_deterministic(first, second):
    text = FRAGMENTS[first] + "\n" + FRAGMENTS[second]
    source = make_source(text)
    parsed = MarkdownFrontend().parse(source)
    assert "".join(node.raw for node in parsed.ast.nodes) == text
    first_result = normalize(source, parsed.ast)
    second_parsed = MarkdownFrontend().parse(make_source(text))
    second_result = normalize(make_source(text), second_parsed.ast)
    assert json.dumps(first_result.doc.to_dict(), ensure_ascii=False) == json.dumps(
        second_result.doc.to_dict(), ensure_ascii=False
    )
    assert [ref.to_dict() for ref in first_result.references] == [
        ref.to_dict() for ref in second_result.references
    ]


def test_crlf_fragments_preserve_coverage_and_normalize():
    for fragment in FRAGMENTS:
        text = "---\r\ntitle: T\r\n---\r\n\r\n# H\r\n\r\n" + fragment.replace("\n", "\r\n")
        source = make_source(text)
        parsed = MarkdownFrontend().parse(source)
        assert "".join(node.raw for node in parsed.ast.nodes) == text
        result = normalize(source, parsed.ast)
        assert result.doc.title == "T"
