"""docdev 命令行入口。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from . import __version__
from .config import ConfigError
from .diagnostics import format_diagnostic
from .discovery import DiscoveryError
from .driver import run_build, run_check
from .serve import serve_project


def _reconfigure_streams() -> None:
    for stream in (sys.stdout, sys.stderr):
        reconfigure = getattr(stream, "reconfigure", None)
        if reconfigure is None:
            continue
        try:
            reconfigure(encoding="utf-8")
        except Exception:
            pass


def _add_common_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("paths", nargs="*", help="限定编译范围的路径（默认扫描整个项目）")
    parser.add_argument("--root", metavar="DIR", help="项目根目录（默认当前目录）")
    parser.add_argument("--config", metavar="FILE", help="配置文件路径（默认 <root>/docdev.toml）")
    parser.add_argument("--json", action="store_true", help="输出机器可读 JSON")
    parser.add_argument("--quiet", action="store_true", help="不输出汇总")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="docdev", description="DocDev 文档项目编译器")
    parser.add_argument("--version", action="version", version=f"docdev {__version__}")
    subparsers = parser.add_subparsers(dest="command", metavar="COMMAND")
    check = subparsers.add_parser("check", help="发现、规整、链接并验证文档项目")
    _add_common_options(check)
    build = subparsers.add_parser("build", help="构建包含中间产物与可执行运行时的站点产物")
    _add_common_options(build)
    build.add_argument("--out", metavar="DIR", help="输出产物目录（默认 dist/site）")
    serve = subparsers.add_parser(
        "serve", help="启动产物内本地服务器；刷新页面时同步源文件变化"
    )
    serve.add_argument("paths", nargs="*", help="限定编译范围的路径（默认扫描整个项目）")
    serve.add_argument("--root", metavar="DIR", help="项目根目录（默认当前目录）")
    serve.add_argument("--config", metavar="FILE", help="配置文件路径（默认 <root>/docdev.toml）")
    serve.add_argument("--out", metavar="DIR", help="产物目录（默认 dist/site）")
    serve.add_argument("--host", default="127.0.0.1", help="监听地址（默认 127.0.0.1）")
    serve.add_argument("--port", type=int, default=None, help="端口（默认尝试 8765；0 选择空闲端口）")
    serve.add_argument("--no-open", action="store_true", help="不自动打开浏览器")
    serve.add_argument("--clean", action="store_true", help="启动时丢弃缓存并全量重编")
    serve.add_argument("--quiet", action="store_true", help="不输出同步摘要")
    return parser


def main(argv: list[str] | None = None) -> int:
    _reconfigure_streams()
    parser = build_parser()
    args = parser.parse_args(argv)
    if args.command not in ("check", "build", "serve"):
        parser.print_help()
        return 2
    if args.command == "serve":
        try:
            root = Path(args.root).resolve() if args.root else Path.cwd().resolve()
            config_path = Path(args.config).resolve() if args.config else None
            scope = [Path(item).resolve() for item in args.paths] if args.paths else None
            return serve_project(
                root,
                scope=scope,
                config_path=config_path,
                out=args.out,
                host=args.host,
                port=args.port,
                open_browser=not args.no_open,
                quiet=args.quiet,
                force_clean=args.clean,
            )
        except (ConfigError, DiscoveryError, OSError) as error:
            sys.stderr.write(f"docdev: {error}\n")
            return 2
        except Exception as error:
            sys.stderr.write(f"docdev: 内部错误: {type(error).__name__}: {error}\n")
            return 2
    build_result = None
    try:
        root = Path(args.root).resolve() if args.root else Path.cwd().resolve()
        config_path = Path(args.config).resolve() if args.config else None
        scope = [Path(item).resolve() for item in args.paths] if args.paths else None
        if args.command == "check":
            result = run_check(root, scope, config_path)
        else:
            out = Path(args.out).resolve() if args.out else None
            build_result = run_build(root, scope, config_path, out)
            result = build_result.check
    except (ConfigError, DiscoveryError) as error:
        sys.stderr.write(f"docdev: {error}\n")
        return 2
    except Exception as error:
        sys.stderr.write(f"docdev: 内部错误: {type(error).__name__}: {error}\n")
        return 2
    if args.json:
        payload = build_result.to_dict() if build_result is not None else result.to_dict()
        sys.stdout.write(json.dumps(payload, ensure_ascii=False, indent=2) + "\n")
    else:
        for diagnostic in result.diagnostics:
            sys.stdout.write(format_diagnostic(diagnostic) + "\n")
        if not args.quiet:
            summary = result.summary
            if build_result is None:
                sys.stdout.write(
                    f"checked {summary['documents']} documents: {summary['errors']} errors, "
                    f"{summary['warnings']} warnings, {summary['notes']} notes, "
                    f"{summary['edits']} edits\n"
                )
            elif build_result.artifact_path is None:
                sys.stdout.write(
                    f"build failed: {summary['errors']} errors, no artifact written\n"
                )
            else:
                artifact = build_result.to_dict()["artifact"]
                sys.stdout.write(
                    f"built {summary['documents']} documents -> {artifact['path']} "
                    f"({artifact['files']} files, {artifact['bytes']} bytes, "
                    f"{summary['edges']} edges, {summary['orphans']} orphans)\n"
                )
    return 1 if result.summary["errors"] else 0
