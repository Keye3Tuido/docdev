"""从 DocIR 构建符号表。"""

from __future__ import annotations

from ..ir.model import DocIR, Section, Span, Symbol, inline_text


def build_symbols(doc: DocIR) -> list[Symbol]:
    aliases_value = doc.metadata.get("aliases", [])
    raw_aliases = [str(item) for item in aliases_value] if isinstance(aliases_value, list) else []
    aliases: list[str] = []
    for item in raw_aliases:
        if item and item not in aliases:
            aliases.append(item)
    if doc.source_uri != doc.id and doc.source_uri not in aliases:
        aliases.append(doc.source_uri)
    symbols = [
        Symbol(
            id=doc.id,
            kind="document",
            name=doc.title,
            scope="project",
            span=Span(doc.source_uri, 0, 0),
            aliases=aliases,
            status="active",
            module=doc.id,
        )
    ]

    def visit(sections: list[Section]) -> None:
        for section in sections:
            symbols.append(
                Symbol(
                    id=f"{doc.id}#{section.id}",
                    kind="section",
                    name=inline_text(section.heading),
                    scope="document",
                    span=section.span,
                    status="active",
                    module=doc.id,
                )
            )
            visit(section.sections)

    visit(doc.sections)
    return symbols
