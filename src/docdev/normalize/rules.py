"""语法规整：把无损 AST 规整为规范文档树 DocIR。"""

from __future__ import annotations

import re
import unicodedata
from urllib.parse import unquote

from ..ir.model import (
    AstNode,
    Block,
    Diagnostic,
    DocIR,
    DocumentAst,
    Inline,
    NormalizationEdit,
    NormalizeResult,
    Reference,
    SCHEMA_VERSION,
    Section,
    SourceFile,
    Span,
    inline_text,
)

RESERVED_METADATA_KEYS = ("id", "title", "aliases")


def _parse_scalar(raw: str) -> str:
    value = raw.strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in ("'", '"'):
        return value[1:-1]
    return value


def _parse_value(raw: str):
    value = raw.strip()
    if value.startswith("[") and value.endswith("]"):
        inner = value[1:-1].strip()
        if not inner:
            return []
        return [_parse_scalar(part.strip()) for part in inner.split(",") if part.strip()]
    return _parse_scalar(value)


def _parse_metadata(pairs: list[dict]) -> dict:
    metadata: dict = {}
    for pair in pairs:
        key = str(pair.get("key", "")).strip()
        if not key:
            continue
        metadata[key] = _parse_value(str(pair.get("value", "")))
    title = metadata.get("title")
    if isinstance(title, str):
        metadata["title"] = title.strip()
    identifier = metadata.get("id")
    if isinstance(identifier, str):
        metadata["id"] = identifier.strip()
    if "aliases" in metadata:
        aliases = metadata["aliases"]
        if isinstance(aliases, str):
            metadata["aliases"] = [aliases] if aliases.strip() else []
        elif isinstance(aliases, list):
            metadata["aliases"] = [str(item) for item in aliases]
        else:
            metadata["aliases"] = [str(aliases)]
    return metadata


def _ordered_metadata(metadata: dict) -> dict:
    ordered: dict = {}
    for key in RESERVED_METADATA_KEYS:
        if key in metadata:
            ordered[key] = metadata[key]
    for key in sorted(name for name in metadata if name not in RESERVED_METADATA_KEYS):
        ordered[key] = metadata[key]
    return ordered


def slugify(text: str) -> str:
    value = unicodedata.normalize("NFKC", text).strip().lower()
    value = re.sub(r"[^\w\s-]", "", value, flags=re.UNICODE)
    value = re.sub(r"\s+", "-", value)
    value = re.sub(r"-{2,}", "-", value).strip("-")
    return value


def _block_from_node(node: AstNode) -> Block | None:
    kind = node.kind
    attrs = node.attrs
    if kind in ("front_matter", "trivia"):
        return None
    if kind == "data":
        return Block(
            kind="data",
            span=node.span,
            attrs={
                "format": attrs.get("format", ""),
                "tree": attrs.get("tree"),
                "raw": attrs.get("raw", node.raw),
            },
        )
    if kind == "text":
        return Block(kind="text", span=node.span, attrs={"text": attrs.get("text", node.raw)})
    if kind == "paragraph":
        return Block(kind="paragraph", span=node.span, inlines=list(attrs.get("inlines", [])))
    if kind == "list":
        return Block(
            kind="list",
            span=node.span,
            attrs={
                "ordered": bool(attrs.get("ordered")),
                "items": list(attrs.get("items", [])),
            },
        )
    if kind == "code":
        return Block(
            kind="code",
            span=node.span,
            attrs={"language": attrs.get("language", ""), "code": attrs.get("code", "")},
        )
    if kind == "table":
        return Block(
            kind="table",
            span=node.span,
            attrs={
                "header": list(attrs.get("header", [])),
                "rows": [list(row) for row in attrs.get("rows", [])],
            },
        )
    if kind == "quote":
        return Block(kind="quote", span=node.span, attrs={"text": attrs.get("text", "")})
    if kind == "thematic_break":
        return Block(kind="thematic_break", span=node.span)
    if kind == "include":
        return Block(kind="include", span=node.span, attrs={"target": attrs.get("target", "")})
    return Block(kind="raw", span=node.span, attrs={"raw": attrs.get("raw", node.raw)})


