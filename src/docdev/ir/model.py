"""DocDev 的规范文档树与项目模型数据定义。"""

from __future__ import annotations

from bisect import bisect_right
from dataclasses import dataclass, field
from typing import Any, Iterable

SCHEMA_VERSION = "0.1"


def _jsonable(value: Any) -> Any:
    if hasattr(value, "to_dict"):
        return value.to_dict()
    if isinstance(value, dict):
        return {str(key): _jsonable(item) for key, item in value.items()}
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return value


@dataclass(frozen=True)
class Span:
    """源文件中的字节区间。"""

    uri: str
    start: int
    end: int

    def to_dict(self) -> dict[str, Any]:
        return {"uri": self.uri, "start": self.start, "end": self.end}


@dataclass
class SourceFile:
    """已读取的源文档与位置换算索引。"""

    uri: str
    format: str
    text: str
    hash: str
    encoding: str = "utf-8"
    _byte_offsets: list[int] = field(init=False, repr=False, default_factory=list)
    _line_starts: list[int] = field(init=False, repr=False, default_factory=list)

    def __post_init__(self) -> None:
        offsets = [0]
        total = 0
        for ch in self.text:
            total += len(ch.encode("utf-8"))
            offsets.append(total)
        self._byte_offsets = offsets
        starts = [0]
        for index, ch in enumerate(self.text):
            if ch == "\n":
                starts.append(index + 1)
        self._line_starts = starts

    def char_to_byte(self, index: int) -> int:
        return self._byte_offsets[index]

    def byte_to_char(self, offset: int) -> int:
        index = bisect_right(self._byte_offsets, offset) - 1
        return max(0, min(index, len(self.text)))

    def span(self, start_char: int, end_char: int) -> Span:
        return Span(self.uri, self.char_to_byte(start_char), self.char_to_byte(end_char))

    def line_col(self, byte_offset: int) -> tuple[int, int]:
        char_index = self.byte_to_char(byte_offset)
        line = bisect_right(self._line_starts, char_index)
        return line, char_index - self._line_starts[line - 1] + 1


@dataclass
class AstNode:
    """无损 AST 节点；raw 保留源文本。"""

    kind: str
    attrs: dict[str, Any]
    children: list["AstNode"]
    span: Span
    raw: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "attrs": _jsonable(self.attrs),
            "children": [child.to_dict() for child in self.children],
            "span": self.span.to_dict(),
        }


@dataclass
class DocumentAst:
    nodes: list[AstNode]

    def to_dict(self) -> dict[str, Any]:
        return {"nodes": [node.to_dict() for node in self.nodes]}


@dataclass
class Diagnostic:
    code: str
    severity: str
    message: str
    uri: str | None = None
    start: int | None = None
    end: int | None = None
    line: int | None = None
    col: int | None = None
    related: list[Span] = field(default_factory=list)

    @classmethod
    def at(
        cls,
        span: Span,
        code: str,
        severity: str,
        message: str,
        related: Iterable[Span] = (),
    ) -> "Diagnostic":
        return cls(
            code=code,
            severity=severity,
            message=message,
            uri=span.uri,
            start=span.start,
            end=span.end,
            related=list(related),
        )

    def to_dict(self) -> dict[str, Any]:
        return {
            "code": self.code,
            "severity": self.severity,
            "message": self.message,
            "uri": self.uri,
            "start": self.start,
            "end": self.end,
            "line": self.line,
            "col": self.col,
            "related": [span.to_dict() for span in self.related],
        }


def make_diagnostic(
    source: SourceFile,
    code: str,
    severity: str,
    message: str,
    start_char: int,
    end_char: int | None = None,
    related: Iterable[Span] = (),
) -> Diagnostic:
    """用字符索引创建带字节位置与行列的诊断。"""

    if end_char is None:
        end_char = start_char
    start_byte = source.char_to_byte(start_char)
    end_byte = source.char_to_byte(end_char)
    line, col = source.line_col(start_byte)
    return Diagnostic(
        code=code,
        severity=severity,
        message=message,
        uri=source.uri,
        start=start_byte,
        end=end_byte,
        line=line,
        col=col,
        related=list(related),
    )


@dataclass
class Inline:
    """行内元素；link 与 image 携带目标，link 可携带关系角色。"""

    kind: str
    text: str = ""
    target: str | None = None
    role: str | None = None
    span: Span | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": self.kind,
            "text": self.text,
            "target": self.target,
            "role": self.role,
            "span": self.span.to_dict() if self.span is not None else None,
        }


def inline_text(inlines: Iterable[Inline]) -> str:
    return "".join(inline.text for inline in inlines)


@dataclass
class NormalizationEdit:
    rule: str
    span: Span
    before: str
    after: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "rule": self.rule,
            "span": self.span.to_dict(),
            "before": self.before,
            "after": self.after,
        }


@dataclass
class Block:
    kind: str
    span: Span
    inlines: list[Inline] = field(default_factory=list)
    attrs: dict[str, Any] = field(default_factory=dict)

    def to_dict(self) -> dict[str, Any]:
        data: dict[str, Any] = {"kind": self.kind, "span": self.span.to_dict()}
        if self.inlines:
            data["inlines"] = [inline.to_dict() for inline in self.inlines]
        if self.attrs:
            data["attrs"] = _jsonable(self.attrs)
        return data


