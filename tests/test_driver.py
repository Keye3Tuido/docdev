from __future__ import annotations

import json

from docdev.adapters.driver import run_check


def test_zero_config_scan_and_stability(tmp_path, write_file):
    write_file("README.md", "# R\n")
    write_file("docs/a.md", "# A\n\n### 跳\n\n[x](#跳)\n")
    write_file("notes.bin", "ignored")

    result = run_check(tmp_path)

    assert [module.uri for module in result.modules] == ["README.md", "docs/a.md"]
    assert result.summary["documents"] == 2
    assert result.summary["errors"] == 0
    assert result.summary["edits"] > 0
    first = json.dumps(result.to_dict(), ensure_ascii=False)
    second = json.dumps(run_check(tmp_path).to_dict(), ensure_ascii=False)
    assert first == second


def test_orphan_documents_are_still_compiled(tmp_path, write_file):
    write_file("a.md", "# A\n")
    write_file("b.md", "# B\n")

    result = run_check(tmp_path)

    assert [module.uri for module in result.modules] == ["a.md", "b.md"]


def test_scope_limits_compilation(tmp_path, write_file):
    write_file("a.md", "# A\n")
    write_file("docs/b.md", "# B\n")

    result = run_check(tmp_path, [tmp_path / "docs"])

    assert [module.uri for module in result.modules] == ["docs/b.md"]
    assert result.summary["documents"] == 1


def test_config_exclude_is_applied(tmp_path, write_file):
    write_file("docdev.toml", '[discovery]\nexclude = ["docs/draft.md"]\n')
    write_file("docs/ok.md", "# O\n")
    write_file("docs/draft.md", "# D\n")

    result = run_check(tmp_path)

    assert [module.uri for module in result.modules] == ["docs/ok.md"]


def test_invalid_utf8_is_a_file_error_and_other_docs_continue(tmp_path, write_file):
    write_file("ok.md", "# OK\n")
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe\x00")

    result = run_check(tmp_path)

    assert [module.uri for module in result.modules] == ["ok.md"]
    errors = [item for item in result.diagnostics if item.severity == "error"]
    assert [item.code for item in errors] == ["SRC002"]
    assert errors[0].uri == "bad.md"
    assert result.summary["errors"] == 1


def test_diagnostic_positions_are_filled(tmp_path, write_file):
    write_file("a.md", "# A\n\n[x](#missing)\n")

    result = run_check(tmp_path)

    diagnostic = result.diagnostics[0]
    assert (diagnostic.code, diagnostic.severity, diagnostic.line, diagnostic.col) == (
        "REF001",
        "error",
        3,
        1,
    )
