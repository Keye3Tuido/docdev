from __future__ import annotations

from docdev.adapters.driver import run_check
from docdev.ir.model import ExpandedBlock, ExpandedSection


def module(result, uri):
    return next(item for item in result.modules if item.uri == uri)


def test_forward_and_cross_document_anchor_resolution(tmp_path, write_file):
    write_file("a.md", "# A\n\n[b](b.md#target) [doc](b.md)\n")
    write_file("b.md", "# B\n\n## Target {#target}\n")

    result = run_check(tmp_path)

    assert result.summary["errors"] == 0
    a = module(result, "a.md")
    assert [
        (item.spec, item.status, item.target, item.target_uri, item.anchor)
        for item in a.references
    ] == [
        ("b.md#target", "resolved", "b.md#target", "b.md", "target"),
        ("b.md", "resolved", "b.md", "b.md", None),
    ]
    assert [(edge.source, edge.target, edge.kind) for edge in result.project.edges] == [
        ("a.md", "b.md", "navigates"),
        ("a.md", "b.md", "navigates"),
    ]
    assert result.project.orphans == []
    assert result.summary["edges"] == 2


def test_relative_paths_resolve_from_source_directory(tmp_path, write_file):
    write_file("guide/index.md", "# Index\n\n[deep](../docs/b.md#sec)\n")
    write_file("docs/b.md", "# B\n\n## Sec {#sec}\n")

    result = run_check(tmp_path)

    assert result.summary["errors"] == 0
    reference = module(result, "guide/index.md").references[0]
    assert (reference.status, reference.target, reference.target_uri, reference.anchor) == (
        "resolved",
        "docs/b.md#sec",
        "docs/b.md",
        "sec",
    )
    assert [(edge.source, edge.target) for edge in result.project.edges] == [
        ("guide/index.md", "docs/b.md")
    ]


def test_missing_document_and_anchor_errors(tmp_path, write_file):
    write_file("a.md", "# A\n\n[x](missing.md) [y](b.md#nope)\n")
    write_file("b.md", "# B\n")

    result = run_check(tmp_path)

    errors = [item for item in result.diagnostics if item.severity == "error"]
    assert [item.code for item in errors] == ["REF002", "REF003"]
    assert all(item.uri == "a.md" and item.line == 3 for item in errors)
    assert [item.status for item in module(result, "a.md").references] == [
        "unresolved",
        "unresolved",
    ]


def test_include_missing_anchor_is_error(tmp_path, write_file):
    write_file("a.md", "# A\n\n![[b.md#nope]]\n")
    write_file("b.md", "# B\n")

    result = run_check(tmp_path)

    errors = [item for item in result.diagnostics if item.severity == "error"]
    assert [item.code for item in errors] == ["REF003"]
    assert module(result, "a.md").references[0].kind == "includes"


def test_external_and_local_links_create_no_edges(tmp_path, write_file):
    write_file("a.md", "# A\n\n[ext](https://example.com/x) [local](#a)\n")

    result = run_check(tmp_path)

    assert result.summary["errors"] == 0
    references = module(result, "a.md").references
    assert [(item.status, item.target_uri) for item in references] == [
        ("external", None),
        ("resolved", "a.md"),
    ]
    assert result.project.edges == []
    assert result.project.orphans == []


def test_reading_and_dependency_edges_by_role(tmp_path, write_file):
    write_file(
        "a.md",
        "# A\n\n[n](b.md) [basis](b.md){role=basis} [der](b.md){role=derives} "
        "[sup](b.md){role=supersedes}\n",
    )
    write_file("b.md", "# B\n")

    project = run_check(tmp_path).project

    assert [edge.kind for edge in project.edges] == [
        "navigates",
        "basis",
        "derives",
        "supersedes",
    ]
    assert [edge.kind for edge in project.reading_edges()] == ["navigates"]
    assert [edge.kind for edge in project.dependency_edges()] == [
        "basis",
        "derives",
        "supersedes",
    ]
    assert project.include_edges() == []


def test_duplicate_document_ids_and_ambiguous_reference(tmp_path, write_file):
    write_file("a.md", "---\nid: shared\n---\n# A\n")
    write_file("b.md", "---\nid: shared\n---\n# B\n")
    write_file("c.md", "# C\n\n[x](shared)\n")

    result = run_check(tmp_path)
    errors = [item for item in result.diagnostics if item.severity == "error"]

    assert [item.code for item in errors] == ["ID002", "REF004"]
    assert module(result, "c.md").references[0].status == "unresolved"


def test_alias_conflicts_with_document_identifier(tmp_path, write_file):
    write_file("a.md", "---\nid: main\n---\n# A\n")
    write_file("b.md", "---\naliases: [main]\n---\n# B\n")

    result = run_check(tmp_path)
    errors = [item.code for item in result.diagnostics if item.severity == "error"]

    assert errors.count("ID003") == 1


def test_symbol_aliases_and_document_id_targets(tmp_path, write_file):
    write_file("a.md", "---\nid: main\naliases: [alt]\n---\n# A\n\n## Sec\n")
    write_file("b.md", "# B\n\n[one](main) [two](alt) [three](a.md#sec)\n")

    result = run_check(tmp_path)

    assert result.summary["errors"] == 0
    a = module(result, "a.md")
    assert (a.symbols[0].id, a.symbols[0].aliases) == ("main", ["alt", "a.md"])
    assert [
        (item.target, item.status, item.anchor)
        for item in module(result, "b.md").references
    ] == [
        ("main", "resolved", None),
        ("main", "resolved", None),
        ("main#sec", "resolved", "sec"),
    ]
    assert [symbol.id for symbol in result.project.symbols].count("main") == 1


