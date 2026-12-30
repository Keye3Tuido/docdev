from __future__ import annotations

import json
from pathlib import Path

import pytest

from docdev.adapters.config import DiscoveryConfig
from docdev.adapters.discovery import (
    discover,
    discover_all_files,
    format_for_path,
)
from docdev.adapters.driver import run_build, run_check
from docdev.frontends.data_json import parse_json
from docdev.frontends.data_yaml import parse_yaml
from docdev.frontends.plaintext import parse_text
from docdev.ir.model import SourceFile


def source(text: str, uri: str = "data.json", fmt: str = "json") -> SourceFile:
    return SourceFile(uri=uri, format=fmt, text=text, hash="h")


def read_site(result) -> dict:
    root = result.artifact_path
    files = {}
    for path in sorted(root.rglob("*")):
        if not path.is_file():
            continue
        relative = path.relative_to(root).as_posix()
        data = path.read_bytes()
        files[relative] = data if relative.startswith("resources/") else data.decode("utf-8")
    return files


def test_discovery_supports_structured_and_text_formats(tmp_path, write_file):
    write_file("README.md", "# Root\n")
    write_file("data.json", "{}")
    write_file("config.yml", "a: 1\n")
    write_file("other.yaml", "b: 2\n")
    write_file("notes.txt", "plain text\n")
    write_file("picture.png", "binary")

    found = discover(tmp_path, None, DiscoveryConfig())

    assert [(item.uri, item.format) for item in found] == [
        ("README.md", "markdown"),
        ("config.yml", "yaml"),
        ("data.json", "json"),
        ("notes.txt", "text"),
        ("other.yaml", "yaml"),
    ]
    assert format_for_path(Path("x.txt")) == "text"
    assert "picture.png" in discover_all_files(tmp_path)


def test_json_frontend_preserves_order_duplicates_and_scalar_text():
    text = '{"b": 1.00, "a": [true, null, "x"], "b": 2}'
    result = parse_json(source(text))

    node = result.ast.nodes[0]
    tree = node.attrs["tree"]
    entries = tree["entries"]
    assert node.kind == "data"
    assert [entry["key"]["value"] for entry in entries] == ["b", "a", "b"]
    assert (entries[0]["value"]["type"], entries[0]["value"]["value"]) == (
        "number",
        "1.00",
    )
    array = entries[1]["value"]
    assert [item["type"] for item in array["items"]] == [
        "boolean",
        "null",
        "string",
    ]
    assert [item["value"] for item in array["items"]] == ["true", "null", "x"]
    assert entries[2]["value"]["value"] == "2"
    assert node.attrs["raw"] == text
    assert node.raw == text
    assert [(item.code, item.severity) for item in result.diagnostics] == [
        ("DATA003", "warning")
    ]

    bad = parse_json(source('{"a": [1, 2,}', "bad.json"))
    assert bad.ast.nodes[0].kind == "raw"
    assert bad.ast.nodes[0].raw == '{"a": [1, 2,}'
    assert [(item.code, item.severity) for item in bad.diagnostics] == [
        ("DATA001", "warning")
    ]


def test_yaml_frontend_preserves_types_order_and_multidoc():
    text = 'b: 1.00\na:\n  - true\n  - null\n  - "123"\n'
    result = parse_yaml(source(text, "config.yml", "yaml"))

    tree = result.ast.nodes[0].attrs["tree"]
    assert [entry["key"]["value"] for entry in tree["entries"]] == ["b", "a"]
    b_value = tree["entries"][0]["value"]
    assert (b_value["type"], b_value["value"]) == ("float", "1.00")
    items = tree["entries"][1]["value"]["items"]
    assert [item["type"] for item in items] == ["boolean", "null", "string"]
    assert [item["value"] for item in items] == ["true", "null", "123"]

    multi = parse_yaml(source("---\na: 1\n---\nb: 2\n", "multi.yaml", "yaml"))
    multi_tree = multi.ast.nodes[0].attrs["tree"]
    assert multi_tree["kind"] == "documents"
    assert len(multi_tree["items"]) == 2

    bad = parse_yaml(source("a: [1, 2", "bad.yml", "yaml"))
    assert bad.ast.nodes[0].kind == "raw"
    assert [(item.code, item.severity) for item in bad.diagnostics] == [
        ("DATA002", "warning")
    ]


