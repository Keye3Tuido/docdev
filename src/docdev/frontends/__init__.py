"""格式前端与按格式分派。"""

from __future__ import annotations

from ..ir.model import SourceFile
from .base import ParseResult
from .data_json import parse_json
from .data_yaml import parse_yaml
from .markdown import MarkdownFrontend
from .plaintext import parse_text


def parse_source(source: SourceFile) -> ParseResult:
    if source.format == "markdown":
        return MarkdownFrontend().parse(source)
    if source.format == "json":
        return parse_json(source)
    if source.format == "yaml":
        return parse_yaml(source)
    if source.format == "text":
        return parse_text(source)
    raise ValueError(f"没有对应前端: {source.format}")
