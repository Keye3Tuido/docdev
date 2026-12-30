"""YAML 前端：使用 PyYAML 的节点树保留顺序、键、标签与标量原文。"""

from __future__ import annotations

from ..ir.model import AstNode, DocumentAst, SourceFile, make_diagnostic
from .base import ParseResult

try:
    import yaml
    from yaml.nodes import MappingNode, ScalarNode, SequenceNode
except ImportError:  # pragma: no cover - declared dependency is expected
    yaml = None
    MappingNode = ScalarNode = SequenceNode = ()

_MAX_DEPTH = 200
_TYPES = {
    "str": "string",
    "int": "integer",
    "float": "float",
    "bool": "boolean",
    "null": "null",
    "timestamp": "timestamp",
    "binary": "binary",
    "merge": "merge",
    "seq": "array",
    "map": "object",
    "set": "object",
    "omap": "object",
    "pairs": "array",
}


def _type_name(tag) -> str:
    suffix = str(tag).rsplit(":", 1)[-1]
    return _TYPES.get(suffix, suffix)


def _convert(node, depth: int, active: frozenset):
    if node is None:
        return {"kind": "scalar", "type": "null", "value": ""}
    if depth >= _MAX_DEPTH:
        return {"kind": "scalar", "type": "truncated", "value": "(嵌套过深)"}
    if isinstance(node, ScalarNode):
        return {
            "kind": "scalar",
            "type": _type_name(node.tag),
            "value": node.value,
        }
    node_id = id(node)
    if node_id in active:
        return {"kind": "scalar", "type": "recursive", "value": "(递归引用)"}
    next_active = active | {node_id}
    if isinstance(node, SequenceNode):
        return {
            "kind": "array",
            "items": [
                _convert(item, depth + 1, next_active) for item in node.value
            ],
        }
    if isinstance(node, MappingNode):
        return {
            "kind": "object",
            "entries": [
                {
                    "key": _convert(key, depth + 1, next_active),
                    "value": _convert(value, depth + 1, next_active),
                }
                for key, value in node.value
            ],
        }
    return {"kind": "scalar", "type": "unknown", "value": str(node)}


def _raw_result(source: SourceFile, notes: list, message: str) -> ParseResult:
    notes.append(
        make_diagnostic(source, "DATA002", "warning", message, 0, 0)
    )
    node = AstNode(
        kind="raw",
        attrs={"raw": source.text},
        children=[],
        span=source.span(0, len(source.text)),
        raw=source.text,
    )
    return ParseResult(ast=DocumentAst([node]), diagnostics=notes)


def parse_yaml(source: SourceFile) -> ParseResult:
    text = source.text
    notes: list = []
    if yaml is None:
        return _raw_result(source, notes, "YAML 解析器不可用，按文本保留")
    try:
        nodes = list(yaml.compose_all(text, Loader=yaml.SafeLoader))
        trees = [_convert(node, 0, frozenset()) for node in nodes]
        if not trees:
            tree = {"kind": "scalar", "type": "null", "value": ""}
        elif len(trees) == 1:
            tree = trees[0]
        else:
            tree = {"kind": "documents", "items": trees}
        node = AstNode(
            kind="data",
            attrs={"format": "yaml", "tree": tree, "raw": text},
            children=[],
            span=source.span(0, len(text)),
            raw=text,
        )
        return ParseResult(ast=DocumentAst([node]), diagnostics=notes)
    except Exception as error:
        mark = getattr(error, "problem_mark", None)
        position = getattr(mark, "index", 0) or 0
        message = getattr(error, "problem", None) or str(error) or "语法错误"
        position = max(0, min(int(position), len(text)))
        notes.append(
            make_diagnostic(
                source,
                "DATA002",
                "warning",
                f"YAML 解析失败，按文本保留: {message}",
                position,
                position,
            )
        )
        node = AstNode(
            kind="raw",
            attrs={"raw": text},
            children=[],
            span=source.span(0, len(text)),
            raw=text,
        )
        return ParseResult(ast=DocumentAst([node]), diagnostics=notes)
