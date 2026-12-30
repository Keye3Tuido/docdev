"""产物内本地索引服务器与刷新增量同步。"""

from __future__ import annotations

import argparse
import json
import mimetypes
import os
import sys
import threading
import webbrowser
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import unquote, urlsplit

from .config import ConfigError, load_config
from .driver import resolve_output_path, validate_output_path
from .incremental import RuntimeEngine, SyncReport
from .product import PRODUCT_MANIFEST, RUNTIME_MANIFEST


def _print_report(report: SyncReport) -> None:
    if report.mode == "failed":
        sys.stdout.write(f"sync failed: {report.error}\n")
        return
    if report.mode == "up_to_date":
        sys.stdout.write(
            f"sync: up-to-date ({report.documents} documents, {report.source_files} source files)\n"
        )
        return
    pieces = [f"compiled {len(report.compiled)}", f"removed {len(report.removed)}"]
    if report.clean_reason:
        pieces.append(f"reason: {report.clean_reason}")
    sys.stdout.write(
        f"sync: {report.mode} ({', '.join(pieces)}; {report.documents} documents, "
        f"{report.source_files} source files)\n"
    )


def _content_type(path: Path) -> str:
    suffix = path.suffix.lower()
    explicit = {
        ".html": "text/html; charset=utf-8",
        ".css": "text/css; charset=utf-8",
        ".js": "text/javascript; charset=utf-8",
        ".json": "application/json; charset=utf-8",
        ".py": "text/plain; charset=utf-8",
        ".md": "text/plain; charset=utf-8",
        ".txt": "text/plain; charset=utf-8",
        ".svg": "image/svg+xml",
    }
    if suffix in explicit:
        return explicit[suffix]
    guessed, _ = mimetypes.guess_type(str(path))
    if guessed and guessed.startswith("text/"):
        return guessed + "; charset=utf-8"
    return guessed or "application/octet-stream"


def _handler_for(engine: RuntimeEngine, quiet: bool):
    class Handler(BaseHTTPRequestHandler):
        server_version = "DocDevRuntime/1"
        protocol_version = "HTTP/1.0"

        def log_message(self, format, *args):
            if not quiet:
                sys.stderr.write("serve: " + (format % args) + "\n")

        def _send(self, status: int, body: bytes, content_type: str, *, headers=None):
            self.send_response(status)
            self.send_header("Content-Type", content_type)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            for key, value in (headers or {}).items():
                self.send_header(key, value)
            self.end_headers()
            if self.command != "HEAD":
                self.wfile.write(body)

        def _json(self, data):
            body = json.dumps(data, ensure_ascii=False, indent=2).encode("utf-8")
            self._send(200, body, "application/json; charset=utf-8")

        def _404(self):
            body = (
                "<!DOCTYPE html><meta charset=\"utf-8\"><title>404 · DocDev</title>"
                "<body><h1>404</h1><p>索引中不存在该页面或文件。</p>"
                "<p><a href=\"/\">返回项目索引</a></p></body>"
            ).encode("utf-8")
            self._send(404, body, "text/html; charset=utf-8")

        def _handle(self):
            parsed = urlsplit(self.path)
            path = unquote(parsed.path)
            if path == "/favicon.ico":
                self._send(204, b"", "image/x-icon")
                return
            if path == "/__docdev/status":
                with engine.lock:
                    self._json(engine.status())
                return
            relative = engine.entry if path in ("", "/") else path.lstrip("/")
            if not relative or relative.endswith("/") or "\x00" in relative:
                self._404()
                return
            sync = relative.lower().endswith(".html")
            with engine.lock:
                if sync:
                    engine.sync()
                target = (engine.product_dir / relative).resolve()
                try:
                    target.relative_to(engine.product_dir)
                except ValueError:
                    target = None
                data = None
                if target is not None and target.is_file():
                    try:
                        data = target.read_bytes()
                    except OSError:
                        data = None
                report = engine.last_report
            if data is None:
                self._404()
                return
            headers = {}
            if report is not None and not report.ok:
                headers["X-DocDev-Sync"] = "failed"
            self._send(200, data, _content_type(target), headers=headers)

        def do_GET(self):
            self._handle()

        def do_HEAD(self):
            self._handle()

    return Handler


class _Server(ThreadingHTTPServer):
    daemon_threads = True
    allow_reuse_address = True


