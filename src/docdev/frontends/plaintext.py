"""纯文本前端：完整保留内容，不猜测任何语义。"""

from __future__ import annotations

from ..ir.model import AstNode, DocumentAst, SourceFile
from .base import ParseResult


def parse_text(source: SourceFile) -> ParseResult:
    node = AstNode(
        kind="text",
        attrs={"text": source.text},
        children=[],
        span=source.span(0, len(source.text)),
        raw=source.text,
    )
    return ParseResult(ast=DocumentAst([node]), diagnostics=[])
