"""运行时增量编译引擎：扫描源文件、复用编译单元、重链接与生成产物。"""

from __future__ import annotations

import hashlib
import json
import os
import threading
import time
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

from .config import Config, ConfigError, load_config
from .diagnostics import sort_diagnostics
from .discovery import discover, discover_all_files, format_for_path
from .driver import (
    CompilationResult,
    _resolve_reading_entry,
    _site_stats,
    assemble_check,
    compile_source_bundle,
    compiler_fingerprint,
)
from .product import (
    AST_MANIFEST,
    COMPILE_MANIFEST,
    PRODUCT_MANIFEST,
    PRODUCT_SCHEMA_VERSION,
    RUNTIME_MANIFEST,
    SOURCE_MANIFEST,
    render_product,
    scan_input_files,
)
from .source import read_source
from ..ir.codec import module_from_dict
from ..ir.model import Diagnostic, Module, SourceFile


class _IncrementalFailure(Exception):
    """增量缓存或产物状态不可信，需要丢弃缓存后全量重编。"""


@dataclass
class SyncReport:
    mode: str
    ok: bool = True
    compiled: list[str] = field(default_factory=list)
    removed: list[str] = field(default_factory=list)
    documents: int = 0
    source_files: int = 0
    errors: int = 0
    warnings: int = 0
    notes: int = 0
    clean_reason: str | None = None
    error: str | None = None
    product_sha256: str | None = None
    product_files: int = 0
    entry: str = "index.html"

    def to_dict(self) -> dict[str, Any]:
        return {
            "ok": self.ok,
            "mode": self.mode,
            "compiled": list(self.compiled),
            "removed": list(self.removed),
            "documents": self.documents,
            "sourceFiles": self.source_files,
            "errors": self.errors,
            "warnings": self.warnings,
            "notes": self.notes,
            "cleanReason": self.clean_reason,
            "error": self.error,
            "productSha256": self.product_sha256,
            "productFiles": self.product_files,
            "entry": self.entry,
        }


@dataclass
class RuntimeState:
    compiler_fingerprint: str
    config_sha256: str
    scope_key: tuple[str, ...]
    modules: dict[str, Module]
    asts: dict[str, dict[str, Any]]
    source_fingerprints: dict[str, str | None]
    product_manifest_sha256: str
    summary: dict[str, Any]
    product_files: int = 0
    entry: str = "index.html"


@dataclass
class _Scan:
    discovered: list
    discovered_by_uri: dict
    all_files: list[str]
    resource_files: set[str]
    fingerprints: dict[str, dict[str, Any]]
    sources: dict[str, SourceFile]
    read_diagnostics: list[Diagnostic]


def _sha256(data: str | bytes) -> str:
    value = data.encode("utf-8") if isinstance(data, str) else data
    return hashlib.sha256(value).hexdigest()


def _config_state(root: Path, config_path: Path | None) -> tuple[Path | None, str]:
    candidate = Path(config_path).resolve() if config_path is not None else root / "docdev.toml"
    if candidate.is_file():
        return candidate, _sha256(candidate.read_bytes())
    return None, _sha256(b"")


def _scope_key(root: Path, scope: list[Path] | None) -> tuple[str, ...]:
    values: list[str] = []
    for item in scope or []:
        path = Path(item).resolve()
        try:
            values.append(path.relative_to(root).as_posix())
        except ValueError:
            values.append(path.as_posix())
    return tuple(sorted(set(values)))


def _fingerprint_summary(entries: list[dict[str, Any]]) -> dict[str, str | None]:
    return {
        str(item["uri"]): item.get("sha256")
        for item in entries
        if isinstance(item, dict) and "uri" in item
    }