def _bind(handler, host: str, port: int | None):
    if port == 0:
        return _Server((host, 0), handler)
    if port is None:
        last_error = None
        for candidate in range(8765, 8786):
            try:
                return _Server((host, candidate), handler)
            except OSError as error:
                last_error = error
        raise OSError(f"没有可用的本地端口: {last_error}")
    return _Server((host, port), handler)


def serve_http(
    engine: RuntimeEngine,
    *,
    host: str = "127.0.0.1",
    port: int | None = None,
    open_browser: bool = True,
    quiet: bool = False,
) -> int:
    """启动本地服务器；HTML 请求（包括刷新）先执行同步。"""

    server = _bind(_handler_for(engine, quiet), host, port)
    actual_port = server.server_address[1]
    display_host = f"[{host}]" if ":" in host and not host.startswith("[") else host
    base_url = f"http://{display_host}:{actual_port}/"
    sys.stdout.write(f"serving {base_url}index.html (Ctrl+C to stop)\n")
    sys.stdout.flush()
    if open_browser:
        threading.Timer(0.25, lambda: webbrowser.open(base_url + "index.html")).start()
    try:
        server.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
    return 0


def _load_runtime_manifest(product_dir: Path) -> dict:
    path = product_dir / RUNTIME_MANIFEST
    if not path.is_file():
        raise ConfigError(f"运行时清单不存在: {path}")
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as error:
        raise ConfigError(f"无法读取运行时清单: {error}") from error
    if not isinstance(manifest, dict) or manifest.get("kind") != "docdev.runtime":
        raise ConfigError("运行时清单格式无效")
    return manifest


def product_main(product_dir: str | Path, argv: list[str] | None = None) -> int:
    """产物内 serve.py 的入口；默认从运行时清单读取项目根、配置与范围。"""

    product = Path(product_dir).resolve()
    parser = argparse.ArgumentParser(
        prog="serve.py",
        description="启动 DocDev 产物内的本地索引服务器；刷新页面会同步源文件变化。",
    )
    parser.add_argument("--root", metavar="DIR", help="覆盖项目中根目录（默认由产物清单记录）")
    parser.add_argument("--config", metavar="FILE", help="覆盖配置文件路径")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    parser.add_argument("--port", type=int, default=None, help="端口（默认尝试 8765；0 选择空闲端口）")
    parser.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    parser.add_argument("--clean", action="store_true", help="启动时丢弃缓存并全量重编")
    args = parser.parse_args(argv)
    try:
        manifest = _load_runtime_manifest(product)
        if args.root:
            root = Path(args.root).resolve()
        else:
            relative = manifest.get("projectRootRelative")
            if relative is None:
                raise ConfigError("产物未记录项目根目录，请用 --root 指定")
            root = (product / relative).resolve()
        if not root.is_dir():
            raise ConfigError(f"项目根目录不存在: {root}")
        config_path = None
        if args.config:
            config_path = Path(args.config).resolve()
        else:
            relative_config = manifest.get("configRelativeToRoot")
            if relative_config is not None:
                config_path = (root / relative_config).resolve()
            elif manifest.get("configRequired"):
                raise ConfigError("产物构建时使用了外部配置文件，请用 --config 指定")
        scope = [root / item for item in manifest.get("scope", [])] or None
        engine = RuntimeEngine(root, product, config_path=config_path, scope=scope)
        report = engine.sync(force_clean=args.clean)
        _print_report(report)
        if not report.ok and not (product / "index.html").is_file():
            return 2
        return serve_http(
            engine,
            host=args.host,
            port=args.port,
            open_browser=not args.no_open,
            quiet=False,
        )
    except (ConfigError, OSError) as error:
        sys.stderr.write(f"docdev serve: {error}\n")
        return 2


def serve_project(
    root: Path,
    *,
    scope: list[Path] | None = None,
    config_path: Path | None = None,
    out: Path | str | None = None,
    host: str = "127.0.0.1",
    port: int | None = None,
    open_browser: bool = True,
    quiet: bool = False,
    force_clean: bool = False,
) -> int:
    """docdev serve：使用当前安装的编译器构建/加载产物并启动本地服务器。"""

    root = Path(root).resolve()
    config = load_config(root, config_path)
    output_path = resolve_output_path(root, config, out)
    validate_output_path(root, output_path)
    engine = RuntimeEngine(root, output_path, config_path=config_path, scope=scope)
    report = engine.sync(force_clean=force_clean)
    if not quiet:
        _print_report(report)
    if not report.ok and not (output_path / "index.html").is_file():
        return 2
    return serve_http(
        engine,
        host=host,
        port=port,
        open_browser=open_browser,
        quiet=quiet,
    )
