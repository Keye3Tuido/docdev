from __future__ import annotations

import hashlib

from docdev.frontends.markdown import MarkdownFrontend
from docdev.ir.model import ExpandedSection, Module, SourceFile
from docdev.linker.expand import expand_project
from docdev.linker.linker import link_project
from docdev.normalize.rules import normalize
from docdev.semantics.resolve import resolve_local_references
from docdev.semantics.symbols import build_symbols


def compile_module(text: str, uri: str) -> Module:
    source = SourceFile(
        uri=uri,
        format="markdown",
        text=text,
        hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
    parsed = MarkdownFrontend().parse(source)
    result = normalize(source, parsed.ast)
    resolve_local_references(result.doc, result.references)
    return Module(
        uri=uri,
        format="markdown",
        doc=result.doc,
        symbols=build_symbols(result.doc),
        references=result.references,
        diagnostics=[],
        hash=source.hash,
    )


def test_link_project_directly_resolves_forward_reference_and_orphans():
    a = compile_module("# A\n\n[b](b.md#sec)\n", "a.md")
    b = compile_module("# B\n\n## Sec {#sec}\n", "b.md")
    lonely = compile_module("# Lonely\n", "lonely.md")

    project = link_project([a, b, lonely])

    assert [item.status for item in a.references] == ["resolved"]
    assert project.orphans == ["lonely.md"]
    assert [(edge.source, edge.target, edge.kind) for edge in project.edges] == [
        ("a.md", "b.md", "navigates")
    ]
    assert any(item.code == "LINK001" for item in project.diagnostics)


def test_expand_project_directly_returns_expanded_documents():
    a = compile_module("# A\n\n![[b.md#part]]\n", "a.md")
    b = compile_module("# B\n\n## Part {#part}\n\nBody\n", "b.md")
    project = link_project([a, b])

    expanded = expand_project(project.documents)

    assert set(expanded) == {"a.md", "b.md"}
    root = expanded["a.md"].content[0]
    assert isinstance(root, ExpandedSection)
    inserted = root.content[0]
    assert isinstance(inserted, ExpandedSection) and inserted.id == "part"
    assert inserted.origin_uri == "b.md"
