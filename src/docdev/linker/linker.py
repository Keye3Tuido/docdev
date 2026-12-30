"""项目链接：全局符号索引、跨文档解析、图、孤儿与项目模型。"""

from __future__ import annotations

import posixpath
import unicodedata
from urllib.parse import unquote

from ..ir.model import (
    Diagnostic,
    Edge,
    LinkedDocSet,
    Module,
    Reference,
    Section,
    Span,
)
from .expand import expand_project


def _section_anchors(sections: list[Section]) -> set[str]:
    anchors: set[str] = set()
    pending = list(sections)
    while pending:
        section = pending.pop()
        anchors.add(section.id)
        pending.extend(section.sections)
    return anchors


def _document_keys(module: Module) -> list[str]:
    keys: list[str] = []
    aliases_value = module.doc.metadata.get("aliases", [])
    aliases = aliases_value if isinstance(aliases_value, list) else []
    for key in [module.doc.id, module.uri, *aliases]:
        text = str(key)
        if text and text not in keys:
            keys.append(text)
    return keys


def _key_owners(modules: list[Module]) -> dict[str, list[Module]]:
    owners: dict[str, list[Module]] = {}
    for module in modules:
        for key in _document_keys(module):
            owners.setdefault(key, []).append(module)
    return owners


def _conflict_diagnostics(
    modules: list[Module], owners: dict[str, list[Module]]
) -> list[Diagnostic]:
    diagnostics: list[Diagnostic] = []
    for key in sorted(owners):
        holders = owners[key]
        if len(holders) <= 1:
            continue
        primary_count = sum(1 for module in holders if module.doc.id == key)
        code = "ID002" if primary_count >= 2 else "ID003"
        message = (
            f"项目内文档标识重复: {key}"
            if code == "ID002"
            else f"文档标识或别名冲突: {key}"
        )
        first = holders[0]
        diagnostics.append(
            Diagnostic.at(
                Span(first.uri, 0, 0),
                code,
                "error",
                message,
                related=[Span(module.uri, 0, 0) for module in holders[1:]],
            )
        )
    return diagnostics


def _resolve_document(
    module: Module, path: str, owners: dict[str, list[Module]]
) -> list[Module]:
    decoded = unquote(path).replace("\\", "/")
    candidates: list[str] = []
    if decoded.startswith("/"):
        candidates.append(posixpath.normpath(decoded.lstrip("/")))
    else:
        base = posixpath.dirname(module.uri)
        relative = (
            posixpath.normpath(posixpath.join(base, decoded))
            if base
            else posixpath.normpath(decoded)
        )
        candidates.append(relative)
        candidates.append(posixpath.normpath(decoded))
    for candidate in candidates:
        found = owners.get(unicodedata.normalize("NFC", candidate))
        if found:
            return found
    return []


def _resolve_resource(
    module: Module, path: str, resource_files: set[str]
) -> str | None:
    if not resource_files:
        return None
    decoded = unquote(path).replace("\\", "/")
    candidates: list[str] = []
    if decoded.startswith("/"):
        candidates.append(posixpath.normpath(decoded.lstrip("/")))
    else:
        base = posixpath.dirname(module.uri)
        relative = (
            posixpath.normpath(posixpath.join(base, decoded))
            if base
            else posixpath.normpath(decoded)
        )
        candidates.append(relative)
        candidates.append(posixpath.normpath(decoded))
    for candidate in candidates:
        if not candidate or candidate in (".", "..") or candidate.startswith("../"):
            continue
        normalized = unicodedata.normalize("NFC", candidate)
        if normalized in resource_files:
            return normalized
    return None


def _resolve_cross_document(
    module: Module,
    reference: Reference,
    owners: dict[str, list[Module]],
    resource_files: set[str],
    diagnostics: list[Diagnostic],
) -> None:
    path, separator, anchor_raw = reference.spec.partition("#")
    anchor = unquote(anchor_raw) if separator and anchor_raw else None
    if reference.kind == "image":
        resource = _resolve_resource(module, path, resource_files)
        if resource is None:
            reference.status = "unresolved"
            reference.anchor = anchor
            diagnostics.append(
                Diagnostic.at(
                    reference.span,
                    "RES001",
                    "error",
                    f"图片资源不存在: {path}",
                )
            )
            return
        reference.status = "resource"
        reference.target_uri = resource
        reference.anchor = anchor
        return
    found = _resolve_document(module, path, owners)
    if not found:
        resource = _resolve_resource(module, path, resource_files)
        if resource is not None:
            reference.status = "resource"
            reference.target_uri = resource
            reference.anchor = anchor
            return
        reference.status = "unresolved"
        diagnostics.append(
            Diagnostic.at(
                reference.span,
                "REF002",
                "error",
                f"跨文档链接目标不存在: {path}",
            )
        )
        return
    if len(found) > 1:
        reference.status = "unresolved"
        diagnostics.append(
            Diagnostic.at(
                reference.span,
                "REF004",
                "error",
                f"跨文档链接目标不唯一: {path}",
                related=[Span(item.uri, 0, 0) for item in found],
            )
        )
        return
    target = found[0]
    if anchor:
        anchors = _section_anchors(target.doc.sections)
        if anchor not in anchors:
            reference.status = "unresolved"
            reference.anchor = anchor
            diagnostics.append(
                Diagnostic.at(
                    reference.span,
                    "REF003",
                    "error",
                    f"目标文档中不存在锚点: {target.uri}#{anchor}",
                )
            )
            return
        reference.status = "resolved"
        reference.target = f"{target.doc.id}#{anchor}"
        reference.target_uri = target.uri
        reference.anchor = anchor
        return
    reference.status = "resolved"
    reference.target = target.doc.id
    reference.target_uri = target.uri
    reference.anchor = None