def test_text_frontend_preserves_content():
    text = "任意可读文本\\n第二行\\n"
    result = parse_text(source(text, "notes.txt", "text"))
    node = result.ast.nodes[0]
    assert node.kind == "text"
    assert node.attrs["text"] == text
    assert node.raw == text
    assert result.diagnostics == []


def test_build_compiles_json_yaml_and_text_pages(tmp_path, write_file):
    write_file(
        "README.md",
        "# Index\n\nSee [data](data.json), [config](config.yml), [notes](notes.txt).\n",
    )
    write_file("data.json", '{"name": "DocDev", "count": 2, "items": [true, null]}')
    write_file("config.yml", "title: Demo\nenabled: true\n")
    write_file("notes.txt", "plain line one\nplain line two\n")

    result = run_build(tmp_path)

    assert result.check.summary["errors"] == 0
    files = read_site(result)
    for name in (
        "pages/data.html",
        "pages/config.html",
        "pages/notes.html",
        "pages/README.html",
    ):
        assert name in files
    readme = files["pages/README.html"]
    assert 'href="data.html"' in readme
    assert 'href="config.html"' in readme
    assert 'href="notes.html"' in readme
    data_page = files["pages/data.html"]
    assert 'class="data-view"' in data_page
    assert "data-key" in data_page and "DocDev" in data_page
    assert "查看原文" in data_page
    config_page = files["pages/config.html"]
    assert "Demo" in config_page and "boolean" in config_page
    notes_page = files["pages/notes.html"]
    assert 'class="text-block"' in notes_page
    assert "plain line two" in notes_page
    manifest = json.loads(files["site.json"])
    assert {doc["path"] for doc in manifest["documents"]} >= {
        "pages/data.html",
        "pages/config.html",
        "pages/notes.html",
    }
    entries = json.loads(
        files["assets/search-index.js"][
            files["assets/search-index.js"].index("[") : files["assets/search-index.js"].rindex(";")
        ]
    )
    assert any(
        entry["page"] == "pages/data.html" and "DocDev" in entry["text"]
        for entry in entries
    )
    assert any(
        entry["page"] == "pages/notes.html" and "plain line two" in entry["text"]
        for entry in entries
    )


def test_invalid_json_and_yaml_compile_as_raw_with_warnings(tmp_path, write_file):
    write_file(
        "README.md",
        "# Index\n\n[json](badjson.json) [yaml](badyaml.yml)\n",
    )
    write_file("badjson.json", '{"a": [1, 2,}')
    write_file("badyaml.yml", "a: [1, 2\n")

    result = run_build(tmp_path)

    assert result.check.summary["errors"] == 0
    assert result.check.summary["warnings"] == 2
    assert sorted(
        item.code for item in result.check.diagnostics if item.severity == "warning"
    ) == ["DATA001", "DATA002"]
    files = read_site(result)
    for name in ("pages/badjson.html", "pages/badyaml.html"):
        assert name in files
        assert 'class="raw"' in files[name]


