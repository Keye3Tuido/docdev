from __future__ import annotations

import hashlib
import json
import queue
import re
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

from docdev.adapters.driver import run_build
from docdev.adapters.incremental import RuntimeEngine


def read_json(path: Path):
    return json.loads(path.read_text(encoding="utf-8"))


def source_hashes(root: Path, site: Path) -> dict[str, str]:
    return {
        path.relative_to(root).as_posix(): hashlib.sha256(path.read_bytes()).hexdigest()
        for path in root.rglob("*")
        if path.is_file() and site not in path.parents
    }


def test_incremental_add_delete_and_clean_fallback(tmp_path, write_file):
    write_file("README.md", "# Demo\n\n[guide](guide.md)\n")
    write_file("guide.md", "# Guide\n\nInitial.\n")
    result = run_build(tmp_path)
    site = result.artifact_path
    assert site is not None

    engine = RuntimeEngine(tmp_path, site)
    assert engine.state is not None and engine._load_error is None
    initial = engine.sync()
    assert initial.mode == "up_to_date" and initial.ok

    write_file("guide.md", "# Guide\n\nChanged.\n")
    changed = engine.sync()
    assert changed.mode == "incremental" and changed.ok
    assert changed.compiled == ["guide.md"] and changed.removed == []
    assert changed.documents == 2
    compile_manifest = read_json(site / "artifacts/compile/manifest.json")
    entries = {item["uri"]: item for item in compile_manifest["files"]}
    assert entries["guide.md"]["sha256"] == hashlib.sha256(
        (tmp_path / "guide.md").read_bytes()
    ).hexdigest()
    assert "Changed." in (site / "pages/guide.html").read_text(encoding="utf-8")
    assert len(engine.state.asts) == 2

    write_file("extra.md", "# Extra\n\nAdded.\n")
    added = engine.sync()
    assert added.mode == "incremental" and added.compiled == ["extra.md"]
    assert (site / "pages/extra.html").is_file()
    assert "extra.md" in (site / "index.html").read_text(encoding="utf-8")

    (tmp_path / "extra.md").unlink()
    removed = engine.sync()
    assert removed.mode == "incremental" and removed.removed == ["extra.md"]
    assert not (site / "pages/extra.html").exists()
    assert not any(
        path.name.endswith("-extra.md.json")
        for path in (site / "artifacts/compile/files").iterdir()
    )

    stable = source_hashes(tmp_path, site)
    compile_manifest_path = site / "artifacts/compile/manifest.json"
    compile_manifest_path.write_text(
        compile_manifest_path.read_text(encoding="utf-8") + "\n", encoding="utf-8"
    )
    cleaned = engine.sync()
    assert cleaned.mode == "clean" and cleaned.ok
    assert "哈希不匹配" in (cleaned.clean_reason or "")
    assert cleaned.compiled == ["README.md", "guide.md"]
    assert cleaned.removed == []
    assert source_hashes(tmp_path, site) == stable
    assert runtime_product_valid(site)

    fresh = RuntimeEngine(tmp_path, site)
    assert fresh.state is not None
    fresh_report = fresh.sync()
    assert fresh_report.mode == "up_to_date" and fresh_report.ok


def runtime_product_valid(site: Path) -> bool:
    product = read_json(site / "product.json")
    for artifact in product["artifacts"].values():
        path = site / artifact["path"]
        if not path.is_file():
            return False
        if hashlib.sha256(path.read_bytes()).hexdigest() != artifact["sha256"]:
            return False
    return True


