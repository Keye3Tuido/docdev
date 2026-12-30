"""编译驱动器：发现 → 读取 → 前端 → 规整 → 符号 → 链接 → 项目模型 → 产物。"""

from __future__ import annotations

import copy
import hashlib
import json
import os
import shutil
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from . import __version__
from .config import Config, ConfigError, load_config
from .diagnostics import sort_diagnostics
from .discovery import DiscoveredFile, discover, discover_all_files, format_for_path
from .product import render_product, scan_input_files
from .source import read_source
from ..frontends import parse_source
from ..ir.model import (
    Diagnostic,
    LinkedDocSet,
    Module,
    SCHEMA_VERSION,
    SourceFile,
)
from ..linker.linker import link_project
from ..normalize.rules import normalize
from ..semantics.resolve import resolve_local_references
from ..semantics.symbols import build_symbols


def compiler_fingerprint() -> str:
    """缓存失效使用的编译器指纹：版本、IR schema 与前端/规整约定。"""

    return f"docdev/{__version__};ir/{SCHEMA_VERSION};frontends/1;normalize/1"


@dataclass
class CheckResult:
    modules: list[Module]
    diagnostics: list[Diagnostic]
    summary: dict[str, int]
    project: LinkedDocSet
    sources: dict[str, SourceFile] = field(default_factory=dict, repr=False)

    def to_dict(self) -> dict[str, Any]:
        return {
            "schemaVersion": SCHEMA_VERSION,
            "tool": {"name": "docdev", "version": __version__},
            "summary": dict(self.summary),
            "documents": [module.to_dict() for module in self.modules],
            "project": self.project.to_dict(),
            "diagnostics": [diagnostic.to_dict() for diagnostic in self.diagnostics],
        }


@dataclass
class CompilationResult:
    """一次完整发现/编译/链接的输入与结果；编译单元保持未链接状态。"""

    check: CheckResult
    compiled_modules: list[Module]
    asts: dict[str, dict[str, Any]]
    discovered: list[DiscoveredFile]
    all_files: list[str]
    resource_files: set[str]
    sources: dict[str, SourceFile]
    config: Config
    config_file: Path | None
    config_sha256: str


@dataclass
class BuildResult:
    check: CheckResult
    artifact_path: Path | None = None
    artifact_files: int = 0
    artifact_bytes: int = 0
    artifact_sha256: str | None = None

    def to_dict(self) -> dict[str, Any]:
        artifact = None
        if self.artifact_path is not None:
            artifact = {
                "path": _display_path(self.artifact_path),
                "files": self.artifact_files,
                "bytes": self.artifact_bytes,
                "sha256": self.artifact_sha256,
            }
        return {
            "schemaVersion": SCHEMA_VERSION,
            "tool": {"name": "docdev", "version": __version__},
            "summary": dict(self.check.summary),
            "artifact": artifact,
            "diagnostics": [
                diagnostic.to_dict() for diagnostic in self.check.diagnostics
            ],
        }


def _fill_positions(
    diagnostics: list[Diagnostic],
    sources: dict[str, SourceFile],
) -> None:
    for diagnostic in diagnostics:
        if (
            diagnostic.uri in sources
            and diagnostic.start is not None
            and diagnostic.line is None
        ):
            line, col = sources[diagnostic.uri].line_col(diagnostic.start)
            diagnostic.line = line
            diagnostic.col = col


def compile_source_bundle(source: SourceFile) -> tuple[Module, dict[str, Any]]:
    """把一个已读取的源文件编译为未链接单元，并同时保留无损 AST。"""

    parsed = parse_source(source)
    normalized = normalize(source, parsed.ast)
    symbols = build_symbols(normalized.doc)
    resolve_diagnostics = resolve_local_references(
        normalized.doc, normalized.references
    )
    diagnostics = list(parsed.diagnostics) + list(normalized.diagnostics) + resolve_diagnostics
    _fill_positions(diagnostics, {source.uri: source})
    module = Module(
        uri=source.uri,
        format=source.format,
        doc=normalized.doc,
        symbols=symbols,
        references=normalized.references,
        diagnostics=sort_diagnostics(diagnostics),
        hash=source.hash,
    )
    return module, parsed.ast.to_dict()


def compile_source(source: SourceFile) -> Module:
    """编译并返回未链接的编译单元（AST 作为独立中间产物另行保存）。"""

    return compile_source_bundle(source)[0]