def test_resource_images_and_links_are_copied_and_rewritten(tmp_path, write_file):
    write_file(
        "README.md",
        "# Home\n\n![logo](assets/logo.png)\n\n[manual](files/manual.pdf)\n\n"
        "- ![icon](assets/icon.png)\n",
    )
    (tmp_path / "assets").mkdir()
    (tmp_path / "files").mkdir()
    logo = b"\x89PNG\r\n\x1a\nLOGO"
    icon = b"\x89PNG\r\n\x1a\nICON"
    manual = b"%PDF-1.4 manual"
    (tmp_path / "assets" / "logo.png").write_bytes(logo)
    (tmp_path / "assets" / "icon.png").write_bytes(icon)
    (tmp_path / "files" / "manual.pdf").write_bytes(manual)

    result = run_build(tmp_path)

    assert result.check.summary["errors"] == 0
    files = read_site(result)
    assert files["resources/assets/logo.png"] == logo
    assert files["resources/assets/icon.png"] == icon
    assert files["resources/files/manual.pdf"] == manual
    readme = files["pages/README.html"]
    assert '<img src="../resources/assets/logo.png" alt="logo"' in readme
    assert '<img src="../resources/assets/icon.png" alt="icon"' in readme
    assert 'class="resource" href="../resources/files/manual.pdf"' in readme
    manifest = json.loads(files["site.json"])
    assert manifest["edges"] == []
    assert {"uri": "assets/logo.png", "path": "resources/assets/logo.png"} in manifest[
        "resources"
    ]
    references = result.check.modules[0].references
    image_ref = next(item for item in references if item.kind == "image")
    assert (image_ref.status, image_ref.target_uri) == ("resource", "assets/logo.png")
    manual_ref = next(item for item in references if item.spec == "files/manual.pdf")
    assert (manual_ref.status, manual_ref.target_uri) == (
        "resource",
        "files/manual.pdf",
    )


def test_missing_resources_are_errors(tmp_path, write_file):
    write_file("a.md", "# A\n\n![x](missing.png)\n")
    write_file("b.md", "# B\n\n[missing](missing.pdf)\n")

    result = run_check(tmp_path)
    errors = [item.code for item in result.diagnostics if item.severity == "error"]

    assert "RES001" in errors
    assert "REF002" in errors
    build = run_build(tmp_path)
    assert build.artifact_path is None


def test_external_images_are_not_copied_or_fetched(tmp_path, write_file):
    write_file("a.md", "# A\n\n![remote](https://example.com/a.png)\n")

    result = run_build(tmp_path)

    files = read_site(result)
    page = files["pages/a.html"]
    assert 'class="external"' in page
    assert 'href="https://example.com/a.png"' in page
    assert not any(name.startswith("resources/") for name in files)
    reference = result.check.modules[0].references[0]
    assert (reference.kind, reference.status) == ("image", "external")


def test_custom_output_inside_project_is_not_an_input(tmp_path, write_file):
    write_file("a.md", "# A\n\nBody\n")
    output = tmp_path / "out" / "site"

    first = run_build(tmp_path, out=output)
    second = run_build(tmp_path, out=output)

    assert first.artifact_path == output.resolve()
    assert second.check.summary["documents"] == 1
    assert [module.uri for module in second.check.modules] == ["a.md"]
    assert second.artifact_sha256 == first.artifact_sha256


def test_format_is_advisory_and_content_survives_messy_organization(tmp_path, write_file):
    write_file("README.md", "### 深层标题\n\n正文段落。\n\n![图](assets/pic.png)\n\n[配置](config.yml)\n")
    write_file("config.yml", "# 注释保留\nkey: value\nlist: [1, 2]  # 行尾注释\n")
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "pic.png").write_bytes(b"PNG")

    result = run_build(tmp_path)

    assert result.check.summary["errors"] == 0
    files = read_site(result)
    readme = files["pages/README.html"]
    assert "深层标题" in readme and "正文段落。" in readme
    assert '<img src="../resources/assets/pic.png" alt="图"' in readme
    assert 'href="config.html"' in readme
    config = files["pages/config.html"]
    assert "key" in config and "value" in config
    assert "查看原文" in config and "# 注释保留" in config
    assert files["resources/assets/pic.png"] == b"PNG"
    n002 = [
        edit for edit in result.check.modules[0].doc.edits if edit.rule == "N002"
    ]
    assert n002 and n002[0].before == "###" and n002[0].after == "#"
    assert result.check.summary["orphans"] == 0
    assert {doc["uri"] for doc in json.loads(files["site.json"])["documents"]} == {
        "README.md",
        "config.yml",
    }
