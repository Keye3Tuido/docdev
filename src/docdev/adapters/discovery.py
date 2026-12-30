"""文档发现：默认扫描项目内全部受支持的文档。"""

from __future__ import annotations

import os
import unicodedata
from dataclasses import dataclass
from pathlib import Path

from .config import DiscoveryConfig

SUPPORTED_EXTENSIONS: dict[str, str] = {
    ".md": "markdown",
    ".markdown": "markdown",
    ".json": "json",
    ".yaml": "yaml",
    ".yml": "yaml",
    ".txt": "text",
}

IGNORED_DIRS: frozenset[str] = frozenset(
    {
        ".git",
        ".hg",
        ".svn",
        "node_modules",
        ".venv",
        "venv",
        "__pycache__",
        ".docdev",
        ".pytest_cache",
        ".mypy_cache",
        ".ruff_cache",
        ".tox",
        ".nox",
        ".cache",
        ".cleararch",
        ".doc-forest",
        ".agents",
        ".vscode",
        ".idea",
        "build",
        "dist",
    }
)


class DiscoveryError(Exception):
    """发现范围或路径参数无效。"""


@dataclass(frozen=True)
class DiscoveredFile:
    path: Path
    uri: str
    format: str


def format_for_path(path: Path) -> str | None:
    return SUPPORTED_EXTENSIONS.get(path.suffix.lower())


def _uri_for(root: Path, path: Path) -> str:
    relative = path.relative_to(root).as_posix()
    return unicodedata.normalize("NFC", relative)


def _is_within(path: Path, directory: Path) -> bool:
    try:
        path.resolve().relative_to(directory.resolve())
        return True
    except ValueError:
        return False


def _walk(
    base: Path,
    root: Path,
    config: DiscoveryConfig,
    found: dict[str, DiscoveredFile],
    exclude_dirs: tuple[Path, ...] = (),
) -> None:
    for dirpath, dirnames, filenames in os.walk(base):
        current = Path(dirpath)
        if any(_is_within(current, item) for item in exclude_dirs):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(name for name in dirnames if name not in IGNORED_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            if exclude_dirs and any(_is_within(path, item) for item in exclude_dirs):
                continue
            format_name = format_for_path(path)
            if format_name is None:
                continue
            try:
                uri = _uri_for(root, path)
            except ValueError:
                continue
            if not config.matches(uri):
                continue
            found.setdefault(uri, DiscoveredFile(path=path, uri=uri, format=format_name))


def discover(
    root: Path,
    scope: list[Path] | None,
    config: DiscoveryConfig,
    exclude_dirs: tuple[Path, ...] = (),
) -> list[DiscoveredFile]:
    """发现文档。

    * 未给出 scope 时递归扫描项目根，跳过默认忽略目录；
    * scope 中的文件或目录限定本次编译范围，路径必须位于项目根内；
    * 结果按规范化 URI 排序。
    """

    root = root.resolve()
    if not root.is_dir():
        raise DiscoveryError(f"项目根目录不存在或不是目录: {root}")
    excluded = tuple(Path(item).resolve() for item in exclude_dirs)
    found: dict[str, DiscoveredFile] = {}
    if not scope:
        _walk(root, root, config, found, excluded)
    else:
        for raw_path in scope:
            path = Path(raw_path).resolve()
            try:
                path.relative_to(root)
            except ValueError as error:
                raise DiscoveryError(f"路径不在项目根内: {path}") from error
            if not path.exists():
                raise DiscoveryError(f"路径不存在: {path}")
            if path.is_file():
                if excluded and any(_is_within(path, item) for item in excluded):
                    continue
                format_name = format_for_path(path)
                if format_name is None:
                    raise DiscoveryError(f"不支持的文档格式: {path}")
                uri = _uri_for(root, path)
                if config.matches(uri):
                    found.setdefault(uri, DiscoveredFile(path=path, uri=uri, format=format_name))
            elif path.is_dir():
                if excluded and any(_is_within(path, item) for item in excluded):
                    continue
                _walk(path, root, config, found, excluded)
            else:
                raise DiscoveryError(f"路径既不是文件也不是目录: {path}")
    return sorted(found.values(), key=lambda item: item.uri)


def discover_all_files(
    root: Path, exclude_dirs: tuple[Path, ...] = ()
) -> list[str]:
    """列出项目根下所有文件（忽略工具/缓存/输出目录），用于资源解析。"""

    root = root.resolve()
    excluded = tuple(Path(item).resolve() for item in exclude_dirs)
    found: list[str] = []
    for dirpath, dirnames, filenames in os.walk(root):
        current = Path(dirpath)
        if any(_is_within(current, item) for item in excluded):
            dirnames[:] = []
            continue
        dirnames[:] = sorted(name for name in dirnames if name not in IGNORED_DIRS)
        for filename in sorted(filenames):
            path = Path(dirpath) / filename
            try:
                found.append(_uri_for(root, path))
            except ValueError:
                continue
    return sorted(found)