def assemble_check(
    compiled_modules: list[Module],
    sources: dict[str, SourceFile],
    read_diagnostics: list[Diagnostic],
    resource_files: set[str],
) -> CheckResult:
    """深拷贝编译单元后链接，保证传入的编译缓存不被链接阶段改写。"""

    modules = [copy.deepcopy(module) for module in compiled_modules]
    modules.sort(key=lambda item: item.uri)
    project = link_project(modules, resource_files)
    _fill_positions(project.diagnostics, sources)

    link_by_uri: dict[str, list[Diagnostic]] = {}
    for diagnostic in project.diagnostics:
        if diagnostic.uri is not None:
            link_by_uri.setdefault(diagnostic.uri, []).append(diagnostic)
    for module in modules:
        extra = link_by_uri.get(module.uri, [])
        if extra:
            module.diagnostics = sort_diagnostics(module.diagnostics + extra)

    module_uris = {module.uri for module in modules}
    all_diagnostics = [
        diagnostic
        for module in modules
        for diagnostic in module.diagnostics
    ]
    all_diagnostics.extend(read_diagnostics)
    all_diagnostics.extend(
        diagnostic
        for diagnostic in project.diagnostics
        if diagnostic.uri not in module_uris
    )
    all_diagnostics = sort_diagnostics(all_diagnostics)
    _fill_positions(all_diagnostics, sources)
    summary = {
        "documents": len(modules),
        "errors": sum(1 for item in all_diagnostics if item.severity == "error"),
        "warnings": sum(1 for item in all_diagnostics if item.severity == "warning"),
        "notes": sum(1 for item in all_diagnostics if item.severity == "note"),
        "edits": sum(len(module.doc.edits) for module in modules),
        "edges": len(project.edges),
        "orphans": len(project.orphans),
    }
    return CheckResult(
        modules=modules,
        diagnostics=all_diagnostics,
        summary=summary,
        project=project,
        sources=sources,
    )


def _config_file_and_hash(root: Path, config_path: Path | None) -> tuple[Path | None, str]:
    candidate = Path(config_path).resolve() if config_path is not None else root / "docdev.toml"
    if candidate.is_file():
        try:
            return candidate, hashlib.sha256(candidate.read_bytes()).hexdigest()
        except OSError:
            return None, hashlib.sha256(b"").hexdigest()
    return None, hashlib.sha256(b"").hexdigest()


def compile_project(
    root: Path,
    scope: list[Path] | None = None,
    config_path: Path | None = None,
    exclude_dirs: list[Path] | None = None,
) -> CompilationResult:
    """执行完整发现、逐文件编译与链接；保留未链接的编译单元。"""

    root = root.resolve()
    config = load_config(root, config_path)
    config_file, config_digest = _config_file_and_hash(root, config_path)
    excluded: list[Path] = []
    if config.output.path:
        excluded.append((root / config.output.path).resolve())
    if exclude_dirs:
        excluded.extend(Path(item).resolve() for item in exclude_dirs)
    excluded_tuple = tuple(excluded)
    discovered = discover(root, scope, config.discovery, excluded_tuple)
    all_files = sorted(
        set(discover_all_files(root, excluded_tuple)) | {item.uri for item in discovered}
    )
    resource_files = {uri for uri in all_files if format_for_path(Path(uri)) is None}
    compiled_modules: list[Module] = []
    asts: dict[str, dict[str, Any]] = {}
    read_diagnostics: list[Diagnostic] = []
    sources: dict[str, SourceFile] = {}

    for item in discovered:
        try:
            source = read_source(item.path, item.uri, item.format)
        except OSError as error:
            read_diagnostics.append(
                Diagnostic(
                    code="SRC001",
                    severity="error",
                    message=f"无法读取文件: {error}",
                    uri=item.uri,
                )
            )
            continue
        except UnicodeDecodeError:
            read_diagnostics.append(
                Diagnostic(
                    code="SRC002",
                    severity="error",
                    message="文件不是有效的 UTF-8 文本",
                    uri=item.uri,
                )
            )
            continue
        sources[source.uri] = source
        module, ast = compile_source_bundle(source)
        compiled_modules.append(module)
        asts[source.uri] = ast

    compiled_modules.sort(key=lambda item: item.uri)
    check = assemble_check(
        compiled_modules, sources, read_diagnostics, resource_files
    )
    return CompilationResult(
        check=check,
        compiled_modules=compiled_modules,
        asts=asts,
        discovered=discovered,
        all_files=all_files,
        resource_files=resource_files,
        sources=sources,
        config=config,
        config_file=config_file,
        config_sha256=config_digest,
    )


def run_check(
    root: Path,
    scope: list[Path] | None = None,
    config_path: Path | None = None,
    exclude_dirs: list[Path] | None = None,
) -> CheckResult:
    """对项目或指定范围执行 check，返回模块、项目模型、诊断与汇总。"""

    return compile_project(root, scope, config_path, exclude_dirs).check


def _display_path(path: Path) -> str:
    try:
        return Path(os.path.relpath(path, Path.cwd())).as_posix()
    except ValueError:
        return path.as_posix()


def _site_stats(files: dict[str, str | bytes]) -> tuple[int, int, str]:
    digest = hashlib.sha256()
    total = 0
    for relative in sorted(files):
        value = files[relative]
        data = value if isinstance(value, bytes) else value.encode("utf-8")
        name = relative.encode("utf-8")
        digest.update(len(name).to_bytes(8, "big"))
        digest.update(name)
        digest.update(len(data).to_bytes(8, "big"))
        digest.update(data)
        total += len(data)
    return len(files), total, digest.hexdigest()