def _remove_empty_dirs(directory: Path) -> None:
    for path in sorted(directory.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if path.is_dir():
            try:
                path.rmdir()
            except OSError:
                pass


def write_product_in_place(product_dir: Path, files: dict[str, str | bytes]) -> None:
    """在产物目录内逐文件原子替换，保留运行时进程可继续运行，并清理陈旧文件。"""

    product_dir.mkdir(parents=True, exist_ok=True)
    expected = set(files)
    ordered = sorted(relative for relative in files if relative != PRODUCT_MANIFEST)
    ordered.append(PRODUCT_MANIFEST)
    for relative in ordered:
        target = product_dir / relative
        target.parent.mkdir(parents=True, exist_ok=True)
        value = files[relative]
        data = value if isinstance(value, bytes) else value.encode("utf-8")
        if target.is_file():
            try:
                if target.read_bytes() == data:
                    continue
            except OSError:
                pass
        temporary = target.parent / (target.name + ".docdev-tmp-" + uuid.uuid4().hex)
        try:
            if isinstance(value, bytes):
                temporary.write_bytes(data)
            else:
                temporary.write_text(str(value), encoding="utf-8", newline="\n")
            os.replace(temporary, target)
        finally:
            if temporary.exists():
                temporary.unlink()
    for path in sorted(product_dir.rglob("*"), key=lambda item: len(item.parts), reverse=True):
        if path.is_file():
            relative = path.relative_to(product_dir).as_posix()
            if relative not in expected:
                try:
                    path.unlink()
                except OSError:
                    pass
    _remove_empty_dirs(product_dir)


class RuntimeEngine:
    """产品内的同步引擎；每次同步扫描全部输入 SHA，并发安全。"""

    def __init__(
        self,
        root: Path,
        product_dir: Path,
        config_path: Path | None = None,
        scope: list[Path] | None = None,
        *,
        load_product: bool = True,
    ) -> None:
        self.root = Path(root).resolve()
        self.product_dir = Path(product_dir).resolve()
        self.config_path = Path(config_path).resolve() if config_path is not None else None
        self.scope = [Path(item).resolve() for item in scope] if scope else None
        self.scope_key = _scope_key(self.root, self.scope)
        self.lock = threading.RLock()
        self.entry = "index.html"
        self._sync_count = 0
        self._last_report: SyncReport | None = None
        self._state: RuntimeState | None = None
        self._load_error: str | None = None
        self._config = load_config(self.root, self.config_path)
        self._config_file, self._config_sha = _config_state(self.root, self.config_path)
        if load_product:
            self._restore_state()

    @property
    def last_report(self) -> SyncReport | None:
        return self._last_report

    @property
    def state(self) -> RuntimeState | None:
        return self._state

    def status(self) -> dict[str, Any]:
        with self.lock:
            if self._last_report is not None:
                return self._last_report.to_dict()
            return SyncReport(mode="idle", entry=self.entry).to_dict()

    def _artifact_manifest_digests(self) -> dict[str, str]:
        product_path = self.product_dir / PRODUCT_MANIFEST
        raw = product_path.read_bytes()
        product = json.loads(raw.decode("utf-8"))
        artifacts = product.get("artifacts", {})
        digests: dict[str, str] = {}
        if not isinstance(artifacts, dict) or not artifacts:
            raise _IncrementalFailure("产物清单没有产物条目")
        for key, entry in sorted(artifacts.items()):
            if not isinstance(entry, dict) or "path" not in entry or "sha256" not in entry:
                raise _IncrementalFailure("产物清单缺少 " + key + " 产物")
            path = (self.product_dir / entry["path"]).resolve()
            try:
                path.relative_to(self.product_dir)
            except ValueError as error:
                raise _IncrementalFailure("产物清单路径越界: " + entry["path"]) from error
            if not path.is_file():
                raise _IncrementalFailure("产物清单缺失: " + entry["path"])
            if _sha256(path.read_bytes()) != entry["sha256"]:
                raise _IncrementalFailure("产物哈希不匹配: " + entry["path"])
            digests[key] = entry["sha256"]
        return digests

    def _restore_state(self) -> None:
        self._state = None
        self._load_error = None
        try:
            product_path = self.product_dir / PRODUCT_MANIFEST
            if not product_path.is_file():
                raise _IncrementalFailure("产物总清单不存在")
            raw = product_path.read_bytes()
            product = json.loads(raw.decode("utf-8"))
            if product.get("kind") != "docdev.product" or product.get("schemaVersion") != PRODUCT_SCHEMA_VERSION:
                raise _IncrementalFailure("产物清单类型或版本不匹配")
            self._artifact_manifest_digests()
            runtime_path = self.product_dir / RUNTIME_MANIFEST
            runtime = json.loads(runtime_path.read_text(encoding="utf-8"))
            if runtime.get("kind") != "docdev.runtime":
                raise _IncrementalFailure("运行时清单类型不匹配")
            if runtime.get("compilerFingerprint") != compiler_fingerprint():
                raise _IncrementalFailure("编译器版本或规则版本已变化")
            if runtime.get("configSha256") != self._config_sha:
                raise _IncrementalFailure("配置文件已变化")
            if tuple(runtime.get("scope", [])) != self.scope_key:
                raise _IncrementalFailure("编译范围已变化")
            artifacts = product["artifacts"]
            compile_manifest = json.loads(
                (self.product_dir / artifacts["compile"]["path"]).read_text(encoding="utf-8")
            )
            source_manifest = json.loads(
                (self.product_dir / artifacts["source"]["path"]).read_text(encoding="utf-8")
            )
            ast_manifest = json.loads(
                (self.product_dir / artifacts["ast"]["path"]).read_text(encoding="utf-8")
            )
            if (
                compile_manifest.get("kind") != "docdev.compile"
                or source_manifest.get("kind") != "docdev.source"
                or ast_manifest.get("kind") != "docdev.ast"
            ):
                raise _IncrementalFailure("中间产物清单类型不匹配")
            if compile_manifest.get("sourceManifestSha256") != artifacts["source"]["sha256"]:
                raise _IncrementalFailure("源文件清单摘要不一致")
            if ast_manifest.get("sourceManifestSha256") != artifacts["source"]["sha256"]:
                raise _IncrementalFailure("AST 与源文件清单摘要不一致")
            if compile_manifest.get("astManifestSha256") != artifacts["ast"]["sha256"]:
                raise _IncrementalFailure("AST 清单摘要不一致")
            asts: dict[str, dict[str, Any]] = {}
            ast_entries_by_uri: dict[str, dict[str, Any]] = {}
            for entry in ast_manifest.get("files", []):
                ast_path = (self.product_dir / entry["astPath"]).resolve()
                try:
                    ast_path.relative_to(self.product_dir)
                except ValueError as error:
                    raise _IncrementalFailure("AST 路径越界") from error
                raw_ast = ast_path.read_text(encoding="utf-8")
                if _sha256(raw_ast) != entry.get("astSha256"):
                    raise _IncrementalFailure("AST 内容摘要不一致: " + str(entry.get("uri")))
                ast_unit = json.loads(raw_ast)
                if ast_unit.get("kind") != "docdev.ast-unit" or ast_unit.get("compilerFingerprint") != compiler_fingerprint():
                    raise _IncrementalFailure("AST 单元版本不匹配")
                source_info = ast_unit.get("source", {})
                if source_info.get("uri") != entry.get("uri") or source_info.get("sha256") != entry.get("sha256"):
                    raise _IncrementalFailure("AST 单元与源文件映射不一致")
                asts[str(entry["uri"])] = ast_unit["ast"]
                ast_entries_by_uri[str(entry["uri"])] = entry
            units: dict[str, Module] = {}
            for entry in compile_manifest.get("files", []):
                content_path = (self.product_dir / entry["contentPath"]).resolve()
                try:
                    content_path.relative_to(self.product_dir)
                except ValueError as error:
                    raise _IncrementalFailure("编译单元路径越界") from error
                raw_unit = content_path.read_text(encoding="utf-8")
                if _sha256(raw_unit) != entry.get("contentSha256"):
                    raise _IncrementalFailure("编译单元内容摘要不一致: " + str(entry.get("uri")))
                unit = json.loads(raw_unit)
                if unit.get("kind") != "docdev.compile-unit" or unit.get("compilerFingerprint") != compiler_fingerprint():
                    raise _IncrementalFailure("编译单元版本不匹配")
                module = module_from_dict(unit["module"])
                if module.uri != entry.get("uri") or module.hash != entry.get("sha256"):
                    raise _IncrementalFailure("编译单元与源文件映射不一致")
                ast_info = unit.get("ast", {})
                ast_entry = ast_entries_by_uri.get(str(entry["uri"]))
                if (
                    ast_entry is None
                    or ast_info.get("path") != ast_entry.get("astPath")
                    or ast_info.get("sha256") != ast_entry.get("astSha256")
                    or str(entry["uri"]) not in asts
                ):
                    raise _IncrementalFailure("编译单元缺少匹配的 AST")
                units[module.uri] = module
            source_fingerprints = _fingerprint_summary(source_manifest.get("files", []))
            for uri in units:
                if uri not in source_fingerprints:
                    raise _IncrementalFailure("编译单元缺少源文件指纹: " + uri)
            self._state = RuntimeState(
                compiler_fingerprint=compiler_fingerprint(),
                config_sha256=self._config_sha,
                scope_key=self.scope_key,
                modules=units,
                asts=asts,
                source_fingerprints=source_fingerprints,
                product_manifest_sha256=_sha256(raw),
                summary=dict(product.get("summary", {})),
                product_files=sum(1 for item in self.product_dir.rglob("*") if item.is_file()),
                entry=str(product.get("entry") or "index.html"),
            )
            self.entry = self._state.entry
        except Exception as error:
            self._state = None
            self._load_error = str(error) or type(error).__name__

    def _validate_product_state(self) -> None:
        if self._state is None:
            raise _IncrementalFailure("增量状态不存在")
        product_path = self.product_dir / PRODUCT_MANIFEST
        try:
            raw = product_path.read_bytes()
        except OSError as error:
            raise _IncrementalFailure("产物总清单不可读") from error
        if _sha256(raw) != self._state.product_manifest_sha256:
            raise _IncrementalFailure("产物总清单已变化")
        self._artifact_manifest_digests()

    def _refresh_config(self) -> bool:
        candidate = self.config_path if self.config_path is not None else self.root / "docdev.toml"
        if candidate.is_file():
            digest = _sha256(candidate.read_bytes())
        else:
            digest = _sha256(b"")
        if digest == self._config_sha:
            return False
        self._config = load_config(self.root, self.config_path)
        self._config_file, self._config_sha = _config_state(self.root, self.config_path)
        return True

    def _scan(self) -> _Scan:
        excluded: list[Path] = [self.product_dir]
        if self._config.output.path:
            excluded.append((self.root / self._config.output.path).resolve())
        excluded_tuple = tuple(dict.fromkeys(excluded))
        discovered = discover(self.root, self.scope, self._config.discovery, excluded_tuple)
        all_files = set(discover_all_files(self.root, excluded_tuple))
        all_files.update(item.uri for item in discovered)
        all_files_sorted = sorted(all_files)
        fingerprints = scan_input_files(self.root, all_files_sorted)
        sources: dict[str, SourceFile] = {}
        read_diagnostics: list[Diagnostic] = []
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
        return _Scan(
            discovered=discovered,
            discovered_by_uri={item.uri: item for item in discovered},
            all_files=all_files_sorted,
            resource_files={uri for uri in all_files_sorted if format_for_path(Path(uri)) is None},
            fingerprints=fingerprints,
            sources=sources,
            read_diagnostics=read_diagnostics,
        )

    def _reading_entry(self, check, scope_warning: list[Diagnostic]) -> str | None:
        value = self._config.output.reading_entry
        if not value:
            return None
        try:
            return _resolve_reading_entry(check.project, value)
        except ConfigError as error:
            warning = Diagnostic(
                code="CFG001",
                severity="warning",
                message=f"reading_entry 无法解析，运行时入口回退为项目索引: {error}",
            )
            check.diagnostics = sort_diagnostics([*check.diagnostics, warning])
            check.summary["warnings"] = check.summary.get("warnings", 0) + 1
            return None

    def _resource_blobs(self, check) -> dict[str, bytes]:
        uris = sorted(
            {
                reference.target_uri
                for module in check.project.documents
                for reference in module.references
                if reference.status == "resource" and reference.target_uri
            }
        )
        blobs: dict[str, bytes] = {}
        for uri in uris:
            blobs[uri] = (self.root / uri).read_bytes()
        return blobs

    def _finalize(
        self,
        scan: _Scan,
        units: dict[str, Module],
        asts: dict[str, dict[str, Any]],
        *,
        mode: str,
        compiled: list[str],
        removed: list[str],
        clean_reason: str | None,
    ) -> SyncReport:
        modules = [units[uri] for uri in sorted(units)]
        check = assemble_check(
            modules, scan.sources, scan.read_diagnostics, scan.resource_files
        )
        reading_entry = self._reading_entry(check, [])
        resource_blobs = self._resource_blobs(check)
        compilation = CompilationResult(
            check=check,
            compiled_modules=modules,
            asts=asts,
            discovered=scan.discovered,
            all_files=scan.all_files,
            resource_files=scan.resource_files,
            sources=scan.sources,
            config=self._config,
            config_file=self._config_file,
            config_sha256=self._config_sha,
        )
        files, product = render_product(
            compilation=compilation,
            compiled_modules=modules,
            fingerprints=scan.fingerprints,
            root=self.root,
            output_path=self.product_dir,
            scope=self.scope,
            reading_entry=reading_entry,
            resource_blobs=resource_blobs,
            compiler_fingerprint=compiler_fingerprint(),
        )
        write_product_in_place(self.product_dir, files)
        _, _, tree_sha = _site_stats(files)
        product_sha = _sha256(str(files[PRODUCT_MANIFEST]))
        source_fingerprints = {
            uri: item.get("sha256") for uri, item in scan.fingerprints.items()
        }
        self._state = RuntimeState(
            compiler_fingerprint=compiler_fingerprint(),
            config_sha256=self._config_sha,
            scope_key=self.scope_key,
            modules={module.uri: module for module in modules},
            asts={uri: value for uri, value in asts.items()},
            source_fingerprints=source_fingerprints,
            product_manifest_sha256=product_sha,
            summary=dict(product.get("summary", {})),
            product_files=len(files),
            entry=str(product.get("entry") or "index.html"),
        )
        self._load_error = None
        self.entry = self._state.entry
        report = SyncReport(
            mode=mode,
            ok=True,
            compiled=sorted(compiled),
            removed=sorted(removed),
            documents=int(product.get("summary", {}).get("documents", 0)),
            source_files=int(product.get("summary", {}).get("sourceFiles", len(scan.all_files))),
            errors=check.summary.get("errors", 0),
            warnings=check.summary.get("warnings", 0),
            notes=check.summary.get("notes", 0),
            clean_reason=clean_reason,
            product_sha256=tree_sha,
            product_files=len(files),
            entry=self.entry,
        )
        self._last_report = report
        return report

    def _sync_incremental(self) -> SyncReport:
        if self._state is None:
            raise _IncrementalFailure("增量状态不存在")
        scan = self._scan()
        current_fingerprints = {
            uri: item.get("sha256") for uri, item in scan.fingerprints.items()
        }
        if current_fingerprints == self._state.source_fingerprints:
            state = self._state
            report = SyncReport(
                mode="up_to_date",
                ok=True,
                documents=int(state.summary.get("documents", 0)),
                source_files=int(state.summary.get("sourceFiles", len(scan.all_files))),
                errors=int(state.summary.get("errors", 0)),
                warnings=int(state.summary.get("warnings", 0)),
                notes=int(state.summary.get("notes", 0)),
                product_files=state.product_files,
                product_sha256=None,
                entry=self.entry,
            )
            self._last_report = report
            return report
        cached = self._state.modules
        cached_asts = self._state.asts
        units: dict[str, Module] = {}
        asts: dict[str, dict[str, Any]] = {}
        compiled: list[str] = []
        for item in scan.discovered:
            source = scan.sources.get(item.uri)
            if source is None:
                continue
            previous = cached.get(item.uri)
            if (
                previous is not None
                and previous.hash == source.hash
                and previous.format == source.format
                and item.uri in cached_asts
            ):
                units[item.uri] = previous
                asts[item.uri] = cached_asts[item.uri]
            else:
                module, ast = compile_source_bundle(source)
                units[item.uri] = module
                asts[item.uri] = ast
                compiled.append(item.uri)
        removed = sorted(set(cached) - set(units))
        return self._finalize(
            scan,
            units,
            asts,
            mode="incremental",
            compiled=compiled,
            removed=removed,
            clean_reason=None,
        )

    def _rebuild_all(
        self, reason: str, previous_uris: set[str] | None = None
    ) -> SyncReport:
        scan = self._scan()
        bundles = {
            item.uri: compile_source_bundle(scan.sources[item.uri])
            for item in scan.discovered
            if item.uri in scan.sources
        }
        units = {uri: bundle[0] for uri, bundle in bundles.items()}
        asts = {uri: bundle[1] for uri, bundle in bundles.items()}
        return self._finalize(
            scan,
            units,
            asts,
            mode="clean",
            compiled=sorted(units),
            removed=sorted(set(previous_uris or ()) - set(units)),
            clean_reason=reason,
        )

    def _failure(self, error: Exception | str, clean_reason: str | None = None) -> SyncReport:
        message = str(error) or type(error).__name__
        state = self._state
        report = SyncReport(
            mode="failed",
            ok=False,
            documents=int(state.summary.get("documents", 0)) if state else 0,
            source_files=int(state.summary.get("sourceFiles", 0)) if state else 0,
            errors=int(state.summary.get("errors", 0)) if state else 0,
            warnings=int(state.summary.get("warnings", 0)) if state else 0,
            notes=int(state.summary.get("notes", 0)) if state else 0,
            clean_reason=clean_reason,
            error=message,
            entry=self.entry,
        )
        self._last_report = report
        return report

    def _attempt_clean(
        self, reason: str, previous_uris: set[str] | None = None
    ) -> SyncReport:
        try:
            return self._rebuild_all(reason, previous_uris=previous_uris)
        except Exception as error:
            return self._failure(error, clean_reason=reason)

    def sync(self, force_clean: bool = False) -> SyncReport:
        with self.lock:
            self._sync_count += 1
            if self._state is None:
                reason = "手动 clean" if force_clean else (self._load_error or "增量状态不存在")
                return self._attempt_clean(reason)
            try:
                self._refresh_config()
            except Exception as error:
                return self._failure(error, clean_reason=None)
            if force_clean:
                old_units = set(self._state.modules)
                self._state = None
                return self._attempt_clean("手动 clean", previous_uris=old_units)
            try:
                self._validate_product_state()
            except _IncrementalFailure as error:
                self._state = None
                self._load_error = str(error)
                return self._attempt_clean(str(error))
            except Exception as error:
                self._state = None
                self._load_error = str(error)
                return self._attempt_clean("产物状态校验异常: " + (str(error) or type(error).__name__))
            if self._state.config_sha256 != self._config_sha:
                self._state = None
                return self._attempt_clean("配置文件已变化")
            old_units = set(self._state.modules)
            try:
                return self._sync_incremental()
            except _IncrementalFailure as error:
                self._state = None
                self._load_error = str(error)
                return self._attempt_clean(str(error), previous_uris=old_units)
            except Exception as error:
                self._state = None
                self._load_error = f"{type(error).__name__}: {error}"
                return self._attempt_clean(
                    "增量阶段异常: " + (str(error) or type(error).__name__),
                    previous_uris=old_units,
                )