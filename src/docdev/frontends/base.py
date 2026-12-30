"""前端接口与解析结果。"""

from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field

from ..ir.model import Diagnostic, DocumentAst, SourceFile


@dataclass
class ParseResult:
    ast: DocumentAst
    diagnostics: list[Diagnostic] = field(default_factory=list)


class Frontend(ABC):
    """把一种源格式解析为无损 AST。"""

    name: str = ""
    extensions: tuple[str, ...] = ()

    @abstractmethod
    def parse(self, source: SourceFile) -> ParseResult:
        raise NotImplementedError
