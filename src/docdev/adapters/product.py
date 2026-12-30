"""产物生成：中间产物（AST/IR/图/链接包/报告/日志/缓存）与可执行最终产物。"""

from __future__ import annotations

import hashlib
import json
import os
from pathlib import Path
from typing import Any

from . import __version__
from .discovery import format_for_path
from ..backends.site import render_project_site
from ..ir.model import Module

PRODUCT_SCHEMA_VERSION = "0.1"
PRODUCT_MANIFEST = "product.json"
SERVE_SCRIPT = "serve.py"
RUNTIME_MANIFEST = "artifacts/runtime/manifest.json"
SOURCE_MANIFEST = "artifacts/source/manifest.json"
AST_MANIFEST = "artifacts/ast/manifest.json"
COMPILE_MANIFEST = "artifacts/compile/manifest.json"
GRAPH_MANIFEST = "artifacts/graph/graph.json"
LINK_MANIFEST = "artifacts/link/project.json"
BUNDLE_MANIFEST = "artifacts/link/bundle.json"
CACHE_MANIFEST = "artifacts/cache/manifest.json"
REPORT_MANIFEST = "artifacts/reports/validation.json"
LOG_MANIFEST = "artifacts/reports/build-log.json"
BUILD_MANIFEST = "site.json"
ARTIFACT_PATHS = {
    "product": PRODUCT_MANIFEST,
    "source": SOURCE_MANIFEST,
    "ast": AST_MANIFEST,
    "compile": COMPILE_MANIFEST,
    "graph": GRAPH_MANIFEST,
    "link": LINK_MANIFEST,
    "bundle": BUNDLE_MANIFEST,
    "cache": CACHE_MANIFEST,
    "report": REPORT_MANIFEST,
    "log": LOG_MANIFEST,
    "build": BUILD_MANIFEST,
    "runtime": RUNTIME_MANIFEST,
    "serve": SERVE_SCRIPT,
}


def _sha256(data: str | bytes) -> str:
    value = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(value).hexdigest()


def _json_text(data: Any) -> str:
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def _tool() -> dict[str, str]:
    return {"name": "docdev", "version": __version__}


def _section_count(sections: list) -> int:
    return sum(1 + _section_count(section.sections) for section in sections)


def scan_input_files(root: Path, all_files: list[str]) -> dict[str, dict[str, Any]]:
    """计算当前所有输入文件的 SHA-256；读取失败时记录错误而不是中断扫描。"""

    result: dict[str, dict[str, Any]] = {}
    for uri in sorted(all_files):
        path = root / uri
        try:
            with path.open("rb") as handle:
                digest = hashlib.file_digest(handle, "sha256").hexdigest()
            result[uri] = {"sha256": digest, "size": path.stat().st_size}
        except OSError as error:
            size = None
            try:
                size = path.stat().st_size
            except OSError:
                pass
            result[uri] = {"sha256": None, "size": size, "error": str(error)}
    return result


def _artifact_path(kind: str, uri: str) -> str:
    name = uri.rsplit("/", 1)[-1]
    safe = "".join(char if char.isalnum() or char in "._-" else "_" for char in name)
    if not safe:
        safe = "document"
    prefix = hashlib.sha256(uri.encode("utf-8")).hexdigest()[:16]
    return f"artifacts/{kind}/files/{prefix}-{safe}.json"


def _document_format(uri: str) -> str | None:
    return format_for_path(Path(uri))


def _referenced_resources(project) -> set[str]:
    return {
        reference.target_uri
        for module in project.documents
        for reference in module.references
        if reference.status == "resource" and reference.target_uri
    }