def _classify_target(spec: str) -> tuple[str, str]:
    raw = spec.strip()
    if raw.startswith("#"):
        anchor = unquote(raw[1:])
        return "candidate", "#" + anchor
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", raw):
        return "external", raw
    path, separator, anchor = raw.partition("#")
    path = path.replace("\\", "/")
    while path.startswith("./"):
        path = path[2:]
    canonical = path + (("#" + unquote(anchor)) if separator else "")
    return "pending", canonical


def _build_reference(
    spec: str,
    role: str,
    span: Span,
    edits: list[NormalizationEdit],
    diagnostics: list[Diagnostic],
) -> Reference:
    if not spec:
        diagnostics.append(Diagnostic.at(span, "REF001", "error", "链接目标为空"))
        return Reference(spec=spec, kind=role, status="unresolved", span=span)
    status, canonical = _classify_target(spec)
    if canonical != spec:
        edits.append(NormalizationEdit(rule="N004", span=span, before=spec, after=canonical))
    return Reference(spec=spec, kind=role, status=status, span=span)


def _build_image_reference(
    spec: str,
    span: Span,
    edits: list[NormalizationEdit],
    diagnostics: list[Diagnostic],
) -> Reference:
    if not spec:
        diagnostics.append(Diagnostic.at(span, "RES001", "error", "图片资源为空"))
        return Reference(spec=spec, kind="image", status="unresolved", span=span)
    if re.match(r"^[A-Za-z][A-Za-z0-9+.-]*:", spec):
        return Reference(spec=spec, kind="image", status="external", span=span)
    path, separator, anchor = spec.partition("#")
    normalized_path = path.replace("\\", "/")
    while normalized_path.startswith("./"):
        normalized_path = normalized_path[2:]
    canonical = normalized_path + (("#" + unquote(anchor)) if separator else "")
    if canonical != spec:
        edits.append(
            NormalizationEdit(rule="N004", span=span, before=spec, after=canonical)
        )
    return Reference(spec=spec, kind="image", status="pending", span=span)


def _collect_inline_references(
    inlines: list[Inline],
    edits: list[NormalizationEdit],
    diagnostics: list[Diagnostic],
) -> list[Reference]:
    references: list[Reference] = []
    for inline in inlines:
        if inline.span is None:
            continue
        if inline.kind == "link":
            references.append(
                _build_reference(
                    inline.target or "",
                    inline.role or "navigates",
                    inline.span,
                    edits,
                    diagnostics,
                )
            )
        elif inline.kind == "image":
            references.append(
                _build_image_reference(
                    inline.target or "", inline.span, edits, diagnostics
                )
            )
    return references


def _iter_sections(sections: list[Section]):
    for section in sections:
        yield section
        yield from _iter_sections(section.sections)


def _title_from_filename(uri: str) -> str:
    name = uri.rsplit("/", 1)[-1]
    stem = name.rsplit(".", 1)[0] if "." in name else name
    return stem or "untitled"