@dataclass
class Section:
    id: str
    heading: list[Inline]
    source_level: int
    depth: int
    span: Span
    blocks: list[Block] = field(default_factory=list)
    sections: list["Section"] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "heading": [inline.to_dict() for inline in self.heading],
            "sourceLevel": self.source_level,
            "depth": self.depth,
            "span": self.span.to_dict(),
            "blocks": [block.to_dict() for block in self.blocks],
            "sections": [section.to_dict() for section in self.sections],
        }


@dataclass
class DocIR:
    schema_version: str
    id: str
    title: str
    title_source: str
    metadata: dict[str, Any]
    preamble: list[Block]
    sections: list[Section]
    edits: list[NormalizationEdit]
    source_uri: str
    source_hash: str

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": self.schema_version,
            "id": self.id,
            "title": self.title,
            "titleSource": self.title_source,
            "metadata": _jsonable(self.metadata),
            "preamble": [block.to_dict() for block in self.preamble],
            "sections": [section.to_dict() for section in self.sections],
            "edits": [edit.to_dict() for edit in self.edits],
            "source": {"uri": self.source_uri, "hash": self.source_hash},
        }


@dataclass
class Symbol:
    id: str
    kind: str
    name: str
    scope: str
    span: Span
    aliases: list[str] = field(default_factory=list)
    status: str = "active"
    module: str = ""

    def to_dict(self) -> dict[str, Any]:
        return {
            "id": self.id,
            "kind": self.kind,
            "name": self.name,
            "scope": self.scope,
            "aliases": list(self.aliases),
            "status": self.status,
            "span": self.span.to_dict(),
            "module": self.module,
        }


@dataclass
class Reference:
    spec: str
    kind: str
    status: str
    span: Span
    target: str | None = None
    target_uri: str | None = None
    anchor: str | None = None
    scope: str = "document"

    def to_dict(self) -> dict[str, Any]:
        return {
            "spec": self.spec,
            "kind": self.kind,
            "status": self.status,
            "span": self.span.to_dict(),
            "target": self.target,
            "targetUri": self.target_uri,
            "anchor": self.anchor,
            "scope": self.scope,
        }


@dataclass
class Module:
    uri: str
    format: str
    doc: DocIR
    symbols: list[Symbol]
    references: list[Reference]
    diagnostics: list[Diagnostic]
    hash: str

    @property
    def edits(self) -> list[NormalizationEdit]:
        return self.doc.edits

    def to_dict(self) -> dict[str, Any]:
        return {
            "uri": self.uri,
            "format": self.format,
            "hash": self.hash,
            "doc": self.doc.to_dict(),
            "symbols": [symbol.to_dict() for symbol in self.symbols],
            "references": [reference.to_dict() for reference in self.references],
            "diagnostics": [diagnostic.to_dict() for diagnostic in self.diagnostics],
        }


@dataclass
class Edge:
    """项目链接边；source 与 target 都是文档 URI。"""

    source: str
    target: str
    kind: str
    span: Span
    target_symbol: str | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "source": self.source,
            "target": self.target,
            "kind": self.kind,
            "span": self.span.to_dict(),
            "targetSymbol": self.target_symbol,
        }


@dataclass
class ExpandedBlock:
    block: Block
    origin_uri: str
    include_site: Span | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "block",
            "block": self.block.to_dict(),
            "originUri": self.origin_uri,
            "includeSite": self.include_site.to_dict() if self.include_site is not None else None,
        }


@dataclass
class ExpandedSection:
    id: str
    heading: list[Inline]
    origin_uri: str
    span: Span
    content: list[Any] = field(default_factory=list)
    include_site: Span | None = None

    def to_dict(self) -> dict[str, Any]:
        return {
            "kind": "section",
            "id": self.id,
            "heading": [inline.to_dict() for inline in self.heading],
            "originUri": self.origin_uri,
            "span": self.span.to_dict(),
            "includeSite": self.include_site.to_dict() if self.include_site is not None else None,
            "content": [_jsonable(item) for item in self.content],
        }


@dataclass
class ExpandedDocument:
    doc_id: str
    source_uri: str
    title: str
    content: list[Any] = field(default_factory=list)

    def to_dict(self) -> dict[str, Any]:
        return {
            "docId": self.doc_id,
            "sourceUri": self.source_uri,
            "title": self.title,
            "content": [_jsonable(item) for item in self.content],
        }


@dataclass
class LinkedDocSet:
    """链接后的项目模型。"""

    documents: list[Module]
    symbols: list[Symbol]
    edges: list[Edge]
    orphans: list[str]
    expanded: dict[str, ExpandedDocument]
    diagnostics: list[Diagnostic]

    def reading_edges(self) -> list[Edge]:
        return [edge for edge in self.edges if edge.kind in ("navigates", "mentions")]

    def dependency_edges(self) -> list[Edge]:
        return [edge for edge in self.edges if edge.kind in ("basis", "derives", "supersedes")]

    def include_edges(self) -> list[Edge]:
        return [edge for edge in self.edges if edge.kind == "includes"]

    def to_dict(self) -> dict[str, Any]:
        return {
            "symbols": [symbol.to_dict() for symbol in self.symbols],
            "edges": [edge.to_dict() for edge in self.edges],
            "orphans": list(self.orphans),
        }

@dataclass
class NormalizeResult:
    """规整输出：规范文档树、引用候选与本地诊断。"""

    doc: DocIR
    references: list[Reference] = field(default_factory=list)
    diagnostics: list[Diagnostic] = field(default_factory=list)