def build_source_entries(
    compilation,
    compiled_modules: list[Module],
    compile_paths: dict[str, str],
    ast_paths: dict[str, str],
    fingerprints: dict[str, dict[str, Any]],
) -> list[dict[str, Any]]:
    """把项目输入文件映射为 source 清单：所有文件有 SHA，文档有 IR/AST 入口。"""

    discovered = {item.uri: item for item in compilation.discovered}
    compiled = {module.uri for module in compiled_modules}
    referenced = _referenced_resources(compilation.check.project)
    entries: list[dict[str, Any]] = []
    for uri in sorted(compilation.all_files):
        fingerprint = fingerprints.get(uri, {})
        entry: dict[str, Any] = {
            "uri": uri,
            "sha256": fingerprint.get("sha256"),
            "size": fingerprint.get("size"),
        }
        if fingerprint.get("error"):
            entry["error"] = fingerprint["error"]
        format_name = discovered[uri].format if uri in discovered else _document_format(uri)
        if format_name is not None:
            entry["kind"] = "document"
            entry["format"] = format_name
            if uri in discovered:
                entry["status"] = "compiled" if uri in compiled else "unreadable"
            else:
                entry["status"] = "excluded"
            if uri in compile_paths:
                entry["compilePath"] = compile_paths[uri]
            if uri in ast_paths:
                entry["astPath"] = ast_paths[uri]
        else:
            entry["kind"] = "resource"
            suffix = Path(uri).suffix.lower().lstrip(".")
            entry["format"] = suffix or "file"
            entry["status"] = "referenced" if uri in referenced else "unreferenced"
            if uri in referenced:
                entry["buildPath"] = "resources/" + uri
        entries.append(entry)
    return entries


def _scope_relative(root: Path, scope: list[Path] | None) -> list[str]:
    values: list[str] = []
    for item in scope or []:
        path = Path(item).resolve()
        try:
            values.append(path.relative_to(root).as_posix())
        except ValueError:
            values.append(path.as_posix())
    return sorted(set(values))


def _relative(root: Path, path: Path | None) -> str | None:
    if path is None:
        return None
    try:
        return path.resolve().relative_to(root).as_posix()
    except ValueError:
        return None


def _runtime_package_files() -> dict[str, str]:
    package_root = Path(__file__).resolve().parents[1]
    files: dict[str, str] = {}
    for path in sorted(package_root.rglob("*.py")):
        if "__pycache__" in path.parts:
            continue
        relative = path.relative_to(package_root).as_posix()
        files["artifacts/runtime/docdev/" + relative] = path.read_text(encoding="utf-8")
    return files


def _serve_launcher() -> str:
    return "\n".join(
        [
            "#!/usr/bin/env python3",
            '"""DocDev 产物自带的本地索引服务器入口。"""',
            "",
            "from pathlib import Path",
            "import sys",
            "",
            "sys.dont_write_bytecode = True",
            "PRODUCT_DIR = Path(__file__).resolve().parent",
            "RUNTIME_DIR = PRODUCT_DIR / \"artifacts\" / \"runtime\"",
            "sys.path.insert(0, str(RUNTIME_DIR))",
            "",
            "from docdev.adapters.serve import product_main",
            "",
            "if __name__ == \"__main__\":",
            "    raise SystemExit(product_main(PRODUCT_DIR))",
            "",
        ]
    )


def _source_manifest(
    compilation,
    scope: list[str],
    entries: list[dict[str, Any]],
    compiler_fingerprint: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.source",
        "tool": _tool(),
        "compilerFingerprint": compiler_fingerprint,
        "configSha256": compilation.config_sha256,
        "scope": scope,
        "summary": {
            "files": len(entries),
            "documents": sum(1 for item in entries if item["kind"] == "document"),
            "resources": sum(1 for item in entries if item["kind"] == "resource"),
            "compiled": sum(1 for item in entries if item.get("status") == "compiled"),
            "referenced": sum(1 for item in entries if item.get("status") == "referenced"),
        },
        "files": entries,
    }


def _ast_manifest(
    compiled_modules: list[Module],
    ast_entries: list[dict[str, Any]],
    source_manifest_sha256: str,
    compiler_fingerprint: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.ast",
        "tool": _tool(),
        "compilerFingerprint": compiler_fingerprint,
        "sourceManifest": SOURCE_MANIFEST,
        "sourceManifestSha256": source_manifest_sha256,
        "summary": {"documents": len(compiled_modules), "asts": len(ast_entries)},
        "files": ast_entries,
    }


def _compile_manifest(
    compiled_modules: list[Module],
    compile_entries: list[dict[str, Any]],
    source_manifest_sha256: str,
    ast_manifest_sha256: str,
    compiler_fingerprint: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.compile",
        "tool": _tool(),
        "compilerFingerprint": compiler_fingerprint,
        "sourceManifest": SOURCE_MANIFEST,
        "sourceManifestSha256": source_manifest_sha256,
        "astManifest": AST_MANIFEST,
        "astManifestSha256": ast_manifest_sha256,
        "summary": {"documents": len(compiled_modules), "units": len(compile_entries)},
        "files": compile_entries,
    }


