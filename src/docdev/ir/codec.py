"""DocIR 与编译单元的 JSON 编解码。"""

from __future__ import annotations

from typing import Any

from .model import (
    Block,
    Diagnostic,
    DocIR,
    Inline,
    Module,
    NormalizationEdit,
    Reference,
    Section,
    Span,
    Symbol,
)


def span_from_dict(data: dict[str, Any] | None) -> Span | None:
    if data is None:
        return None
    return Span(uri=str(data["uri"]), start=int(data["start"]), end=int(data["end"]))


def _span(data: dict[str, Any]) -> Span:
    result = span_from_dict(data)
    if result is None:
        raise ValueError("Span 不能为空")
    return result


def inline_from_dict(data: dict[str, Any]) -> Inline:
    return Inline(
        kind=str(data["kind"]),
        text=str(data.get("text", "")),
        target=data.get("target"),
        role=data.get("role"),
        span=span_from_dict(data.get("span")),
    )


def block_from_dict(data: dict[str, Any]) -> Block:
    return Block(
        kind=str(data["kind"]),
        span=_span(data["span"]),
        inlines=[inline_from_dict(item) for item in data.get("inlines", [])],
        attrs=dict(data.get("attrs", {})),
    )


def section_from_dict(data: dict[str, Any]) -> Section:
    return Section(
        id=str(data["id"]),
        heading=[inline_from_dict(item) for item in data.get("heading", [])],
        source_level=int(data["sourceLevel"]),
        depth=int(data["depth"]),
        span=_span(data["span"]),
        blocks=[block_from_dict(item) for item in data.get("blocks", [])],
        sections=[section_from_dict(item) for item in data.get("sections", [])],
    )


def docir_from_dict(data: dict[str, Any]) -> DocIR:
    return DocIR(
        schema_version=str(data["schemaVersion"]),
        id=str(data["id"]),
        title=str(data["title"]),
        title_source=str(data["titleSource"]),
        metadata=dict(data.get("metadata", {})),
        preamble=[block_from_dict(item) for item in data.get("preamble", [])],
        sections=[section_from_dict(item) for item in data.get("sections", [])],
        edits=[
            NormalizationEdit(
                rule=str(item["rule"]),
                span=_span(item["span"]),
                before=str(item["before"]),
                after=str(item["after"]),
            )
            for item in data.get("edits", [])
        ],
        source_uri=str(data["source"]["uri"]),
        source_hash=str(data["source"]["hash"]),
    )


def symbol_from_dict(data: dict[str, Any]) -> Symbol:
    return Symbol(
        id=str(data["id"]),
        kind=str(data["kind"]),
        name=str(data["name"]),
        scope=str(data["scope"]),
        span=_span(data["span"]),
        aliases=[str(item) for item in data.get("aliases", [])],
        status=str(data.get("status", "active")),
        module=str(data.get("module", "")),
    )


def reference_from_dict(data: dict[str, Any]) -> Reference:
    return Reference(
        spec=str(data["spec"]),
        kind=str(data["kind"]),
        status=str(data["status"]),
        span=_span(data["span"]),
        target=data.get("target"),
        target_uri=data.get("targetUri"),
        anchor=data.get("anchor"),
        scope=str(data.get("scope", "document")),
    )


def diagnostic_from_dict(data: dict[str, Any]) -> Diagnostic:
    return Diagnostic(
        code=str(data["code"]),
        severity=str(data["severity"]),
        message=str(data["message"]),
        uri=data.get("uri"),
        start=data.get("start"),
        end=data.get("end"),
        line=data.get("line"),
        col=data.get("col"),
        related=[span for span in (span_from_dict(item) for item in data.get("related", [])) if span is not None],
    )


def module_from_dict(data: dict[str, Any]) -> Module:
    """从 Module.to_dict() 的 JSON 还原可链接的编译单元。"""

    return Module(
        uri=str(data["uri"]),
        format=str(data["format"]),
        doc=docir_from_dict(data["doc"]),
        symbols=[symbol_from_dict(item) for item in data.get("symbols", [])],
        references=[reference_from_dict(item) for item in data.get("references", [])],
        diagnostics=[diagnostic_from_dict(item) for item in data.get("diagnostics", [])],
        hash=str(data["hash"]),
    )

