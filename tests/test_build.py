from __future__ import annotations

import json
import re
import shutil
import subprocess

import pytest

from docdev.adapters.config import ConfigError
from docdev.adapters.driver import run_build


def read_site(result) -> dict[str, str]:
    root = result.artifact_path
    return {
        path.relative_to(root).as_posix(): path.read_text(encoding="utf-8")
        for path in sorted(root.rglob("*"))
        if path.is_file()
    }


def manifest(files: dict[str, str]) -> dict:
    return json.loads(files["site.json"])


def search_entries(files: dict[str, str]) -> list[dict]:
    text = files["assets/search-index.js"]
    return json.loads(text[text.index("[") : text.rindex(";")])


def test_build_writes_structured_offline_site(tmp_path, write_file):
    write_file("README.md", "# Demo\n\nSee [guide](guide.md#start).\n")
    write_file("guide.md", "# Guide\n\n## Start {#start}\n\nBody text.\n")

    result = run_build(tmp_path)

    assert result.check.summary["errors"] == 0
    assert result.artifact_path == (tmp_path / "dist" / "site").resolve()
    files = read_site(result)
    required = {
        "index.html",
        "overview.html",
        "pages/README.html",
        "pages/guide.html",
        "assets/style.css",
        "assets/app.js",
        "assets/search-index.js",
        "site.json",
        "product.json",
        "serve.py",
        "artifacts/source/manifest.json",
        "artifacts/ast/manifest.json",
        "artifacts/compile/manifest.json",
        "artifacts/graph/graph.json",
        "artifacts/link/project.json",
        "artifacts/link/bundle.json",
        "artifacts/cache/manifest.json",
        "artifacts/reports/validation.json",
        "artifacts/reports/build-log.json",
        "artifacts/runtime/manifest.json",
    }
    assert required <= set(files)
    assert result.artifact_files == len(files)
    for name, text in files.items():
        if name.endswith(".py") or name.startswith("artifacts/runtime/"):
            continue
        assert "http://" not in text and "https://" not in text
    assert "项目索引" in files["index.html"]
    assert "项目索引" in files["overview.html"]
    readme = files["pages/README.html"]
    assert 'href="guide.html#s2"' in readme
    assert 'href="../assets/style.css"' in readme
    assert 'src="../assets/search-index.js"' in readme
    assert 'href="../overview.html"' in readme
    assert 'href="pages/guide.html"' in files["overview.html"]
    for name in ("pages/README.html", "pages/guide.html"):
        hrefs = re.findall(r'href="([^"]+)"', files[name])
        assert not any(href.split("#")[0].endswith(".md") for href in hrefs)
    data = manifest(files)
    assert data["entry"] == "index.html" and data["overview"] == "overview.html"
    assert data["readingEntry"] is None
    assert {doc["path"] for doc in data["documents"]} == {
        "pages/README.html",
        "pages/guide.html",
    }
    assert data["summary"] == {"documents": 2, "edges": 1, "orphans": 0}
    edge = data["edges"][0]
    assert (edge["sourcePage"], edge["targetPage"]) == (
        "pages/README.html",
        "pages/guide.html",
    )
    entries = search_entries(files)
    assert entries and all(entry["page"].startswith("pages/") for entry in entries)
    assert not any(entry["page"].endswith(".md") for entry in entries)
    assert any(
        entry["page"] == "pages/guide.html"
        and entry["anchor"] == "s2"
        and "Body text." in entry["text"]
        for entry in entries
    )


def test_build_is_deterministic_and_replaces_site_directory(tmp_path, write_file):
    write_file("a.md", "# A\n\n**bold** text\n")
    output = tmp_path / "out" / "site"

    first = run_build(tmp_path, out=output)
    first_digest = first.artifact_sha256
    first_files = read_site(first)
    (output / "stale.txt").write_text("stale", encoding="utf-8")

    second = run_build(tmp_path, out=output)

    assert second.artifact_sha256 == first_digest
    assert read_site(second) == first_files
    assert "stale.txt" not in read_site(second)
    assert sorted(path.name for path in output.parent.iterdir()) == ["site"]


def test_output_config_and_reading_entry(tmp_path, write_file):
    write_file("README.md", "# Home\n\nRead [guide](guide.md).\n")
    write_file("guide.md", "# Guide\n\n## Notes\n")
    write_file(
        "docdev.toml",
        '[output]\npath = "site"\nreading_entry = "guide.md"\n',
    )

    result = run_build(tmp_path)

    assert result.artifact_path == (tmp_path / "site").resolve()
    files = read_site(result)
    assert "<title>项目索引 · DocDev</title>" in files["index.html"]
    assert 'class="reading-entry"><a href="pages/guide.html"' in files["overview.html"]
    assert 'class="reading-entry"><a href="pages/guide.html"' in files["index.html"]
    assert 'href="overview.html"' in files["index.html"]
    assert 'href="assets/style.css"' in files["index.html"]
    assert 'href="../overview.html"' in files["pages/guide.html"]
    assert manifest(files)["readingEntry"] == "guide.md"


def test_reading_entry_matches_document_id_or_alias(tmp_path, write_file):
    write_file("a.md", "---\nid: home\naliases: [start]\n---\n# A\n")
    write_file("docdev.toml", '[output]\nreading_entry = "start"\n')

    result = run_build(tmp_path)

    files = read_site(result)
    data = manifest(files)
    assert data["readingEntry"] == "a.md"
    assert data["documents"][0]["path"] == "pages/home.html"
    assert "<title>项目索引 · DocDev</title>" in files["index.html"]
    assert 'class="reading-entry"><a href="pages/home.html"' in files["index.html"]


