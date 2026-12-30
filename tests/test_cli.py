from __future__ import annotations

import json
import os
import subprocess
import sys
from pathlib import Path

SRC = str(Path(__file__).resolve().parents[1] / "src")


def run_cli(cwd: Path, *args: str) -> subprocess.CompletedProcess[str]:
    env = dict(os.environ)
    env["PYTHONPATH"] = SRC + os.pathsep + env.get("PYTHONPATH", "")
    return subprocess.run(
        [sys.executable, "-m", "docdev", *args],
        cwd=cwd,
        env=env,
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
    )


def test_clean_project_exits_zero(tmp_path, write_file):
    write_file("README.md", "# Demo\n\n正文。\n")

    result = run_cli(tmp_path, "check")

    assert result.returncode == 0
    assert "checked 1 documents: 0 errors" in result.stdout
    assert result.stderr == ""


def test_broken_local_anchor_exits_one_and_reports_position(tmp_path, write_file):
    write_file("a.md", "# A\n\n[bad](#missing)\n")

    result = run_cli(tmp_path, "check")

    assert result.returncode == 1
    assert "a.md:3:" in result.stdout
    assert "error REF001" in result.stdout

    machine = run_cli(tmp_path, "check", "--json")
    assert machine.returncode == 1
    data = json.loads(machine.stdout)
    assert data["summary"]["errors"] == 1
    diagnostic = data["diagnostics"][0]
    assert diagnostic["code"] == "REF001"
    assert diagnostic["uri"] == "a.md"
    assert diagnostic["line"] == 3
    assert data["documents"][0]["doc"]["title"] == "A"


def test_config_error_exits_two(tmp_path, write_file):
    write_file("docdev.toml", "[unknown]\nx = 1\n")
    write_file("a.md", "# A\n")

    result = run_cli(tmp_path, "check")

    assert result.returncode == 2
    assert "不支持的配置节" in result.stderr


def test_missing_root_exits_two(tmp_path):
    result = run_cli(tmp_path, "check", "--root", str(tmp_path / "missing"))

    assert result.returncode == 2
    assert "项目根目录" in result.stderr


def test_scope_paths_are_relative_to_cwd(tmp_path, write_file):
    write_file("a.md", "# A\n")
    write_file("sub/b.md", "# B\n")

    result = run_cli(tmp_path, "check", "sub", "--json")

    assert result.returncode == 0
    data = json.loads(result.stdout)
    assert data["summary"]["documents"] == 1
    assert data["documents"][0]["uri"] == "sub/b.md"


def test_unsupported_explicit_path_exits_two(tmp_path, write_file):
    write_file("notes.bin", "x")

    result = run_cli(tmp_path, "check", "notes.bin")

    assert result.returncode == 2
    assert "不支持的文档格式" in result.stderr


def test_quiet_suppresses_clean_summary(tmp_path, write_file):
    write_file("a.md", "# A\n")

    result = run_cli(tmp_path, "check", "--quiet")

    assert result.returncode == 0
    assert result.stdout == ""


def test_invalid_utf8_is_reported_in_json(tmp_path, write_file):
    write_file("ok.md", "# OK\n")
    (tmp_path / "bad.md").write_bytes(b"\xff\xfe\x00")

    result = run_cli(tmp_path, "check", "--json")

    assert result.returncode == 1
    data = json.loads(result.stdout)
    assert [item["code"] for item in data["diagnostics"]] == ["SRC002"]
    assert [doc["uri"] for doc in data["documents"]] == ["ok.md"]


def test_no_subcommand_exits_two(tmp_path):
    result = run_cli(tmp_path)

    assert result.returncode == 2
    assert "usage" in result.stdout

def test_cross_document_project_json(tmp_path, write_file):
    write_file("a.md", "# A\\n\\n[b](b.md)\\n")
    write_file("b.md", "# B\\n")

    result = run_cli(tmp_path, "check", "--json")

    assert result.returncode == 0
    data = json.loads(result.stdout)
    assert data["summary"]["edges"] == 1
    assert data["summary"]["orphans"] == 0
    assert data["project"]["edges"][0]["kind"] == "navigates"
    assert data["project"]["orphans"] == []


def test_cross_document_missing_target_exits_one(tmp_path, write_file):
    write_file("a.md", "# A\\n\\n[x](missing.md)\\n")

    result = run_cli(tmp_path, "check")

    assert result.returncode == 1
    assert "error REF002" in result.stdout

def test_build_cli_default_and_json(tmp_path, write_file):
    write_file("a.md", "# A\n\nBody\n")

    result = run_cli(tmp_path, "build")

    assert result.returncode == 0
    assert "built 1 documents" in result.stdout
    assert (tmp_path / "dist" / "site" / "index.html").exists()
    assert (tmp_path / "dist" / "site" / "site.json").exists()

    custom = run_cli(tmp_path, "build", "--out", "custom/site", "--json")
    assert custom.returncode == 0
    data = json.loads(custom.stdout)
    assert "custom/site" in data["artifact"]["path"]
    assert data["artifact"]["files"] > 0
    assert data["artifact"]["bytes"] > 0
    assert len(data["artifact"]["sha256"]) == 64
    assert data["diagnostics"] == []
    assert (tmp_path / "custom" / "site" / "index.html").exists()


def test_build_cli_error_exits_one_without_artifact(tmp_path, write_file):
    write_file("a.md", "# A\n\n[x](missing.md)\n")

    result = run_cli(tmp_path, "build")

    assert result.returncode == 1
    assert "error REF002" in result.stdout
    assert "no artifact written" in result.stdout
    assert not (tmp_path / "dist" / "site").exists()


def test_build_cli_invalid_reading_entry_exits_two(tmp_path, write_file):
    write_file("a.md", "# A\n")
    write_file("docdev.toml", '[output]\nreading_entry = "missing.md"\n')

    result = run_cli(tmp_path, "build")

    assert result.returncode == 2
    assert "reading_entry" in result.stderr
    assert not (tmp_path / "dist" / "site").exists()


def test_build_cli_out_file_exits_two(tmp_path, write_file):
    write_file("a.md", "# A\n")
    (tmp_path / "outfile").write_text("x", encoding="utf-8")

    result = run_cli(tmp_path, "build", "--out", "outfile")

    assert result.returncode == 2
    assert "不是目录" in result.stderr


def test_build_cli_quiet(tmp_path, write_file):
    write_file("a.md", "# A\n")

    result = run_cli(tmp_path, "build", "--quiet")

    assert result.returncode == 0
    assert result.stdout == ""
    assert (tmp_path / "dist" / "site" / "index.html").exists()
