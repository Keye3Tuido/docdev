from __future__ import annotations

import hashlib
import json
from pathlib import Path


def load_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def product(result) -> Path:
    assert result.artifact_path is not None
    return result.artifact_path


def test_product_retains_intermediates_hashes_and_relations(tmp_path, write_file):
    write_file(
        "README.md",
        "# Home\n\nSee [guide](guide.md).\n\n"
        "[manual](assets/manual.pdf)\n\n![logo](assets/logo.png)\n",
    )
    write_file("guide.md", "# Guide\n\n[home](README.md){role=basis}\n")
    write_file("excluded.md", "# Excluded\n")
    write_file("docdev.toml", '[discovery]\nexclude = ["excluded.md"]\n')
    (tmp_path / "assets").mkdir()
    (tmp_path / "assets" / "manual.pdf").write_bytes(b"%PDF-test")
    (tmp_path / "assets" / "logo.png").write_bytes(b"PNG-test")
    (tmp_path / "assets" / "unused.bin").write_bytes(b"unused")
    source_before = {
        path.relative_to(tmp_path).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in tmp_path.rglob("*")
        if path.is_file()
    }

    from docdev.adapters.driver import run_build

    result = run_build(tmp_path)
    site = product(result)
    source_after = {
        path.relative_to(tmp_path).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in tmp_path.rglob("*")
        if path.is_file() and site not in path.parents
    }
    assert source_after == source_before

    product_manifest = load_json(site / "product.json")
    assert product_manifest["entry"] == "index.html"
    assert product_manifest["runtime"]["executable"] == "serve.py"
    listed_files = {item["path"]: item for item in product_manifest["files"]}
    assert "product.json" not in listed_files
    assert {"index.html", "serve.py", "site.json", "artifacts/compile/manifest.json"} <= set(listed_files)
    for relative, item in listed_files.items():
        data = (site / relative).read_bytes()
        assert item["sha256"] == hashlib.sha256(data).hexdigest() and item["size"] == len(data)
    assert product_manifest["fileCount"] == len(listed_files) + 1
    assert {
        "source",
        "ast",
        "compile",
        "graph",
        "link",
        "bundle",
        "cache",
        "report",
        "log",
        "build",
        "runtime",
    } <= set(product_manifest["artifacts"])
    for key, artifact in product_manifest["artifacts"].items():
        path = site / artifact["path"]
        assert path.is_file(), key
        assert hashlib.sha256(path.read_bytes()).hexdigest() == artifact["sha256"], key
    assert "compile" in product_manifest["pipeline"][1]["writes"]
    assert "bundle" in product_manifest["pipeline"][2]["writes"]
    assert product_manifest["pipeline"][-1]["stage"] == "runtime"

    source_manifest = load_json(site / "artifacts/source/manifest.json")
    expected_files = {
        path.relative_to(tmp_path).as_posix()
        for path in tmp_path.rglob("*")
        if path.is_file() and site not in path.parents
    }
    entries = {item["uri"]: item for item in source_manifest["files"]}
    assert set(entries) == expected_files
    for uri, entry in entries.items():
        if entry["sha256"] is not None:
            assert entry["sha256"] == hashlib.sha256((tmp_path / uri).read_bytes()).hexdigest()
    assert entries["README.md"]["status"] == "compiled"
    assert entries["guide.md"]["status"] == "compiled"
    assert entries["excluded.md"]["status"] == "excluded"
    assert entries["assets/logo.png"]["status"] == "referenced"
    assert entries["assets/unused.bin"]["status"] == "unreferenced"
    assert entries["assets/manual.pdf"]["buildPath"] == "resources/assets/manual.pdf"
    assert entries["README.md"]["compilePath"].startswith("artifacts/compile/files/")
    assert entries["README.md"]["astPath"].startswith("artifacts/ast/files/")

    ast_manifest = load_json(site / "artifacts/ast/manifest.json")
    assert ast_manifest["kind"] == "docdev.ast"
    assert {item["uri"] for item in ast_manifest["files"]} == {"README.md", "guide.md"}
    ast_file = load_json(site / ast_manifest["files"][0]["astPath"])
    assert ast_file["kind"] == "docdev.ast-unit" and ast_file["ast"]["nodes"]

    compile_manifest = load_json(site / "artifacts/compile/manifest.json")
    assert compile_manifest["kind"] == "docdev.compile"
    assert {item["uri"] for item in compile_manifest["files"]} == {"README.md", "guide.md"}
    assert compile_manifest["astManifestSha256"] == product_manifest["artifacts"]["ast"]["sha256"]
    unit = load_json(site / compile_manifest["files"][0]["contentPath"])
    assert unit["kind"] == "docdev.compile-unit"
    assert unit["module"]["uri"] in {"README.md", "guide.md"}
    assert unit["ast"]["path"] == compile_manifest["files"][0]["astPath"]

    graph = load_json(site / "artifacts/graph/graph.json")
    assert graph["kind"] == "docdev.graph"
    assert graph["edges"] and graph["dependencies"] and graph["reading"]
    assert {item["id"] for item in graph["nodes"]} >= {"README.md", "guide.md", "assets/logo.png"}

    link_manifest = load_json(site / "artifacts/link/project.json")
    assert link_manifest["kind"] == "docdev.link"
    assert link_manifest["bundle"]["path"] == "artifacts/link/bundle.json"
    assert link_manifest["resources"]
    bundle = load_json(site / "artifacts/link/bundle.json")
    assert bundle["kind"] == "docdev.linked-bundle"
    assert bundle["documents"]["README.md"]["expanded"] is not None

    cache = load_json(site / "artifacts/cache/manifest.json")
    assert cache["kind"] == "docdev.cache"
    assert cache["sourceManifestSha256"] == product_manifest["artifacts"]["source"]["sha256"]
    assert cache["compileManifestSha256"] == product_manifest["artifacts"]["compile"]["sha256"]
    assert {item["uri"] for item in cache["entries"]} == {"README.md", "guide.md"}
    assert all(item["compileUnit"] and item["astPath"] for item in cache["entries"])
    assert cache["invalidation"]

    report = load_json(site / "artifacts/reports/validation.json")
    assert report["kind"] == "docdev.validation"
    assert report["summary"] == result.check.summary
    assert report["diagnostics"] == [
        diagnostic.to_dict() for diagnostic in result.check.diagnostics
    ]

    log = load_json(site / "artifacts/reports/build-log.json")
    assert log["kind"] == "docdev.build-log"
    assert [stage["stage"] for stage in log["stages"]] == [
        "source",
        "parse",
        "compile",
        "link",
        "validate",
        "cache",
        "build",
        "runtime",
    ]
    assert log["stages"][0]["sha256"] == product_manifest["artifacts"]["source"]["sha256"]

    index_html = (site / "index.html").read_text(encoding="utf-8")
    assert "项目索引" in index_html
    for entry in entries.values():
        if entry["sha256"] is not None:
            assert entry["sha256"] in index_html
    assert "artifacts/ast/manifest.json" in index_html
    assert "artifacts/graph/graph.json" in index_html
    assert "artifacts/link/bundle.json" in index_html
    assert "product.json" in index_html
    assert "整理内容" in index_html and "AST" in index_html
    assert (site / "serve.py").is_file()
    assert (site / "artifacts/runtime/docdev/adapters/serve.py").is_file()
