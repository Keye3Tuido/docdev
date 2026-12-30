from __future__ import annotations

import hashlib
import json

from docdev.frontends.markdown import MarkdownFrontend
from docdev.ir.model import SourceFile
from docdev.normalize.rules import normalize, slugify
from docdev.semantics.resolve import resolve_local_references
from docdev.semantics.symbols import build_symbols


def compile_text(text: str, uri: str = "doc.md"):
    source = SourceFile(
        uri=uri,
        format="markdown",
        text=text,
        hash=hashlib.sha256(text.encode("utf-8")).hexdigest(),
    )
    parsed = MarkdownFrontend().parse(source)
    result = normalize(source, parsed.ast)
    diagnostics = list(parsed.diagnostics) + list(result.diagnostics)
    diagnostics += resolve_local_references(result.doc, result.references)
    return source, result, diagnostics


def test_title_precedence_and_n001():
    _, metadata_result, _ = compile_text("---\ntitle: 元标题\n---\n# 另一个\n")
    assert (metadata_result.doc.title, metadata_result.doc.title_source) == ("元标题", "metadata")
    assert not [edit for edit in metadata_result.doc.edits if edit.rule == "N001"]

    _, heading_result, _ = compile_text("# 首标题\n", uri="guide/start.md")
    assert (heading_result.doc.title, heading_result.doc.title_source) == ("首标题", "first-h1")
    n001 = [edit for edit in heading_result.doc.edits if edit.rule == "N001"]
    assert [(edit.before, edit.after) for edit in n001] == [("", "首标题")]

    _, filename_result, _ = compile_text("正文\n", uri="guide/install.md")
    assert (filename_result.doc.title, filename_result.doc.title_source) == ("install", "filename")
    n001 = [edit for edit in filename_result.doc.edits if edit.rule == "N001"]
    assert n001[0].after == "install"


def test_heading_depth_clamped_and_recorded():
    _, result, _ = compile_text("# A\n\n### B\n\n## C\n\n#### D\n")
    root = result.doc.sections[0]
    assert (root.id, root.depth, root.source_level) == ("a", 1, 1)
    b = root.sections[0]
    c = root.sections[1]
    assert (b.id, b.depth, b.source_level) == ("b", 2, 3)
    assert (c.id, c.depth, c.source_level) == ("c", 2, 2)
    assert (c.sections[0].depth, c.sections[0].source_level) == (3, 4)
    n002 = [edit for edit in result.doc.edits if edit.rule == "N002"]
    assert [(edit.before, edit.after) for edit in n002] == [("###", "##"), ("####", "###")]


def test_anchor_generation_dedup_and_explicit_priority():
    text = "# A\n\n## 概述\n\n## 概述\n\n## 说明\n\n## 后文 {#说明}\n"
    _, result, _ = compile_text(text)
    root = result.doc.sections[0]
    assert root.id == "a"
    assert [section.id for section in root.sections] == ["概述", "概述-2", "说明-2", "说明"]
    assert [edit.after for edit in result.doc.edits if edit.rule == "N003"] == [
        "a",
        "概述",
        "概述-2",
        "说明-2",
    ]


def test_duplicate_explicit_ids_are_errors():
    _, result, diagnostics = compile_text("## A {#same}\n\n## B {#same}\n")
    assert [section.id for section in result.doc.sections] == ["same", "same"]
    errors = [item for item in diagnostics if item.severity == "error"]
    assert [item.code for item in errors] == ["ID001"]
    assert "same" in errors[0].message


def test_local_anchor_resolution_and_errors():
    text = "# A\n\n## OK\n\n[x](#ok) [y](#missing) [z](other.md#sec)\n"
    _, result, diagnostics = compile_text(text)
    assert [(ref.spec, ref.status) for ref in result.references] == [
        ("#ok", "resolved"),
        ("#missing", "unresolved"),
        ("other.md#sec", "pending"),
    ]
    assert result.references[0].target == "doc.md#ok"
    assert [item.code for item in diagnostics if item.severity == "error"] == ["REF001"]
    error = [item for item in diagnostics if item.code == "REF001"][0]
    assert error.start is not None and error.end is not None
    assert "missing" in error.message