def _link_manifest(
    project,
    site_manifest: dict[str, Any],
    source_manifest_sha256: str,
    compile_manifest_sha256: str,
    source_entries: list[dict[str, Any]],
    bundle_sha256: str,
) -> dict[str, Any]:
    pages = {item["uri"]: item["path"] for item in site_manifest.get("documents", [])}
    source_by_uri = {item["uri"]: item for item in source_entries}
    documents = []
    for module in sorted(project.documents, key=lambda item: item.uri):
        source = source_by_uri.get(module.uri, {})
        documents.append(
            {
                "uri": module.uri,
                "id": module.doc.id,
                "title": module.doc.title,
                "format": module.format,
                "sha256": module.hash,
                "page": pages.get(module.uri),
                "orphan": module.uri in set(project.orphans),
                "compilePath": source.get("compilePath"),
                "astPath": source.get("astPath"),
                "sectionCount": _section_count(module.doc.sections),
            }
        )
    edges = []
    for edge in project.edges:
        item = edge.to_dict()
        item["sourcePage"] = pages.get(edge.source)
        item["targetPage"] = pages.get(edge.target)
        edges.append(item)
    references = [
        {"source": module.uri, **reference.to_dict()}
        for module in sorted(project.documents, key=lambda item: item.uri)
        for reference in module.references
    ]
    resources = []
    for uri, item in sorted(source_by_uri.items()):
        if item.get("kind") != "resource":
            continue
        related = [
            {"source": ref["source"], "kind": ref["kind"], "spec": ref["spec"]}
            for ref in references
            if ref.get("targetUri") == uri and ref.get("status") == "resource"
        ]
        resources.append(
            {
                "uri": uri,
                "sha256": item.get("sha256"),
                "size": item.get("size"),
                "status": item.get("status"),
                "path": item.get("buildPath"),
                "referencedBy": related,
            }
        )
    return {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.link",
        "tool": _tool(),
        "inputs": {
            "sourceManifest": SOURCE_MANIFEST,
            "sourceManifestSha256": source_manifest_sha256,
            "compileManifest": COMPILE_MANIFEST,
            "compileManifestSha256": compile_manifest_sha256,
        },
        "bundle": {"path": BUNDLE_MANIFEST, "sha256": bundle_sha256},
        "summary": {
            "documents": len(documents),
            "edges": len(edges),
            "orphans": len(project.orphans),
            "symbols": len(project.symbols),
            "references": len(references),
            "resources": len(resources),
        },
        "documents": documents,
        "navigation": site_manifest.get("navigation", []),
        "symbols": project.to_dict()["symbols"],
        "edges": edges,
        "orphans": sorted(project.orphans),
        "references": references,
        "resources": resources,
    }


def _linked_bundle(project, site_manifest: dict[str, Any], source_entries: list[dict[str, Any]]) -> dict[str, Any]:
    pages = {item["uri"]: item["path"] for item in site_manifest.get("documents", [])}
    source_by_uri = {item["uri"]: item for item in source_entries}
    documents = {}
    for module in sorted(project.documents, key=lambda item: item.uri):
        expanded = project.expanded.get(module.uri)
        documents[module.uri] = {
            "page": pages.get(module.uri),
            "title": module.doc.title,
            "sourceSha256": module.hash,
            "compilePath": source_by_uri.get(module.uri, {}).get("compilePath"),
            "astPath": source_by_uri.get(module.uri, {}).get("astPath"),
            "expanded": expanded.to_dict() if expanded is not None else None,
        }
    return {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.linked-bundle",
        "tool": _tool(),
        "entry": "index.html",
        "documents": documents,
        "navigation": site_manifest.get("navigation", []),
        "summary": {"documents": len(documents)},
    }