def _include_graph(modules: list[Module]) -> dict[str, list[tuple[str, Reference]]]:
    graph: dict[str, list[tuple[str, Reference]]] = {}
    for module in modules:
        for reference in module.references:
            if (
                reference.kind == "includes"
                and reference.status == "resolved"
                and reference.target_uri
            ):
                graph.setdefault(module.uri, []).append(
                    (reference.target_uri, reference)
                )
    return graph


def _include_cycle_diagnostics(modules: list[Module]) -> list[Diagnostic]:
    graph = _include_graph(modules)
    ids = {module.uri: module.doc.id for module in modules}
    state: dict[str, int] = {}
    stack: list[str] = []
    reported: set[tuple[str, int]] = set()
    diagnostics: list[Diagnostic] = []

    def visit(uri: str) -> None:
        state[uri] = 1
        stack.append(uri)
        for target_uri, reference in graph.get(uri, []):
            target_state = state.get(target_uri, 0)
            if target_state == 0:
                visit(target_uri)
            elif target_state == 1:
                start = stack.index(target_uri)
                cycle = stack[start:] + [target_uri]
                key = (uri, reference.span.start)
                if key not in reported:
                    reported.add(key)
                    names = " -> ".join(ids.get(name, name) for name in cycle)
                    diagnostics.append(
                        Diagnostic.at(
                            reference.span,
                            "INC001",
                            "error",
                            f"包含图成环: {names}",
                        )
                    )
        stack.pop()
        state[uri] = 2

    for module in modules:
        if state.get(module.uri, 0) == 0:
            visit(module.uri)
    return diagnostics


def _build_edges(modules: list[Module]) -> list[Edge]:
    edges: list[Edge] = []
    for module in modules:
        for reference in module.references:
            if (
                reference.status == "resolved"
                and reference.target_uri is not None
                and reference.target_uri != module.uri
            ):
                edges.append(
                    Edge(
                        source=module.uri,
                        target=reference.target_uri,
                        kind=reference.kind,
                        span=reference.span,
                        target_symbol=reference.target,
                    )
                )
    edges.sort(
        key=lambda edge: (
            edge.source,
            edge.span.start,
            edge.span.end,
            edge.target,
            edge.kind,
            edge.target_symbol or "",
        )
    )
    return edges


def _find_orphans(modules: list[Module], edges: list[Edge]) -> list[str]:
    if len(modules) <= 1:
        return []
    connected: set[str] = set()
    for edge in edges:
        connected.add(edge.source)
        connected.add(edge.target)
    return sorted(module.uri for module in modules if module.uri not in connected)


def link_project(
    modules: list[Module], resource_files: set[str] | None = None
) -> LinkedDocSet:
    """解析跨文档引用、资源引用并构建项目模型。"""

    ordered = sorted(modules, key=lambda module: module.uri)
    owners = _key_owners(ordered)
    resources = resource_files or set()
    diagnostics = _conflict_diagnostics(ordered, owners)
    for module in ordered:
        for reference in module.references:
            if reference.status == "pending":
                _resolve_cross_document(
                    module, reference, owners, resources, diagnostics
                )
    diagnostics.extend(_include_cycle_diagnostics(ordered))
    edges = _build_edges(ordered)
    orphans = _find_orphans(ordered, edges)
    for uri in orphans:
        diagnostics.append(
            Diagnostic.at(
                Span(uri, 0, 0),
                "LINK001",
                "note",
                "文档没有任何跨文档链接",
            )
        )
    diagnostics.sort(
        key=lambda item: (
            item.uri or "",
            item.start if item.start is not None else -1,
            item.code,
            item.message,
        )
    )
    symbols = [symbol for module in ordered for symbol in module.symbols]
    expanded = expand_project(ordered)
    return LinkedDocSet(
        documents=ordered,
        symbols=symbols,
        edges=edges,
        orphans=orphans,
        expanded=expanded,
        diagnostics=diagnostics,
    )
