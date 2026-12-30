"""可选的 docdev.toml 配置。"""

from __future__ import annotations

import re
import tomllib
from pathlib import Path


class ConfigError(Exception):
    """配置缺失、不可读或不合 schema。"""


def _glob_to_regex(pattern: str) -> re.Pattern[str]:
    pattern = pattern.replace("\\", "/")
    if "/" not in pattern:
        pattern = "**/" + pattern
    out: list[str] = ["^"]
    index = 0
    while index < len(pattern):
        char = pattern[index]
        if char == "*":
            if index + 1 < len(pattern) and pattern[index + 1] == "*":
                index += 2
                if index < len(pattern) and pattern[index] == "/":
                    out.append("(?:.*/)?")
                    index += 1
                else:
                    out.append(".*")
                continue
            out.append("[^/]*")
        elif char == "?":
            out.append("[^/]")
        elif char == "[":
            end = pattern.find("]", index + 1)
            if end == -1:
                out.append(re.escape(char))
            else:
                out.append(pattern[index : end + 1])
                index = end
        else:
            out.append(re.escape(char))
        index += 1
    out.append("$")
    return re.compile("".join(out))


class DiscoveryConfig:
    """include/exclude 模式按项目相对 POSIX 路径匹配。"""

    def __init__(self, include: tuple[str, ...] = (), exclude: tuple[str, ...] = ()) -> None:
        self.include = tuple(include)
        self.exclude = tuple(exclude)
        self._include = tuple(_glob_to_regex(pattern) for pattern in self.include)
        self._exclude = tuple(_glob_to_regex(pattern) for pattern in self.exclude)

    def matches(self, uri: str) -> bool:
        if self._include and not any(pattern.match(uri) for pattern in self._include):
            return False
        if any(pattern.match(uri) for pattern in self._exclude):
            return False
        return True


class OutputConfig:
    def __init__(self, path: str | None = None, reading_entry: str | None = None) -> None:
        self.path = path
        self.reading_entry = reading_entry


class Config:
    def __init__(
        self,
        discovery: DiscoveryConfig | None = None,
        output: OutputConfig | None = None,
    ) -> None:
        self.discovery = discovery or DiscoveryConfig()
        self.output = output or OutputConfig()


def _string_list(table: dict, key: str, section: str) -> list[str]:
    value = table.get(key, [])
    if not isinstance(value, list) or not all(isinstance(item, str) for item in value):
        raise ConfigError(f"[{section}] {key} 必须是字符串列表")
    return list(value)


def _optional_string(table: dict, key: str, section: str) -> str | None:
    value = table.get(key)
    if value is None:
        return None
    if not isinstance(value, str) or not value.strip():
        raise ConfigError(f"[{section}] {key} 必须是非空字符串")
    return value.strip()


def load_config(root: Path, config_path: Path | None = None) -> Config:
    path = config_path if config_path is not None else root / "docdev.toml"
    if not path.exists():
        if config_path is not None:
            raise ConfigError(f"配置文件不存在: {path}")
        return Config()
    try:
        data = tomllib.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, tomllib.TOMLDecodeError) as error:
        raise ConfigError(f"无法读取配置 {path}: {error}") from error
    unknown = sorted(set(data) - {"discovery", "output"})
    if unknown:
        raise ConfigError(f"不支持的配置节: {', '.join(unknown)}")
    discovery = data.get("discovery", {})
    if not isinstance(discovery, dict):
        raise ConfigError("[discovery] 必须是表")
    unknown_keys = sorted(set(discovery) - {"include", "exclude"})
    if unknown_keys:
        raise ConfigError(f"[discovery] 不支持的键: {', '.join(unknown_keys)}")
    output = data.get("output", {})
    if not isinstance(output, dict):
        raise ConfigError("[output] 必须是表")
    unknown_output = sorted(set(output) - {"path", "reading_entry"})
    if unknown_output:
        raise ConfigError(f"[output] 不支持的键: {', '.join(unknown_output)}")
    return Config(
        DiscoveryConfig(
            include=tuple(_string_list(discovery, "include", "discovery")),
            exclude=tuple(_string_list(discovery, "exclude", "discovery")),
        ),
        OutputConfig(
            path=_optional_string(output, "path", "output"),
            reading_entry=_optional_string(output, "reading_entry", "output"),
        ),
    )