def test_link_target_normalization_n004():
    text = "见[目标](./other.md#a%20b)与[本地](#ok)\n\n## OK\n"
    _, result, _ = compile_text(text, uri="docs/here.md")
    edits = [edit for edit in result.doc.edits if edit.rule == "N004"]
    assert [(edit.before, edit.after) for edit in edits] == [
        ("./other.md#a%20b", "other.md#a b")
    ]
    assert [(ref.spec, ref.status) for ref in result.references] == [
        ("./other.md#a%20b", "pending"),
        ("#ok", "resolved"),
    ]


def test_metadata_order_aliases_and_unknown_keys():
    text = (
        "---\n"
        "zeta: 1\n"
        "title: 标题\n"
        "alpha: 2\n"
        "id: custom\n"
        "aliases: [旧名, legacy]\n"
        "---\n"
        "\n"
        "正文\n"
    )
    _, result, _ = compile_text(text)
    doc = result.doc
    assert doc.id == "custom"
    assert doc.title == "标题"
    assert list(doc.metadata) == ["id", "title", "aliases", "alpha", "zeta"]
    assert doc.metadata["aliases"] == ["旧名", "legacy"]
    assert doc.metadata["alpha"] == "2"
    n005 = [edit for edit in doc.edits if edit.rule == "N005"]
    assert [(edit.before, edit.after) for edit in n005] == [
        ("zeta, title, alpha, id, aliases", "id, title, aliases, alpha, zeta")
    ]


def test_roles_and_include_references():
    text = "# A\n\n[x](a.md){role=basis}\n\n![[b.md#part]]\n"
    _, result, _ = compile_text(text)
    assert [(ref.kind, ref.spec, ref.status) for ref in result.references] == [
        ("basis", "a.md", "pending"),
        ("includes", "b.md#part", "pending"),
    ]
    assert any(block.kind == "include" for block in result.doc.sections[0].blocks)


def test_symbols_are_built_for_document_and_sections():
    text = (
        "---\n"
        "id: guide/intro\n"
        "aliases: [old-intro]\n"
        "title: 指南\n"
        "---\n"
        "\n"
        "# 一级 {#top}\n"
        "\n"
        "## 小节\n"
    )
    _, result, _ = compile_text(text)
    symbols = build_symbols(result.doc)
    assert [symbol.id for symbol in symbols] == [
        "guide/intro",
        "guide/intro#top",
        "guide/intro#小节",
    ]
    assert [symbol.kind for symbol in symbols] == ["document", "section", "section"]
    assert symbols[0].aliases == ["old-intro", "doc.md"]
    assert symbols[1].name == "一级"
    assert symbols[2].module == "guide/intro"


def test_document_id_defaults_to_relative_uri():
    _, result, _ = compile_text("# A\n", uri="docs/guide.md")
    assert result.doc.id == "docs/guide.md"


def test_slugify_is_unicode_friendly():
    assert slugify("Hello, World!") == "hello-world"
    assert slugify("1. 定位") == "1-定位"
    assert slugify("C++ & Rust") == "c-rust"
    assert slugify("  --  ") == ""
    assert slugify("概述") == "概述"


def test_normalization_is_deterministic():
    text = (
        "# A\n\n## 一\n\n### 跳\n\n[x](#一) [y](./b.md#s)\n\n"
        "![[c.md#z]]\n\n:::note\nraw\n:::\n"
    )
    _, first, first_diagnostics = compile_text(text)
    _, second, second_diagnostics = compile_text(text)
    assert json.dumps(first.doc.to_dict(), ensure_ascii=False) == json.dumps(
        second.doc.to_dict(), ensure_ascii=False
    )
    assert [ref.to_dict() for ref in first.references] == [
        ref.to_dict() for ref in second.references
    ]
    assert [item.to_dict() for item in first_diagnostics] == [
        item.to_dict() for item in second_diagnostics
    ]