def _graph_manifest(project, site_manifest: dict[str, Any], source_entries: list[dict[str, Any]]) -> dict[str, Any]:
    pages = {item["uri"]: item["path"] for item in site_manifest.get("documents", [])}
    references = [
        {"source": module.uri, **reference.to_dict()}
        for module in sorted(project.documents, key=lambda item: item.uri)
        for reference in module.references
    ]
    nodes = [
        {
            "id": module.uri,
            "kind": "document",
            "title": module.doc.title,
            "page": pages.get(module.uri),
            "orphan": module.uri in set(project.orphans),
        }
        for module in sorted(project.documents, key=lambda item: item.uri)
    ]
    for entry in source_entries:
        if entry.get("kind") == "resource" and entry.get("status") == "referenced":
            nodes.append(
                {
                    "id": entry["uri"],
                    "kind": "resource",
                    "sha256": entry.get("sha256"),
                    "page": entry.get("buildPath"),
                }
            )
    edges = []
    for edge in project.edges:
        item = edge.to_dict()
        item["sourcePage"] = pages.get(edge.source)
        item["targetPage"] = pages.get(edge.target)
        edges.append(item)
    reading = [edge for edge in edges if edge["kind"] in ("navigates", "mentions")]
    dependencies = [edge for edge in edges if edge["kind"] in ("basis", "derives", "supersedes")]
    includes = [edge for edge in edges if edge["kind"] == "includes"]
    resource_links = [
        {
            "source": ref["source"],
            "target": ref.get("targetUri"),
            "kind": ref["kind"],
            "spec": ref["spec"],
            "span": ref.get("span"),
        }
        for ref in references
        if ref.get("status") == "resource" and ref.get("targetUri")
    ]
    return {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.graph",
        "tool": _tool(),
        "nodes": nodes,
        "edges": edges,
        "reading": reading,
        "dependencies": dependencies,
        "includes": includes,
        "resourceReferences": resource_links,
        "references": references,
        "orphans": sorted(project.orphans),
        "summary": {
            "nodes": len(nodes),
            "edges": len(edges),
            "reading": len(reading),
            "dependencies": len(dependencies),
            "includes": len(includes),
            "resourceReferences": len(resource_links),
        },
    }


def _validation_report(compilation, site_manifest: dict[str, Any], compiler_fingerprint: str) -> dict[str, Any]:
    by_file: dict[str, dict[str, int]] = {}
    for diagnostic in compilation.check.diagnostics:
        if not diagnostic.uri:
            continue
        counts = by_file.setdefault(
            diagnostic.uri, {"errors": 0, "warnings": 0, "notes": 0}
        )
        key = {"error": "errors", "warning": "warnings", "note": "notes"}.get(
            diagnostic.severity
        )
        if key:
            counts[key] += 1
    return {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.validation",
        "tool": _tool(),
        "compilerFingerprint": compiler_fingerprint,
        "status": "errors" if compilation.check.summary.get("errors") else "ok",
        "summary": dict(compilation.check.summary),
        "indexSummary": site_manifest.get("indexSummary", {}),
        "byFile": by_file,
        "diagnostics": [item.to_dict() for item in compilation.check.diagnostics],
    }


def _build_log(
    compilation,
    *,
    source_manifest_sha: str,
    ast_manifest_sha: str,
    compile_manifest_sha: str,
    link_manifest_sha: str,
    bundle_sha: str,
    graph_sha: str,
    report_sha: str,
    cache_sha: str,
    site_manifest_sha: str,
    runtime_manifest_sha: str,
) -> dict[str, Any]:
    return {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.build-log",
        "tool": _tool(),
        "status": "errors" if compilation.check.summary.get("errors") else "ok",
        "stages": [
            {"stage": "source", "output": SOURCE_MANIFEST, "sha256": source_manifest_sha},
            {"stage": "parse", "output": AST_MANIFEST, "sha256": ast_manifest_sha},
            {"stage": "compile", "output": COMPILE_MANIFEST, "sha256": compile_manifest_sha},
            {
                "stage": "link",
                "outputs": [LINK_MANIFEST, BUNDLE_MANIFEST, GRAPH_MANIFEST],
                "sha256": [link_manifest_sha, bundle_sha, graph_sha],
            },
            {"stage": "validate", "output": REPORT_MANIFEST, "sha256": report_sha},
            {"stage": "cache", "output": CACHE_MANIFEST, "sha256": cache_sha},
            {"stage": "build", "output": BUILD_MANIFEST, "sha256": site_manifest_sha},
            {"stage": "runtime", "output": RUNTIME_MANIFEST, "sha256": runtime_manifest_sha},
        ],
    }


