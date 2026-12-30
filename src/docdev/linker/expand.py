"""包含展开：把已解析的包含替换为目标内容，并保留来源与包含位置。"""

from __future__ import annotations

from ..ir.model import (
    Block,
    ExpandedBlock,
    ExpandedDocument,
    ExpandedSection,
    Module,
    Reference,
    Section,
    Span,
)


def _include_reference(module: Module, block: Block) -> Reference | None:
    for reference in module.references:
        if (
            reference.kind == "includes"
            and reference.status == "resolved"
            and reference.span == block.span
        ):
            return reference
    return None


def _find_section(sections: list[Section], anchor: str) -> Section | None:
    for section in sections:
        if section.id == anchor:
            return section
        found = _find_section(section.sections, anchor)
        if found is not None:
            return found
    return None


def _expand_section(
    section: Section,
    module: Module,
    by_uri: dict[str, Module],
    include_site: Span | None,
    stack: tuple[str, ...],
) -> ExpandedSection:
    expanded = ExpandedSection(
        id=section.id,
        heading=list(section.heading),
        origin_uri=module.uri,
        span=section.span,
        include_site=include_site,
    )
    for block in section.blocks:
        expanded.content.extend(
            _expand_block(block, module, by_uri, include_site, stack)
        )
    for child in section.sections:
        expanded.content.append(
            _expand_section(child, module, by_uri, include_site, stack)
        )
    return expanded


def _expand_block(
    block: Block,
    module: Module,
    by_uri: dict[str, Module],
    include_site: Span | None,
    stack: tuple[str, ...],
) -> list:
    if block.kind != "include":
        return [
            ExpandedBlock(block=block, origin_uri=module.uri, include_site=include_site)
        ]
    reference = _include_reference(module, block)
    target_uri = reference.target_uri if reference is not None else None
    target = by_uri.get(target_uri) if target_uri else None
    if reference is None or target is None or target.uri in stack:
        return [
            ExpandedBlock(block=block, origin_uri=module.uri, include_site=include_site)
        ]
    new_stack = stack + (target.uri,)
    site = reference.span
    if reference.anchor:
        section = _find_section(target.doc.sections, reference.anchor)
        if section is None:
            return [
                ExpandedBlock(block=block, origin_uri=module.uri, include_site=include_site)
            ]
        return [_expand_section(section, target, by_uri, site, new_stack)]
    items: list = []
    for preamble_block in target.doc.preamble:
        items.extend(
            _expand_block(preamble_block, target, by_uri, site, new_stack)
        )
    for section in target.doc.sections:
        items.append(_expand_section(section, target, by_uri, site, new_stack))
    return items


def expand_project(modules: list[Module]) -> dict[str, ExpandedDocument]:
    """按文档 URI 返回展开后的文档；未解析或成环的包含保留为包含块。"""

    by_uri = {module.uri: module for module in modules}
    expanded: dict[str, ExpandedDocument] = {}
    for module in sorted(modules, key=lambda item: item.uri):
        content: list = []
        stack = (module.uri,)
        for block in module.doc.preamble:
            content.extend(_expand_block(block, module, by_uri, None, stack))
        for section in module.doc.sections:
            content.append(_expand_section(section, module, by_uri, None, stack))
        expanded[module.uri] = ExpandedDocument(
            doc_id=module.doc.id,
            source_uri=module.uri,
            title=module.doc.title,
            content=content,
        )
    return expanded
