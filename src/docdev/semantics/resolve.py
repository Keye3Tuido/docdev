"""本地引用解析：当前只解析文档内锚点。"""

from __future__ import annotations

from urllib.parse import unquote

from ..ir.model import Diagnostic, DocIR, Reference, Section


def _anchors(sections: list[Section]):
    for section in sections:
        yield section.id
        yield from _anchors(section.sections)


def resolve_local_references(doc: DocIR, references: list[Reference]) -> list[Diagnostic]:
    anchors = set(_anchors(doc.sections))
    diagnostics: list[Diagnostic] = []
    for reference in references:
        if reference.status != "candidate":
            continue
        anchor = unquote(reference.spec[1:]) if reference.spec.startswith("#") else ""
        reference.anchor = anchor or None
        if anchor and anchor in anchors:
            reference.status = "resolved"
            reference.target = f"{doc.id}#{anchor}"
            reference.target_uri = doc.source_uri
            continue
        reference.status = "unresolved"
        diagnostics.append(
            Diagnostic.at(
                reference.span,
                "REF001",
                "error",
                f"本地锚点无法解析: #{anchor}",
            )
        )
    return diagnostics
