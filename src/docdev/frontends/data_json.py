"""JSON 前端：保留键顺序、重复键、标量原文与类型。"""

from __future__ import annotations

import json
import re

from ..ir.model import AstNode, DocumentAst, SourceFile, make_diagnostic
from .base import ParseResult

_NUMBER = re.compile(r"-?(?:0|[1-9][0-9]*)(?:\.[0-9]+)?(?:[eE][+-]?[0-9]+)?")
_WS = " \t\r\n"
_MAX_DEPTH = 200


def _skip_ws(text: str, index: int) -> int:
    while index < len(text) and text[index] in _WS:
        index += 1
    return index


def _error(position: int, message: str) -> None:
    raise ValueError((position, message))


def _parse_string(text: str, index: int) -> tuple[str, int]:
    cursor = index + 1
    while cursor < len(text):
        char = text[cursor]
        if char == "\\":
            cursor += 2
            continue
        if char == '"':
            try:
                value = json.loads(text[index : cursor + 1])
            except json.JSONDecodeError as error:
                _error(index + error.pos, f"无效字符串: {error.msg}")
            return value, cursor + 1
        if ord(char) < 0x20:
            _error(cursor, "字符串包含未转义控制字符")
        cursor += 1
    _error(index, "字符串未闭合")


def _scalar(kind: str, value: str) -> dict:
    return {"kind": "scalar", "type": kind, "value": value}


def _parse_value(text: str, index: int, depth: int, issues: list):
    index = _skip_ws(text, index)
    if index >= len(text):
        _error(index, "JSON 值缺失")
    char = text[index]
    if char == "{":
        return _parse_object(text, index, depth, issues)
    if char == "[":
        return _parse_array(text, index, depth, issues)
    if char == '"':
        value, end = _parse_string(text, index)
        return _scalar("string", value), end
    for literal, kind in (("true", "boolean"), ("false", "boolean"), ("null", "null")):
        if text.startswith(literal, index):
            return _scalar(kind, literal), index + len(literal)
    match = _NUMBER.match(text, index)
    if match:
        return _scalar("number", match.group(0)), match.end()
    _error(index, f"无法识别的 JSON 值: {char!r}")


def _parse_object(text: str, index: int, depth: int, issues: list):
    if depth >= _MAX_DEPTH:
        _error(index, "JSON 嵌套过深")
    index = _skip_ws(text, index + 1)
    entries = []
    seen: set[str] = set()
    if index < len(text) and text[index] == "}":
        return {"kind": "object", "entries": entries}, index + 1
    while True:
        index = _skip_ws(text, index)
        if index >= len(text) or text[index] != '"':
            _error(index, "对象的键必须是字符串")
        key_start = index
        key, index = _parse_string(text, index)
        if key in seen:
            issues.append((key_start, f"JSON 对象存在重复键: {key}"))
        seen.add(key)
        index = _skip_ws(text, index)
        if index >= len(text) or text[index] != ":":
            _error(index, "对象缺少冒号")
        value, index = _parse_value(text, index + 1, depth + 1, issues)
        entries.append({"key": _scalar("string", key), "value": value})
        index = _skip_ws(text, index)
        if index < len(text) and text[index] == ",":
            index = _skip_ws(text, index + 1)
            if index < len(text) and text[index] == "}":
                _error(index, "对象末尾多余逗号")
            continue
        if index < len(text) and text[index] == "}":
            return {"kind": "object", "entries": entries}, index + 1
        _error(index, "对象缺少逗号或右花括号")


def _parse_array(text: str, index: int, depth: int, issues: list):
    if depth >= _MAX_DEPTH:
        _error(index, "JSON 嵌套过深")
    index = _skip_ws(text, index + 1)
    items = []
    if index < len(text) and text[index] == "]":
        return {"kind": "array", "items": items}, index + 1
    while True:
        value, index = _parse_value(text, index, depth + 1, issues)
        items.append(value)
        index = _skip_ws(text, index)
        if index < len(text) and text[index] == ",":
            index = _skip_ws(text, index + 1)
            if index < len(text) and text[index] == "]":
                _error(index, "数组末尾多余逗号")
            continue
        if index < len(text) and text[index] == "]":
            return {"kind": "array", "items": items}, index + 1
        _error(index, "数组缺少逗号或右方括号")


def parse_json(source: SourceFile) -> ParseResult:
    text = source.text
    notes = []
    try:
        start = _skip_ws(text, 0)
        if start >= len(text):
            _error(0, "JSON 文件为空")
        issues: list = []
        tree, end = _parse_value(text, start, 0, issues)
        trailing = _skip_ws(text, end)
        if trailing != len(text):
            _error(trailing, "JSON 值后存在多余内容")
        for position, message in issues:
            notes.append(
                make_diagnostic(source, "DATA003", "warning", message, position, position)
            )
        node = AstNode(
            kind="data",
            attrs={"format": "json", "tree": tree, "raw": text},
            children=[],
            span=source.span(0, len(text)),
            raw=text,
        )
        return ParseResult(ast=DocumentAst([node]), diagnostics=notes)
    except ValueError as error:
        position = 0
        message = "JSON 解析失败"
        args = error.args
        if len(args) == 1 and isinstance(args[0], tuple) and len(args[0]) == 2:
            position, message = args[0]
        position = max(0, min(int(position), len(text)))
        notes.append(
            make_diagnostic(
                source,
                "DATA001",
                "warning",
                f"JSON 解析失败，按文本保留: {message}",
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
