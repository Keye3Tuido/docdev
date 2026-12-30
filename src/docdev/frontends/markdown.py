"""Markdown 无损前端（轻量扫描器）。

覆盖 front matter、ATX 标题、围栏代码、表格、列表、引用、包含与 Raw 兜底，
并提取内联链接、图片和链接关系属性。未覆盖的块级写法保留为 Raw。
"""

from __future__ import annotations

import re
from dataclasses import dataclass

from ..ir.model import (
    AstNode,
    Diagnostic,
    DocumentAst,
    Inline,
    SourceFile,
    make_diagnostic,
)
from .base import Frontend, ParseResult

_VALID_ROLES = frozenset({"navigates", "mentions", "basis", "derives", "supersedes"})

_HEADING = re.compile(r"^ {0,3}(#{1,6})[ \t]+(.*)$")
_FENCE = re.compile(r"^ {0,3}(`{3,}|~{3,})(.*)$")
_THEMATIC = re.compile(r"^ {0,3}(?:(?:\*[ \t]*){3,}|(?:-[ \t]*){3,}|(?:_[ \t]*){3,})$")
_LIST_ITEM = re.compile(r"^(\s{0,3})([-*+]|\d+[.)])[ \t]+(.*)$")
_QUOTE = re.compile(r"^ {0,3}>[ \t]?(.*)$")
_TABLE_SEP = re.compile(r"^\s*\|?\s*:?-{3,}:?\s*(?:\|\s*:?-{3,}:?\s*)*\|?\s*$")
_INCLUDE = re.compile(r"^!\[\[([^\[\]]+)\]\]$")
_ANCHOR = re.compile(r"^(.*?)\s*\{#([^\s{}]+)\}\s*$")
_ROLE_ATTR = re.compile(r"\{([^{}]*)\}")
_ROLE_VALUE = re.compile(r"\brole\s*=\s*([A-Za-z_-]+)")
_CLOSING_HASHES = re.compile(r"[ \t]+#+[ \t]*$")
_ORDERED_MARKER = re.compile(r"^\d")


@dataclass(frozen=True)
class _Line:
    start: int
    end: int
    content: str


def _split_lines(text: str) -> list[_Line]:
    lines: list[_Line] = []
    start = 0
    for raw in text.splitlines(keepends=True):
        content = raw.rstrip("\r\n")
        lines.append(_Line(start=start, end=start + len(raw), content=content))
        start += len(raw)
    return lines


def _scan_balanced(text: str, start: int, open_char: str, close_char: str) -> int:
    depth = 0
    index = start
    while index < len(text):
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == open_char:
            depth += 1
        elif char == close_char:
            depth -= 1
            if depth == 0:
                return index
        index += 1
    return -1


def _parse_link_target(raw: str) -> str:
    value = raw.strip()
    if value.startswith("<") and ">" in value:
        return value[1 : value.find(">")]
    if not value:
        return ""
    return value.split(None, 1)[0]


def _parse_inlines(
    text: str,
    source: SourceFile,
    base: int,
    notes: list[Diagnostic] | None = None,
) -> list[Inline]:
    """解析文本中的行内代码、链接、图片与关系属性；其余保留为文本。"""

    nodes: list[Inline] = []
    index = 0
    text_start = 0
    length = len(text)

    def flush(end: int) -> None:
        nonlocal text_start
        if end > text_start:
            nodes.append(
                Inline(
                    kind="text",
                    text=text[text_start:end],
                    span=source.span(base + text_start, base + end),
                )
            )
        text_start = end

    while index < length:
        char = text[index]
        if char == "\\":
            index += 2
            continue
        if char == "`":
            run = 1
            while index + run < length and text[index + run] == "`":
                run += 1
            closing = text.find("`" * run, index + run)
            if closing != -1:
                flush(index)
                nodes.append(
                    Inline(
                        kind="code",
                        text=text[index + run : closing],
                        span=source.span(base + index, base + closing + run),
                    )
                )
                index = closing + run
                text_start = index
                continue
            index += run
            continue
        if text.startswith("**", index):
            closing = text.find("**", index + 2)
            if closing != -1:
                inner = text[index + 2 : closing]
                if inner.strip() and inner == inner.strip():
                    flush(index)
                    nodes.append(
                        Inline(
                            kind="strong",
                            text=inner,
                            span=source.span(base + index, base + closing + 2),
                        )
                    )
                    index = closing + 2
                    text_start = index
                    continue
        if char == "*":
            closing = text.find("*", index + 1)
            if closing != -1:
                inner = text[index + 1 : closing]
                if inner.strip() and inner == inner.strip():
                    flush(index)
                    nodes.append(
                        Inline(
                            kind="emphasis",
                            text=inner,
                            span=source.span(base + index, base + closing + 1),
                        )
                    )
                    index = closing + 1
                    text_start = index
                    continue
        is_image = char == "!" and index + 1 < length and text[index + 1] == "["
        if char == "[" or is_image:
            bracket = index + 1 if is_image else index
            close_bracket = _scan_balanced(text, bracket, "[", "]")
            if (
                close_bracket != -1
                and close_bracket + 1 < length
                and text[close_bracket + 1] == "("
            ):
                open_paren = close_bracket + 1
                close_paren = _scan_balanced(text, open_paren, "(", ")")
                if close_paren != -1:
                    target = _parse_link_target(text[open_paren + 1 : close_paren])
                    end = close_paren + 1
                    role = None
                    attr_match = _ROLE_ATTR.match(text, end)
                    if attr_match:
                        role_match = _ROLE_VALUE.search(attr_match.group(1))
                        if role_match:
                            role_value = role_match.group(1)
                            if role_value in _VALID_ROLES:
                                role = role_value
                            elif notes is not None:
                                notes.append(
                                    make_diagnostic(
                                        source,
                                        "PARSE002",
                                        "note",
                                        f"未知的链接关系 {role_value!r}，按 navigates 处理",
                                        index,
                                        attr_match.end(),
                                    )
                                )
                            end = attr_match.end()
                    flush(index)
                    label = text[bracket + 1 : close_bracket]
                    kind = "image" if is_image else "link"
                    nodes.append(
                        Inline(
                            kind=kind,
                            text=label,
                            target=target,
                            role=role,
                            span=source.span(base + index, base + end),
                        )
                    )
                    index = end
                    text_start = index
                    continue
        index += 1
    flush(length)
    return nodes