def test_runtime_updates_latest_index_when_link_target_is_deleted(tmp_path, write_file):
    write_file("README.md", "# Home\n\n[guide](guide.md)\n")
    write_file("guide.md", "# Guide\n")
    result = run_build(tmp_path)
    site = result.artifact_path
    assert site is not None
    engine = RuntimeEngine(tmp_path, site)
    stable_sources_before_delete = source_hashes(tmp_path, site)
    (tmp_path / "guide.md").unlink()

    report = engine.sync()
    assert report.ok and report.mode == "incremental"
    assert report.removed == ["guide.md"] and report.errors == 1
    readme = (site / "pages/README.html").read_text(encoding="utf-8")
    assert 'class="unresolved-ref"' in readme
    index = (site / "index.html").read_text(encoding="utf-8")
    assert "REF002" in index and "错误 1" in index
    assert not (site / "pages/guide.html").exists()
    report_json = read_json(site / "artifacts/reports/validation.json")
    assert report_json["status"] == "errors"
    assert report_json["summary"]["errors"] == 1
    assert any(
        item["code"] == "REF002" and item["severity"] == "error"
        for item in report_json["diagnostics"]
    )
    assert report_json["byFile"]["README.md"]["errors"] == 1
    remaining = source_hashes(tmp_path, site)
    assert remaining == {
        key: value
        for key, value in stable_sources_before_delete.items()
        if key != "guide.md"
    }


def test_artifact_serves_http_and_refreshes_on_page_request(tmp_path, write_file):
    write_file("README.md", "# Demo\n\nBody one.\n")
    result = run_build(tmp_path)
    site = result.artifact_path
    assert site is not None
    process = subprocess.Popen(
        [sys.executable, str(site / "serve.py"), "--port", "0", "--no-open"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
        encoding="utf-8",
        errors="replace",
    )
    lines: queue.Queue[str] = queue.Queue()

    def pump():
        for line in process.stdout:
            lines.put(line)
        lines.put("")

    threading.Thread(target=pump, daemon=True).start()
    base = None
    logs = []
    try:
        deadline = time.time() + 20
        while time.time() < deadline:
            try:
                line = lines.get(timeout=0.5)
            except queue.Empty:
                continue
            if not line:
                break
            logs.append(line)
            match = re.search(r"(http://\S+)", line)
            if "serving" in line and match:
                base = match.group(1).rsplit("index.html", 1)[0]
                break
        assert base, "server did not start: " + "".join(logs) + process.stderr.read()

        def get(path: str) -> bytes:
            with urllib.request.urlopen(base + path, timeout=15) as response:
                assert response.status == 200
                return response.read()

        assert "项目索引" in get("index.html").decode("utf-8")
        initial = json.loads(get("__docdev/status").decode("utf-8"))
        assert initial["mode"] == "up_to_date" and initial["ok"]

        write_file("README.md", "# Demo\n\nBody two.\n")
        assert "Body two." in get("pages/README.html").decode("utf-8")
        current = json.loads(get("__docdev/status").decode("utf-8"))
        assert current["mode"] == "incremental"
        assert current["compiled"] == ["README.md"]
        assert current["documents"] == 1
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait(timeout=10)


def test_serve_project_bootstraps_product_and_reuses_it(tmp_path, write_file, monkeypatch):
    import docdev.adapters.serve as serve_module

    write_file("README.md", "# Demo\n\nFirst.\n")
    output = tmp_path / "out" / "site"
    calls = []

    def fake_serve_http(engine, **kwargs):
        calls.append(engine)
        return 0

    monkeypatch.setattr(serve_module, "serve_http", fake_serve_http)
    assert serve_module.serve_project(
        tmp_path, out=output, open_browser=False, quiet=True
    ) == 0
    assert (output / "product.json").is_file() and (output / "serve.py").is_file()
    assert calls[0].last_report.mode == "clean"
    assert calls[0].last_report.compiled == ["README.md"]

    write_file("README.md", "# Demo\n\nSecond.\n")
    assert serve_module.serve_project(
        tmp_path, out=output, open_browser=False, quiet=True
    ) == 0
    assert calls[1].last_report.mode == "incremental"
    assert calls[1].last_report.compiled == ["README.md"]
    assert "Second." in (output / "pages/README.html").read_text(encoding="utf-8")

    assert serve_module.serve_project(
        tmp_path, out=output, open_browser=False, quiet=True, force_clean=True
    ) == 0
    assert calls[2].last_report.mode == "clean"
    assert calls[2].last_report.clean_reason == "手动 clean"
