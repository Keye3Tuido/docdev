from __future__ import annotations

from pathlib import Path

import pytest

from docdev.adapters.config import ConfigError, DiscoveryConfig, load_config
from docdev.adapters.discovery import DiscoveryError, discover


def test_default_discovery_scans_all_markdown_and_ignores_tool_dirs(tmp_path, write_file):
    write_file("README.md", "# Root\n")
    write_file("docs/guide.md", "# Guide\n")
    write_file("docs/deep/notes.markdown", "# Notes\n")
    write_file("node_modules/pkg/README.md", "# dep\n")
    write_file(".git/README.md", "# git\n")
    write_file(".docdev/cache.md", "# cache\n")
    write_file(".pytest_cache/README.md", "# pytest cache\n")
    write_file(".mypy_cache/notes.md", "# mypy cache\n")
    write_file("dist/out.md", "# out\n")
    write_file("notes.bin", "not a doc")

    found = discover(tmp_path, None, DiscoveryConfig())

    assert [item.uri for item in found] == [
        "README.md",
        "docs/deep/notes.markdown",
        "docs/guide.md",
    ]
    assert [item.format for item in found] == ["markdown", "markdown", "markdown"]


def test_scope_limits_to_file_or_directory(tmp_path, write_file):
    single = write_file("a.md", "# A\n")
    write_file("docs/b.md", "# B\n")
    write_file("docs/c.md", "# C\n")

    assert [item.uri for item in discover(tmp_path, [single], DiscoveryConfig())] == ["a.md"]
    assert [item.uri for item in discover(tmp_path, [tmp_path / "docs"], DiscoveryConfig())] == [
        "docs/b.md",
        "docs/c.md",
    ]


def test_scope_rejects_unsupported_missing_and_outside_paths(tmp_path, write_file):
    write_file("a.bin", "x")
    write_file("a.md", "# A\n")
    outside = tmp_path / "outside.md"
    outside.write_text("# Outside\n", encoding="utf-8")
    project = tmp_path / "project"
    project.mkdir()
    (project / "inner.md").write_text("# Inner\n", encoding="utf-8")

    with pytest.raises(DiscoveryError):
        discover(tmp_path, [tmp_path / "a.bin"], DiscoveryConfig())
    with pytest.raises(DiscoveryError):
        discover(tmp_path, [tmp_path / "missing.md"], DiscoveryConfig())
    with pytest.raises(DiscoveryError):
        discover(project, [outside], DiscoveryConfig())
    with pytest.raises(DiscoveryError):
        discover(project, [project / "a.md"], DiscoveryConfig())


def test_config_include_exclude(tmp_path, write_file):
    write_file("README.md", "# R\n")
    write_file("docs/a.md", "# A\n")
    write_file("docs/draft.md", "# D\n")
    write_file("guides/b.md", "# B\n")
    write_file(
        "docdev.toml",
        '[discovery]\ninclude = ["docs/**", "guides/*.md"]\nexclude = ["docs/draft.md"]\n',
    )

    config = load_config(tmp_path)
    found = discover(tmp_path, None, config.discovery)

    assert [item.uri for item in found] == ["docs/a.md", "guides/b.md"]


def test_config_errors(tmp_path, write_file):
    write_file("docdev.toml", "[discovery]\ninclude = 'docs'\n")
    with pytest.raises(ConfigError):
        load_config(tmp_path)

    write_file("docdev.toml", "[other]\nx = 1\n")
    with pytest.raises(ConfigError):
        load_config(tmp_path)

    write_file("docdev.toml", "[discovery]\nunknown = []\n")
    with pytest.raises(ConfigError):
        load_config(tmp_path)

    with pytest.raises(ConfigError):
        load_config(tmp_path, tmp_path / "missing.toml")


def test_pattern_without_slash_matches_basename_anywhere():
    config = DiscoveryConfig(exclude=("draft.md",))
    assert config.matches("draft.md") is False
    assert config.matches("docs/draft.md") is False
    assert config.matches("docs/final.md") is True

def test_output_config_parsing_and_errors(tmp_path, write_file):
    write_file(
        "docdev.toml",
        '[output]\npath = "dist/site"\nreading_entry = "README.md"\n',
    )
    config = load_config(tmp_path)
    assert (config.output.path, config.output.reading_entry) == (
        "dist/site",
        "README.md",
    )

    write_file("docdev.toml", "[output]\npath = 3\n")
    with pytest.raises(ConfigError):
        load_config(tmp_path)

    write_file("docdev.toml", "[output]\nunknown = 'x'\n")
    with pytest.raises(ConfigError):
        load_config(tmp_path)