def _links_in_range(
    text: str,
    source: SourceFile,
    start: int,
    end: int,
    notes: list[Diagnostic],
) -> list[Inline]:
    inlines = _parse_inlines(text[start:end], source, start, notes)
    return [inline for inline in inlines if inline.kind in ("link", "image")]


def _split_table_row(content: str) -> list[str]:
    value = content.strip()
    if value.startswith("|"):
        value = value[1:]
    if value.endswith("|"):
        value = value[:-1]
    return [part.strip() for part in re.split(r"(?<!\\)\|", value)]


def _starts_block(lines: list[_Line], index: int) -> bool:
    content = lines[index].content
    if _HEADING.match(content) or _FENCE.match(content) or _THEMATIC.match(content):
        return True
    if _LIST_ITEM.match(content) or _QUOTE.match(content):
        return True
    stripped = content.strip()
    if not stripped:
        return True
    if stripped.startswith("<") or stripped.startswith(":::"):
        return True
    if _INCLUDE.match(stripped):
        return True
    return False


def _parse_markdown(source: SourceFile) -> ParseResult:
    text = source.text
    lines = _split_lines(text)
    notes: list[Diagnostic] = []
    blocks: list[dict] = []
    index = 0
    count = len(lines)

    if count and lines[0].content.strip() == "---":
        end = 1
        while end < count and lines[end].content.strip() not in ("---", "..."):
            end += 1
        if end < count:
            pairs: list[dict] = []
            for line in lines[1:end]:
                content = line.content
                if not content.strip() or content.lstrip().startswith("#"):
                    continue
                if ":" in content:
                    key, value = content.split(":", 1)
                    pairs.append({"key": key.strip(), "value": value.strip()})
                else:
                    notes.append(
                        make_diagnostic(
                            source,
                            "PARSE003",
                            "note",
                            "front matter 行不是 key: value 结构，已忽略",
                            line.start,
                            line.end,
                        )
                    )
            blocks.append(
                {
                    "kind": "front_matter",
                    "start": lines[0].start,
                    "end": lines[end].end,
                    "attrs": {"pairs": pairs},
                }
            )
            index = end + 1

    while index < count:
        line = lines[index]
        content = line.content
        if not content.strip():
            index += 1
            continue
        fence = _FENCE.match(content)
        if fence:
            marker = fence.group(1)
            info = fence.group(2).strip()
            close_pattern = re.compile(
                r"^ {0,3}" + re.escape(marker[0]) + "{" + str(len(marker)) + r",}\s*$"
            )
            end = index + 1
            while end < count and not close_pattern.match(lines[end].content):
                end += 1
            if end < count:
                block_end = lines[end].end
                code_lines = [item.content for item in lines[index + 1 : end]]
                index = end + 1
            else:
                block_end = lines[-1].end
                code_lines = [item.content for item in lines[index + 1 :]]
                index = count
            language = info.split()[0] if info else ""
            blocks.append(
                {
                    "kind": "code",
                    "start": line.start,
                    "end": block_end,
                    "attrs": {"language": language, "code": "\n".join(code_lines)},
                }
            )
            continue
        heading = _HEADING.match(content)
        if heading:
            level = len(heading.group(1))
            content_start = line.start + heading.start(2)
            heading_text = heading.group(2).rstrip()
            heading_text = _CLOSING_HASHES.sub("", heading_text)
            explicit_id = None
            anchor = _ANCHOR.match(heading_text)
            if anchor:
                heading_text = anchor.group(1).rstrip()
                explicit_id = anchor.group(2)
            inlines = _parse_inlines(heading_text, source, content_start, notes)
            blocks.append(
                {
                    "kind": "heading",
                    "start": line.start,
                    "end": line.end,
                    "attrs": {
                        "level": level,
                        "text": heading_text,
                        "explicit_id": explicit_id,
                        "inlines": inlines,
                    },
                }
            )
            index += 1
            continue
        if _THEMATIC.match(content):
            blocks.append(
                {"kind": "thematic_break", "start": line.start, "end": line.end, "attrs": {}}
            )
            index += 1
            continue
        stripped = content.strip()
        include = _INCLUDE.match(stripped)
        if include:
            blocks.append(
                {
                    "kind": "include",
                    "start": line.start,
                    "end": line.end,
                    "attrs": {"target": include.group(1).strip()},
                }
            )
            index += 1
            continue
        if stripped.startswith("<") or stripped.startswith(":::"):
            end = index
            while end < count and lines[end].content.strip():
                end += 1
            block_end = lines[end - 1].end
            raw_text = text[line.start:block_end]
            blocks.append(
                {
                    "kind": "raw",
                    "start": line.start,
                    "end": block_end,
                    "attrs": {"raw": raw_text},
                }
            )
            notes.append(
                make_diagnostic(
                    source,
                    "PARSE001",
                    "note",
                    "未识别的块写法，已保留为 Raw",
                    line.start,
                    block_end,
                )
            )
            index = end
            continue
        if (
            "|" in content
            and index + 1 < count
            and "|" in lines[index + 1].content
            and _TABLE_SEP.match(lines[index + 1].content)
        ):
            header = _split_table_row(content)
            end = index + 2
            rows: list[list[str]] = []
            while end < count and lines[end].content.strip() and "|" in lines[end].content:
                rows.append(_split_table_row(lines[end].content))
                end += 1
            block_end = lines[end - 1].end
            links = _links_in_range(text, source, line.start, block_end, notes)
            blocks.append(
                {
                    "kind": "table",
                    "start": line.start,
                    "end": block_end,
                    "attrs": {"header": header, "rows": rows, "links": links},
                }
            )
            index = end
            continue
        if _QUOTE.match(content):
            end = index
            parts = []
            while end < count:
                match = _QUOTE.match(lines[end].content)
                if not match:
                    break
                parts.append(match.group(1))
                end += 1
            block_end = lines[end - 1].end
            links = _links_in_range(text, source, line.start, block_end, notes)
            blocks.append(
                {
                    "kind": "quote",
                    "start": line.start,
                    "end": block_end,
                    "attrs": {"text": "\n".join(parts), "links": links},
                }
            )
            index = end
            continue
        list_match = _LIST_ITEM.match(content)
        if list_match:
            ordered = bool(_ORDERED_MARKER.match(list_match.group(2)))
            items: list[str] = []
            end = index
            while end < count:
                candidate = lines[end].content
                if not candidate.strip():
                    break
                match = _LIST_ITEM.match(candidate)
                if match and bool(_ORDERED_MARKER.match(match.group(2))) == ordered:
                    items.append(match.group(3).strip())
                    end += 1
                    continue
                if end > index and (candidate.startswith("  ") or candidate.startswith("\t")):
                    if items:
                        items[-1] = items[-1] + "\n" + candidate.strip()
                    end += 1
                    continue
                break
            block_end = lines[end - 1].end
            links = _links_in_range(text, source, line.start, block_end, notes)
            blocks.append(
                {
                    "kind": "list",
                    "start": line.start,
                    "end": block_end,
                    "attrs": {"ordered": ordered, "items": items, "links": links},
                }
            )
            index = end
            continue
        end = index + 1
        while end < count and not _starts_block(lines, end):
            end += 1
        block_end = lines[end - 1].end
        paragraph_text = text[line.start:block_end]
        if paragraph_text.endswith("\r\n"):
            paragraph_text = paragraph_text[:-2]
        elif paragraph_text.endswith("\n"):
            paragraph_text = paragraph_text[:-1]
        inlines = _parse_inlines(paragraph_text, source, line.start, notes)
        blocks.append(
            {
                "kind": "paragraph",
                "start": line.start,
                "end": block_end,
                "attrs": {"inlines": inlines},
            }
        )
        index = end

    if blocks:
        blocks[0]["start"] = 0
        for position in range(len(blocks) - 1):
            blocks[position]["end"] = blocks[position + 1]["start"]
        blocks[-1]["end"] = len(text)
    elif text:
        blocks.append({"kind": "trivia", "start": 0, "end": len(text), "attrs": {}})

    nodes = [
        AstNode(
            kind=item["kind"],
            attrs=item["attrs"],
            children=[],
            span=source.span(item["start"], item["end"]),
            raw=text[item["start"] : item["end"]],
        )
        for item in blocks
    ]
    return ParseResult(ast=DocumentAst(nodes=nodes), diagnostics=notes)


class MarkdownFrontend(Frontend):
    name = "markdown"
    extensions = (".md", ".markdown")

    def parse(self, source: SourceFile) -> ParseResult:
        return _parse_markdown(source)


def parse_inline_fragments(text: str) -> list[Inline]:
    """解析独立文本片段中的行内结构；span 相对该片段，供产物渲染复用。"""

    source = SourceFile(uri="", format="inline", text=text, hash="")
    return _parse_inlines(text, source, 0, None)