def test_include_resolution_and_expansion(tmp_path, write_file):
    write_file("a.md", "# A\n\n![[b.md#part]]\n")
    write_file("b.md", "# B\n\n## Part {#part}\n\n包含内容 [back](a.md)\n")

    result = run_check(tmp_path)

    assert result.summary["errors"] == 0
    include = [
        item for item in module(result, "a.md").references if item.kind == "includes"
    ][0]
    assert (include.status, include.target, include.target_uri, include.anchor) == (
        "resolved",
        "b.md#part",
        "b.md",
        "part",
    )
    assert [edge.kind for edge in result.project.include_edges()] == ["includes"]
    assert result.project.orphans == []
    root = result.project.expanded["a.md"].content[0]
    assert isinstance(root, ExpandedSection) and root.id == "a"
    inserted = root.content[0]
    assert isinstance(inserted, ExpandedSection) and inserted.id == "part"
    assert inserted.origin_uri == "b.md"
    assert inserted.include_site == include.span
    body = inserted.content[0]
    assert isinstance(body, ExpandedBlock) and body.block.kind == "paragraph"
    assert body.origin_uri == "b.md" and body.include_site == include.span


def test_nested_include_expansion_keeps_distinct_sites(tmp_path, write_file):
    write_file("a.md", "# A\n\n![[b.md#outer]]\n")
    write_file("b.md", "# B\n\n## Outer {#outer}\n\n![[c.md#inner]]\n")
    write_file("c.md", "# C\n\n## Inner {#inner}\n\nDeep\n")

    result = run_check(tmp_path)

    assert result.summary["errors"] == 0
    a_site = [
        item for item in module(result, "a.md").references if item.kind == "includes"
    ][0].span
    b_site = [
        item for item in module(result, "b.md").references if item.kind == "includes"
    ][0].span
    root = result.project.expanded["a.md"].content[0]
    outer = root.content[0]
    assert isinstance(outer, ExpandedSection) and outer.id == "outer"
    assert outer.include_site == a_site
    inner = outer.content[0]
    assert isinstance(inner, ExpandedSection) and inner.id == "inner"
    assert inner.include_site == b_site
    deep = inner.content[0]
    assert isinstance(deep, ExpandedBlock) and deep.block.kind == "paragraph"
    assert deep.origin_uri == "c.md" and deep.include_site == b_site


def test_whole_document_include_does_not_duplicate_symbols(tmp_path, write_file):
    write_file("a.md", "# A\n\n![[b.md]]\n\n![[b.md]]\n")
    write_file("b.md", "# B\n\nText\n")

    result = run_check(tmp_path)

    assert result.summary["errors"] == 0
    root = result.project.expanded["a.md"].content[0]
    included = [
        item for item in root.content if isinstance(item, ExpandedSection)
    ]
    assert [item.id for item in included] == ["b", "b"]
    assert all(item.origin_uri == "b.md" for item in included)
    assert len(result.project.symbols) == len(module(result, "a.md").symbols) + len(
        module(result, "b.md").symbols
    )
    assert len(result.project.include_edges()) == 2


def test_include_cycles_are_reported_and_expansion_terminates(tmp_path, write_file):
    write_file("a.md", "# A\n\n![[b.md]]\n")
    write_file("b.md", "# B\n\n![[a.md]]\n")

    result = run_check(tmp_path)
    errors = [item for item in result.diagnostics if item.severity == "error"]

    assert [item.code for item in errors] == ["INC001"]
    assert "a.md" in errors[0].message and "b.md" in errors[0].message
    assert set(result.project.expanded) == {"a.md", "b.md"}
    root = result.project.expanded["a.md"].content[0]
    b_section = root.content[0]
    assert isinstance(b_section, ExpandedSection)
    leftover = b_section.content[0]
    assert isinstance(leftover, ExpandedBlock) and leftover.block.kind == "include"


def test_self_include_is_a_cycle(tmp_path, write_file):
    write_file("a.md", "# A\n\n![[a.md]]\n")

    result = run_check(tmp_path)
    errors = [item for item in result.diagnostics if item.severity == "error"]

    assert [item.code for item in errors] == ["INC001"]


def test_orphans_and_notes(tmp_path, write_file):
    write_file("a.md", "# A\n")
    write_file("b.md", "# B\n")

    result = run_check(tmp_path)

    assert result.project.orphans == ["a.md", "b.md"]
    notes = [item for item in result.diagnostics if item.severity == "note"]
    assert [(item.code, item.uri) for item in notes] == [
        ("LINK001", "a.md"),
        ("LINK001", "b.md"),
    ]


def test_single_document_project_has_no_orphan_note(tmp_path, write_file):
    write_file("only.md", "# Only\n")

    result = run_check(tmp_path)

    assert result.project.orphans == []
    assert result.diagnostics == []


def test_project_model_is_serialized(tmp_path, write_file):
    write_file("a.md", "# A\n\n[b](b.md)\n")
    write_file("b.md", "# B\n")

    data = run_check(tmp_path).to_dict()

    assert set(data["project"]) == {"symbols", "edges", "orphans"}
    assert data["project"]["edges"][0]["source"] == "a.md"
    assert data["project"]["edges"][0]["target"] == "b.md"
    assert data["project"]["orphans"] == []
    assert any(symbol["id"] == "b.md" for symbol in data["project"]["symbols"])