def _write_site(path: Path, files: dict[str, str | bytes]) -> None:
    if path.exists() and not path.is_dir():
        raise ConfigError(f"输出路径已存在且不是目录: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.parent / (".docdev-site-" + uuid.uuid4().hex)
    temporary.mkdir()
    backup: Path | None = None
    try:
        for relative in sorted(files):
            target = temporary / relative
            target.parent.mkdir(parents=True, exist_ok=True)
            value = files[relative]
            if isinstance(value, bytes):
                target.write_bytes(value)
            else:
                target.write_text(value, encoding="utf-8", newline="\n")
        if path.exists():
            backup = path.parent / (path.name + ".docdev-old-" + uuid.uuid4().hex)
            os.replace(path, backup)
        try:
            os.replace(temporary, path)
        except BaseException:
            if backup is not None and backup.exists() and not path.exists():
                os.replace(backup, path)
            raise
        if backup is not None:
            shutil.rmtree(backup, ignore_errors=True)
    except BaseException:
        if temporary.exists():
            shutil.rmtree(temporary, ignore_errors=True)
        raise


def _resolve_reading_entry(project: LinkedDocSet, value: str) -> str:
    candidate = value.strip()
    if candidate.startswith("./"):
        candidate = candidate[2:]
    matches: set[str] = set()
    for module in project.documents:
        document_symbol = next(
            (symbol for symbol in module.symbols if symbol.kind == "document"),
            None,
        )
        keys = {module.uri, module.doc.id}
        if document_symbol is not None:
            keys.update(document_symbol.aliases)
        if candidate in keys:
            matches.add(module.uri)
    if not matches:
        raise ConfigError(f"reading_entry 指向不存在的文档: {value}")
    if len(matches) > 1:
        raise ConfigError(f"reading_entry 指向多个文档: {value}")
    return next(iter(matches))


def _looks_like_docdev_site(directory: Path) -> bool:
    manifest = directory / "site.json"
    if not manifest.is_file():
        return False
    try:
        data = json.loads(manifest.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return False
    return (
        isinstance(data, dict)
        and {"schemaVersion", "entry", "documents"} <= set(data)
    )


def _contains_source_documents(directory: Path) -> bool:
    for path in directory.rglob("*"):
        if path.is_file() and format_for_path(path) is not None:
            return True
    return False


def resolve_output_path(root: Path, config: Config, out: Path | str | None) -> Path:
    if out is not None:
        value = Path(out)
        if not value.is_absolute():
            value = Path.cwd() / value
        return value.resolve()
    if config.output.path:
        return (root / config.output.path).resolve()
    return (root / "dist" / "site").resolve()


def validate_output_path(root: Path, output_path: Path) -> None:
    if output_path == root or output_path in root.parents:
        raise ConfigError(f"输出目录不能是项目根或其父目录: {output_path}")
    if output_path.exists():
        if not output_path.is_dir():
            raise ConfigError(f"输出路径已存在且不是目录: {output_path}")
        if not _looks_like_docdev_site(output_path) and _contains_source_documents(
            output_path
        ):
            raise ConfigError(f"输出目录包含源文档: {output_path}")


def run_build(
    root: Path,
    scope: list[Path] | None = None,
    config_path: Path | None = None,
    out: Path | str | None = None,
) -> BuildResult:
    """执行编译并把静态站点、清单、逐文件产物与运行时写入输出目录。"""

    root = root.resolve()
    config = load_config(root, config_path)
    output_path = resolve_output_path(root, config, out)
    validate_output_path(root, output_path)
    compilation = compile_project(root, scope, config_path, [output_path])
    result = compilation.check
    if result.summary["errors"] > 0:
        return BuildResult(check=result)
    reading_uri = None
    if config.output.reading_entry:
        reading_uri = _resolve_reading_entry(result.project, config.output.reading_entry)
    try:
        relative_output = output_path.relative_to(root)
    except ValueError:
        relative_output = None
    if relative_output is not None:
        prefix = relative_output.as_posix().rstrip("/")
        for module in result.project.documents:
            if module.uri == prefix or module.uri.startswith(prefix + "/"):
                raise ConfigError(f"输出目录包含源文档: {output_path}")
    resource_uris = sorted(
        {
            reference.target_uri
            for module in result.project.documents
            for reference in module.references
            if reference.status == "resource" and reference.target_uri
        }
    )
    resource_blobs: dict[str, bytes] = {}
    for uri in resource_uris:
        try:
            resource_blobs[uri] = (root / uri).read_bytes()
        except OSError as error:
            raise ConfigError(f"无法读取资源文件 {uri}: {error}") from error
    fingerprints = scan_input_files(root, compilation.all_files)
    files, _ = render_product(
        compilation=compilation,
        compiled_modules=compilation.compiled_modules,
        fingerprints=fingerprints,
        root=root,
        output_path=output_path,
        scope=scope,
        reading_entry=reading_uri,
        resource_blobs=resource_blobs,
        compiler_fingerprint=compiler_fingerprint(),
    )
    file_count, byte_count, digest = _site_stats(files)
    _write_site(output_path, files)
    return BuildResult(
        check=result,
        artifact_path=output_path,
        artifact_files=file_count,
        artifact_bytes=byte_count,
        artifact_sha256=digest,
    )