def normalize(source: SourceFile, ast: DocumentAst) -> NormalizeResult:
    """执行 N001–N005 规整并组装 DocIR 与引用候选。"""

    edits: list[NormalizationEdit] = []
    diagnostics: list[Diagnostic] = []
    references: list[Reference] = []

    front_matter = next((node for node in ast.nodes if node.kind == "front_matter"), None)
    metadata = _parse_metadata(list(front_matter.attrs.get("pairs", []))) if front_matter else {}
    ordered_metadata = _ordered_metadata(metadata)
    if front_matter is not None and list(metadata) != list(ordered_metadata):
        edits.append(
            NormalizationEdit(
                rule="N005",
                span=front_matter.span,
                before=", ".join(metadata),
                after=", ".join(ordered_metadata),
            )
        )

    # N001：文档标题依次取元数据 title、首个非空 H1、文件名。
    first_h1: AstNode | None = None
    for node in ast.nodes:
        if node.kind == "heading" and int(node.attrs.get("level", 0)) == 1:
            if inline_text(node.attrs.get("inlines", [])).strip():
                first_h1 = node
                break
    metadata_title = metadata.get("title")
    if isinstance(metadata_title, str) and metadata_title.strip():
        title = metadata_title.strip()
        title_source = "metadata"
    elif first_h1 is not None:
        title = inline_text(first_h1.attrs.get("inlines", [])).strip()
        title_source = "first-h1"
        edits.append(
            NormalizationEdit(rule="N001", span=first_h1.span, before="", after=title)
        )
    else:
        title = _title_from_filename(source.uri)
        title_source = "filename"
        edits.append(
            NormalizationEdit(rule="N001", span=source.span(0, 0), before="", after=title)
        )

    document_id = metadata.get("id")
    if not isinstance(document_id, str) or not document_id.strip():
        document_id = source.uri
    document_id = document_id.strip()

    # 建立章节树并执行 N002（标题层级收敛）。
    preamble: list[Block] = []
    top_sections: list[Section] = []
    stack: list[Section] = []
    explicit_ids: list[str | None] = []
    for node in ast.nodes:
        if node.kind in ("front_matter", "trivia"):
            continue
        if node.kind == "heading":
            source_level = int(node.attrs.get("level", 1))
            while stack and stack[-1].source_level >= source_level:
                stack.pop()
            depth = stack[-1].depth + 1 if stack else 1
            section = Section(
                id="",
                heading=list(node.attrs.get("inlines", [])),
                source_level=source_level,
                depth=depth,
                span=node.span,
            )
            if stack:
                stack[-1].sections.append(section)
            else:
                top_sections.append(section)
            stack.append(section)
            explicit = node.attrs.get("explicit_id")
            explicit_ids.append(str(explicit) if explicit else None)
            if depth != source_level:
                edits.append(
                    NormalizationEdit(
                        rule="N002",
                        span=node.span,
                        before="#" * source_level,
                        after="#" * depth,
                    )
                )
            continue
        block = _block_from_node(node)
        if block is None:
            continue
        if stack:
            stack[-1].blocks.append(block)
        else:
            preamble.append(block)

    # N003：锚点生成与去重；显式 ID 优先。
    all_sections = list(_iter_sections(top_sections))
    first_explicit: dict[str, Span] = {}
    used: set[str] = set()
    for section, explicit in zip(all_sections, explicit_ids):
        if explicit is None:
            continue
        if explicit in first_explicit:
            diagnostics.append(
                Diagnostic.at(
                    section.span,
                    "ID001",
                    "error",
                    f"文档内显式锚点 ID 重复: {explicit}",
                    related=[first_explicit[explicit]],
                )
            )
        else:
            first_explicit[explicit] = section.span
        used.add(explicit)
    for section, explicit in zip(all_sections, explicit_ids):
        if explicit is not None:
            section.id = explicit
            continue
        base = slugify(inline_text(section.heading)) or "section"
        candidate = base
        suffix = 2
        while candidate in used:
            candidate = f"{base}-{suffix}"
            suffix += 1
        section.id = candidate
        used.add(candidate)
        edits.append(
            NormalizationEdit(
                rule="N003",
                span=section.span,
                before="" if candidate == base else base,
                after=candidate,
            )
        )

    # 引用候选：按 AST 文档顺序提取；本地锚点在链接阶段解析。
    for node in ast.nodes:
        if node.kind in ("heading", "paragraph"):
            references.extend(
                _collect_inline_references(
                    list(node.attrs.get("inlines", [])), edits, diagnostics
                )
            )
        elif node.kind in ("list", "table", "quote"):
            references.extend(
                _collect_inline_references(
                    list(node.attrs.get("links", [])), edits, diagnostics
                )
            )
        elif node.kind == "include":
            references.append(
                _build_reference(
                    str(node.attrs.get("target", "")),
                    "includes",
                    node.span,
                    edits,
                    diagnostics,
                )
            )

    edits.sort(key=lambda item: (item.span.start, item.span.end, item.rule, item.before, item.after))
    doc = DocIR(
        schema_version=SCHEMA_VERSION,
        id=document_id,
        title=title,
        title_source=title_source,
        metadata=ordered_metadata,
        preamble=preamble,
        sections=top_sections,
        edits=edits,
        source_uri=source.uri,
        source_hash=source.hash,
    )
    return NormalizeResult(doc=doc, references=references, diagnostics=diagnostics)