def render_product(
    *,
    compilation,
    compiled_modules: list[Module],
    fingerprints: dict[str, dict[str, Any]],
    root: Path,
    output_path: Path,
    scope: list[Path] | None,
    reading_entry: str | None,
    resource_blobs: dict[str, bytes],
    compiler_fingerprint: str,
) -> tuple[dict[str, str | bytes], dict[str, Any]]:
    """生成中间产物与最终可执行站点，并写入产品总清单。"""

    root = root.resolve()
    output_path = output_path.resolve()
    modules = sorted(compiled_modules, key=lambda item: item.uri)
    compile_paths = {module.uri: _artifact_path("compile", module.uri) for module in modules}
    ast_paths = {module.uri: _artifact_path("ast", module.uri) for module in modules}
    files: dict[str, str | bytes] = {}
    ast_by_uri = getattr(compilation, "asts", {}) or {}

    ast_entries: list[dict[str, Any]] = []
    for module in modules:
        ast_path = ast_paths[module.uri]
        ast = ast_by_uri.get(module.uri)
        if ast is None:
            raise ValueError(f"缺少 AST 中间产物: {module.uri}")
        wrapper = {
            "schemaVersion": PRODUCT_SCHEMA_VERSION,
            "kind": "docdev.ast-unit",
            "tool": _tool(),
            "compilerFingerprint": compiler_fingerprint,
            "source": {
                "uri": module.uri,
                "sha256": module.hash,
                "format": module.format,
            },
            "ast": ast,
        }
        ast_text = _json_text(wrapper)
        files[ast_path] = ast_text
        ast_entries.append(
            {
                "uri": module.uri,
                "sha256": module.hash,
                "format": module.format,
                "astPath": ast_path,
                "astSha256": _sha256(ast_text),
            }
        )

    source_entries = build_source_entries(
        compilation, modules, compile_paths, ast_paths, fingerprints
    )
    scope_value = _scope_relative(root, scope)
    source_manifest_text = _json_text(
        _source_manifest(compilation, scope_value, source_entries, compiler_fingerprint)
    )
    source_manifest_sha = _sha256(source_manifest_text)
    files[SOURCE_MANIFEST] = source_manifest_text

    ast_manifest_text = _json_text(
        _ast_manifest(modules, ast_entries, source_manifest_sha, compiler_fingerprint)
    )
    ast_manifest_sha = _sha256(ast_manifest_text)
    files[AST_MANIFEST] = ast_manifest_text

    compile_entries: list[dict[str, Any]] = []
    for module in modules:
        content_path = compile_paths[module.uri]
        ast_entry = next(item for item in ast_entries if item["uri"] == module.uri)
        unit = {
            "schemaVersion": PRODUCT_SCHEMA_VERSION,
            "kind": "docdev.compile-unit",
            "tool": _tool(),
            "compilerFingerprint": compiler_fingerprint,
            "source": {
                "uri": module.uri,
                "sha256": module.hash,
                "format": module.format,
            },
            "ast": {"path": ast_entry["astPath"], "sha256": ast_entry["astSha256"]},
            "module": module.to_dict(),
        }
        unit_text = _json_text(unit)
        files[content_path] = unit_text
        compile_entries.append(
            {
                "uri": module.uri,
                "sha256": module.hash,
                "format": module.format,
                "title": module.doc.title,
                "id": module.doc.id,
                "sections": _section_count(module.doc.sections),
                "contentPath": content_path,
                "contentSha256": _sha256(unit_text),
                "astPath": ast_entry["astPath"],
                "astSha256": ast_entry["astSha256"],
            }
        )
    compile_manifest_text = _json_text(
        _compile_manifest(
            modules,
            compile_entries,
            source_manifest_sha,
            ast_manifest_sha,
            compiler_fingerprint,
        )
    )
    compile_manifest_sha = _sha256(compile_manifest_text)
    files[COMPILE_MANIFEST] = compile_manifest_text

    site_files = render_project_site(
        compilation.check.project,
        reading_entry=reading_entry,
        resource_files=resource_blobs,
        source_entries=source_entries,
        diagnostics=[item.to_dict() for item in compilation.check.diagnostics],
        artifacts=dict(ARTIFACT_PATHS),
    )
    files.update(site_files)
    site_manifest_text = str(site_files[BUILD_MANIFEST])
    site_manifest = json.loads(site_manifest_text)
    site_manifest_sha = _sha256(site_manifest_text)

    bundle_text = _json_text(_linked_bundle(compilation.check.project, site_manifest, source_entries))
    bundle_sha = _sha256(bundle_text)
    files[BUNDLE_MANIFEST] = bundle_text

    link_text = _json_text(
        _link_manifest(
            compilation.check.project,
            site_manifest,
            source_manifest_sha,
            compile_manifest_sha,
            source_entries,
            bundle_sha,
        )
    )
    link_sha = _sha256(link_text)
    files[LINK_MANIFEST] = link_text

    graph_text = _json_text(_graph_manifest(compilation.check.project, site_manifest, source_entries))
    graph_sha = _sha256(graph_text)
    files[GRAPH_MANIFEST] = graph_text

    cache_entries = []
    for entry in compile_entries:
        cache_entries.append(
            {
                "uri": entry["uri"],
                "sha256": entry["sha256"],
                "compileUnit": entry["contentPath"],
                "compileSha256": entry["contentSha256"],
                "astPath": entry["astPath"],
                "astSha256": entry["astSha256"],
                "cacheKey": hashlib.sha256(
                    f"{compiler_fingerprint}:{compilation.config_sha256}:{entry['sha256']}".encode(
                        "utf-8"
                    )
                ).hexdigest(),
            }
        )
    cache_manifest = {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.cache",
        "tool": _tool(),
        "compilerFingerprint": compiler_fingerprint,
        "configSha256": compilation.config_sha256,
        "sourceManifest": SOURCE_MANIFEST,
        "sourceManifestSha256": source_manifest_sha,
        "astManifest": AST_MANIFEST,
        "astManifestSha256": ast_manifest_sha,
        "compileManifest": COMPILE_MANIFEST,
        "compileManifestSha256": compile_manifest_sha,
        "invalidation": [
            "compilerFingerprint、configSha256、源文件 SHA 或 AST/IR 内容变化时，对应缓存项失效",
            "文件新增或删除改变 source 文件集合；链接阶段按当前集合重新解析并清理陈旧页面",
            "缓存或产物清单损坏、版本不兼容、增量阶段异常时丢弃缓存并全量重编",
        ],
        "summary": {"entries": len(cache_entries)},
        "entries": cache_entries,
    }
    cache_text = _json_text(cache_manifest)
    cache_sha = _sha256(cache_text)
    files[CACHE_MANIFEST] = cache_text

    report = _validation_report(compilation, site_manifest, compiler_fingerprint)
    report_text = _json_text(report)
    report_sha = _sha256(report_text)
    files[REPORT_MANIFEST] = report_text

    project_root_relative = None
    try:
        project_root_relative = Path(os.path.relpath(root, output_path)).as_posix()
    except ValueError:
        project_root_relative = None
    config_relative = _relative(root, getattr(compilation, "config_file", None))
    runtime_manifest = {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.runtime",
        "tool": _tool(),
        "compilerFingerprint": compiler_fingerprint,
        "entry": "index.html",
        "executable": SERVE_SCRIPT,
        "bundle": "artifacts/runtime/docdev",
        "projectRootRelative": project_root_relative,
        "configRelativeToRoot": config_relative,
        "configRequired": bool(getattr(compilation, "config_file", None) is not None and config_relative is None),
        "configSha256": compilation.config_sha256,
        "scope": scope_value,
        "artifacts": dict(ARTIFACT_PATHS),
    }
    runtime_manifest_text = _json_text(runtime_manifest)
    runtime_manifest_sha = _sha256(runtime_manifest_text)
    files[RUNTIME_MANIFEST] = runtime_manifest_text
    serve_script = _serve_launcher()
    files[SERVE_SCRIPT] = serve_script
    files.update(_runtime_package_files())

    build_log = _build_log(
        compilation,
        source_manifest_sha=source_manifest_sha,
        ast_manifest_sha=ast_manifest_sha,
        compile_manifest_sha=compile_manifest_sha,
        link_manifest_sha=link_sha,
        bundle_sha=bundle_sha,
        graph_sha=graph_sha,
        report_sha=report_sha,
        cache_sha=cache_sha,
        site_manifest_sha=site_manifest_sha,
        runtime_manifest_sha=runtime_manifest_sha,
    )
    log_text = _json_text(build_log)
    log_sha = _sha256(log_text)
    files[LOG_MANIFEST] = log_text

    product_manifest = {
        "schemaVersion": PRODUCT_SCHEMA_VERSION,
        "kind": "docdev.product",
        "tool": _tool(),
        "entry": "index.html",
        "runtime": {
            "executable": SERVE_SCRIPT,
            "executableSha256": _sha256(serve_script),
            "manifest": RUNTIME_MANIFEST,
        },
        "artifacts": {
            "source": {
                "path": SOURCE_MANIFEST,
                "kind": "source-index",
                "sha256": source_manifest_sha,
                "description": "所有输入文件的 SHA-256、大小、格式、状态与中间产物入口",
            },
            "ast": {
                "path": AST_MANIFEST,
                "kind": "ast",
                "sha256": ast_manifest_sha,
                "description": "逐文档无损 AST（解析产物）",
            },
            "compile": {
                "path": COMPILE_MANIFEST,
                "kind": "compile",
                "sha256": compile_manifest_sha,
                "description": "逐文档 IR（DocIR）与编译单元清单",
            },
            "graph": {
                "path": GRAPH_MANIFEST,
                "kind": "graph",
                "sha256": graph_sha,
                "description": "依赖/引用图、阅读/依赖/包含边与资源引用",
            },
            "link": {
                "path": LINK_MANIFEST,
                "kind": "link",
                "sha256": link_sha,
                "description": "文档、符号、边、引用、资源与导航的组织信息",
            },
            "bundle": {
                "path": BUNDLE_MANIFEST,
                "kind": "linked-bundle",
                "sha256": bundle_sha,
                "description": "链接并展开后的文档包（含包含展开结果）",
            },
            "cache": {
                "path": CACHE_MANIFEST,
                "kind": "build-cache",
                "sha256": cache_sha,
                "description": "增量编译缓存索引：源 SHA、IR、AST 与失效条件",
            },
            "report": {
                "path": REPORT_MANIFEST,
                "kind": "validation-report",
                "sha256": report_sha,
                "description": "验证报告与逐文件诊断统计",
            },
            "log": {
                "path": LOG_MANIFEST,
                "kind": "build-log",
                "sha256": log_sha,
                "description": "确定性构建阶段日志与各阶段产物摘要",
            },
            "build": {
                "path": BUILD_MANIFEST,
                "kind": "build",
                "sha256": site_manifest_sha,
                "description": "静态页面、索引、导航、搜索与构建入口",
                "entry": "index.html",
            },
            "runtime": {
                "path": RUNTIME_MANIFEST,
                "kind": "runtime",
                "sha256": runtime_manifest_sha,
                "description": "产物内本地服务器、捆绑编译器与运行时入口",
                "executable": SERVE_SCRIPT,
            },
        },
        "pipeline": [
            {
                "stage": "scan",
                "reads": ["project files"],
                "writes": ["source"],
                "rule": "每个输入文件重新计算 SHA-256；文件增删直接改变文件集合",
            },
            {
                "stage": "parse+compile",
                "reads": ["source"],
                "writes": ["ast", "compile", "cache"],
                "rule": "仅对 SHA 变化的文档重新生成 AST 与 IR；其余复用保留的 AST/编译单元",
            },
            {
                "stage": "link",
                "reads": ["compile", "ast", "source"],
                "writes": ["link", "bundle", "graph"],
                "rule": "按当前文档集合重新链接；保留展开文档包与关系图，删除的文档不遗留页面",
            },
            {
                "stage": "validate",
                "reads": ["source", "ast", "compile", "link"],
                "writes": ["report", "log"],
                "rule": "诊断与 SHA 写入验证报告，阶段产出摘要写入构建日志",
            },
            {
                "stage": "build",
                "reads": ["source", "compile", "link", "bundle", "graph"],
                "writes": ["build"],
                "rule": "重新生成索引、页面、资源副本与构建清单",
            },
            {
                "stage": "runtime",
                "reads": ["source", "ast", "compile", "link", "bundle", "graph", "cache", "build"],
                "writes": ["live index"],
                "rule": "本地服务器在页面刷新时同步；增量状态不一致时丢弃缓存并全量重编",
            },
        ],
        "summary": {
            **dict(compilation.check.summary),
            "sourceFiles": len(source_entries),
            "compileUnits": len(modules),
            "resources": sum(1 for item in source_entries if item["kind"] == "resource"),
        },
    }
    product_manifest["files"] = [
        {
            "path": relative,
            "sha256": _sha256(value if isinstance(value, bytes) else value.encode("utf-8")),
            "size": len(value) if isinstance(value, bytes) else len(value.encode("utf-8")),
        }
        for relative, value in sorted(files.items())
        if relative != PRODUCT_MANIFEST
    ]
    product_manifest["fileCount"] = len(product_manifest["files"]) + 1
    files[PRODUCT_MANIFEST] = _json_text(product_manifest)
    return files, product_manifest