def test_build_refuses_errors_and_preserves_existing_site(tmp_path, write_file):
    write_file("a.md", "# A\n\n[x](missing.md)\n")
    site = tmp_path / "dist" / "site"
    site.mkdir(parents=True)
    (site / "old.bin").write_text("old", encoding="utf-8")

    result = run_build(tmp_path)

    assert result.check.summary["errors"] >= 1
    assert result.artifact_path is None
    assert (site / "old.bin").read_text(encoding="utf-8") == "old"
    assert sorted(path.name for path in site.parent.iterdir()) == ["site"]


def test_site_contains_outline_backlinks_and_search_index(tmp_path, write_file):
    write_file(
        "README.md",
        "# Home\n\nIntro [guide](guide.md#start) [ext](https://example.com).\n",
    )
    write_file(
        "guide.md",
        "# Guide\n\n## Start {#start}\n\nUniqueSearchPhrase lives here.\n\n"
        "### Sub\n\nMore.\n",
    )
    write_file("other.md", "# Other\n")

    result = run_build(tmp_path)

    assert result.check.summary["notes"] >= 1
    files = read_site(result)
    guide = files["pages/guide.html"]
    for anchor in ('id="s1"', 'id="s2"', 'id="s3"', 'href="#s1"', 'href="#s2"'):
        assert anchor in guide
    assert '<section id="backlinks-panel">' in guide
    assert 'href="README.html"' in guide
    assert "链接" in guide
    assert "孤儿" in files["overview.html"]
    entries = search_entries(files)
    assert any(
        entry["page"] == "pages/guide.html"
        and entry["anchor"] == "s2"
        and "UniqueSearchPhrase" in entry["text"]
        for entry in entries
    )
    assert any(entry["title"] == "Other" for entry in entries)
    readme = files["pages/README.html"]
    assert 'href="https://example.com"' in readme
    assert 'class="external"' in readme
    assert 'href="guide.html#s2"' in readme
    assert manifest(files)["orphans"] == ["other.md"]


def test_html_outputs_escape_raw_content_and_block_unsafe_links(tmp_path, write_file):
    write_file(
        "x.md",
        '# <b>Title</b> & "Q"\n\n'
        "[bad](javascript:alert(1)) [ok](https://example.com)\n\n"
        "<script>window.x=1</script>\n",
    )

    result = run_build(tmp_path)

    files = read_site(result)
    page = files["pages/x.html"]
    assert "&lt;b&gt;Title&lt;/b&gt; &amp; &quot;Q&quot;" in page
    assert 'href="javascript:' not in page
    assert '<a href="https://example.com"' in page
    assert 'class="external"' in page
    assert "&lt;script&gt;window.x=1&lt;/script&gt;" in page
    for name, text in files.items():
        if name.endswith((".html", ".js")):
            assert "<script>window.x=1</script>" not in text
    assert "<b>Title</b>" not in page


def test_build_renders_expanded_include_content(tmp_path, write_file):
    write_file("a.md", "# A\n\n![[b.md#part]]\n")
    write_file("b.md", "# B\n\n## Part {#part}\n\nIncluded text.\n")
    write_file("c.md", "# C\n\nSee [part](b.md#part).\n")

    result = run_build(tmp_path)

    files = read_site(result)
    a_page = files["pages/a.html"]
    assert "Included text." in a_page
    assert 'id="s1"' in a_page and 'id="inc-1"' in a_page
    assert 'href="#inc-1"' in a_page
    assert 'href="b.html#s2"' in files["pages/c.html"]
    entries = search_entries(files)
    assert not any(
        entry["page"] == "pages/a.html" and "Included text." in entry["text"]
        for entry in entries
    )
    assert any(
        entry["page"] == "pages/b.html" and "Included text." in entry["text"]
        for entry in entries
    )
    data = manifest(files)
    a_doc = next(doc for doc in data["documents"] if doc["path"] == "pages/a.html")
    assert [entry["anchor"] for entry in a_doc["outline"]] == ["a"]


def test_output_directory_cannot_contain_sources_or_be_root(tmp_path, write_file):
    write_file("docs/a.md", "# A\n")

    with pytest.raises(ConfigError):
        run_build(tmp_path, out=tmp_path)
    with pytest.raises(ConfigError):
        run_build(tmp_path, out=tmp_path / "docs")


def test_missing_reading_entry_raises_config_error(tmp_path, write_file):
    write_file("a.md", "# A\n")
    write_file("docdev.toml", '[output]\nreading_entry = "missing.md"\n')

    with pytest.raises(ConfigError):
        run_build(tmp_path)
    assert not (tmp_path / "dist" / "site").exists()


def test_scripts_are_valid_javascript(tmp_path, write_file):
    node = shutil.which("node")
    if node is None:
        pytest.skip("node is not available")
    write_file("a.md", "# A\n\nText\n")

    result = run_build(tmp_path)

    files = read_site(result)
    for name in ("assets/app.js", "assets/search-index.js"):
        script_path = tmp_path / (name.split("/")[-1])
        script_path.write_text(files[name], encoding="utf-8")
        completed = subprocess.run(
            [node, "--check", str(script_path)],
            capture_output=True,
            text=True,
            encoding="utf-8",
        )
        assert completed.returncode == 0, completed.stderr
