"""诊断的排序与文本格式化。"""

from __future__ import annotations

from ..ir.model import Diagnostic


def sort_diagnostics(diagnostics: list[Diagnostic]) -> list[Diagnostic]:
    return sorted(
        diagnostics,
        key=lambda item: (
            item.uri or "",
            item.start if item.start is not None else -1,
            item.code,
            item.message,
        ),
    )


def format_diagnostic(diagnostic: Diagnostic) -> str:
    if diagnostic.uri:
        location = diagnostic.uri
        if diagnostic.line is not None:
            location += f":{diagnostic.line}:{diagnostic.col}"
        return f"{location}: {diagnostic.severity} {diagnostic.code} {diagnostic.message}"
    return f"{diagnostic.severity} {diagnostic.code} {diagnostic.message}"
