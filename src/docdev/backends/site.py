"""离线静态网站后端。

输出一个站点目录：根级入口与总览、每篇文档一个静态页面、共享资源、搜索索引和站点清单。
所有内部链接都指向生成的页面与生成的锚点，页面内容来自规整后的 DocIR 与展开后的包含内容。
"""

from __future__ import annotations

import hashlib
import html
import json
import posixpath
import re
import unicodedata
from urllib.parse import quote, urlsplit

from ..frontends.markdown import parse_inline_fragments
from ..ir.model import (
    Block,
    ExpandedDocument,
    ExpandedSection,
    Inline,
    LinkedDocSet,
    Module,
    Reference,
    inline_text,
)

_EDGE_LABELS = {
    "navigates": "链接",
    "mentions": "提及",
    "includes": "包含",
    "basis": "依据",
    "derives": "推导",
    "supersedes": "替代",
}

_ALLOWED_EXTERNAL_SCHEMES = frozenset({"http", "https", "mailto"})

_RESERVED_WINDOWS_NAMES = frozenset(
    {
        "CON",
        "PRN",
        "AUX",
        "NUL",
        *("COM%d" % index for index in range(1, 10)),
        *("LPT%d" % index for index in range(1, 10)),
    }
)


def _esc(value: str) -> str:
    return html.escape(value, quote=True)


def _prefix(path: str) -> str:
    return "../" * path.count("/")


def _rel_href(current_path: str, target_path: str, anchor: str | None = None) -> str:
    current_dir = posixpath.dirname(current_path)
    relative = posixpath.relpath(target_path, current_dir or ".")
    encoded = "/".join(quote(part, safe="") for part in relative.split("/"))
    if anchor:
        encoded += "#" + quote(anchor, safe="")
    return encoded


def _safe_external(url: str) -> bool:
    try:
        scheme = urlsplit(url).scheme.lower()
    except ValueError:
        return False
    return scheme in _ALLOWED_EXTERNAL_SCHEMES


def _sanitize_segment(segment: str) -> str:
    value = unicodedata.normalize("NFC", segment)
    value = re.sub(r"[^\w.\-~]", "-", value, flags=re.UNICODE)
    value = value.strip(" .")
    if not value or value in (".", ".."):
        return "doc"
    if value.split(".", 1)[0].upper() in _RESERVED_WINDOWS_NAMES:
        value = "doc-" + value
    return value


def _page_path(doc_id: str) -> str:
    raw = (doc_id or "").replace("\\", "/").strip("/")
    while raw.startswith("./"):
        raw = raw[2:]
    parts = [part for part in raw.split("/") if part and part not in (".", "..")]
    safe = [_sanitize_segment(part) for part in parts] or ["doc"]
    last = safe[-1]
    lower = last.lower()
    for extension in (".markdown", ".yaml", ".json", ".txt", ".md", ".yml"):
        if lower.endswith(extension):
            last = last[: -len(extension)]
            break
    if not last.lower().endswith(".html"):
        last += ".html"
    safe[-1] = last
    return "pages/" + "/".join(safe)


def _page_paths(modules: list[Module]) -> dict[str, str]:
    used: set[str] = set()
    paths: dict[str, str] = {}
    for module in modules:
        base = _page_path(module.doc.id or module.uri)
        candidate = base
        suffix = 2
        while candidate.lower() in used:
            root, extension = posixpath.splitext(base)
            candidate = f"{root}-{suffix}{extension}"
            suffix += 1
        used.add(candidate.lower())
        paths[module.uri] = candidate
    return paths


def _own_anchors(expanded: ExpandedDocument | None) -> dict[str, str]:
    anchors: dict[str, str] = {}
    counter = 0
    if expanded is None:
        return anchors

    def walk(items) -> None:
        nonlocal counter
        for item in items:
            if isinstance(item, ExpandedSection):
                if item.include_site is None:
                    counter += 1
                    anchors.setdefault(item.id, f"s{counter}")
                walk(item.content)

    walk(expanded.content)
    return anchors


def _own_outline(doc, anchor_map: dict[str, str]) -> list[dict]:
    entries: list[dict] = []

    def walk(sections, depth: int) -> None:
        for section in sections:
            entries.append(
                {
                    "anchor": section.id,
                    "domId": anchor_map.get(section.id),
                    "text": inline_text(section.heading),
                    "depth": depth,
                }
            )
            walk(section.sections, depth + 1)

    walk(doc.sections, 1)
    return entries


def _reference_lookup(modules: list[Module]) -> dict[tuple[str, int, int], Reference]:
    lookup: dict[tuple[str, int, int], Reference] = {}
    for module in modules:
        for reference in module.references:
            lookup.setdefault(
                (reference.span.uri, reference.span.start, reference.span.end),
                reference,
            )
    return lookup


def _new_cursor(references: list[Reference]) -> dict:
    return {"references": references, "index": 0}


def _next_reference(cursor: dict | None) -> Reference | None:
    if cursor is None:
        return None
    index = cursor["index"]
    references = cursor["references"]
    if index >= len(references):
        return None
    cursor["index"] = index + 1
    return references[index]


def _block_references(block: Block, lookup: dict[tuple[str, int, int], Reference]) -> list[Reference]:
    references = [
        reference
        for reference in lookup.values()
        if reference.span.uri == block.span.uri
        and block.span.start <= reference.span.start
        and reference.span.end <= block.span.end
        and reference.kind != "includes"
    ]
    references.sort(key=lambda item: (item.span.start, item.span.end))
    return references


def _render_inlines(
    inlines: list[Inline],
    current_path: str,
    site: dict,
    cursor: dict | None = None,
) -> str:
    parts: list[str] = []
    for inline in inlines:
        if inline.kind == "text":
            parts.append(_esc(inline.text))
        elif inline.kind == "code":
            parts.append(f"<code>{_esc(inline.text)}</code>")
        elif inline.kind == "strong":
            parts.append(f"<strong>{_esc(inline.text)}</strong>")
        elif inline.kind == "emphasis":
            parts.append(f"<em>{_esc(inline.text)}</em>")
        elif inline.kind in ("link", "image"):
            if cursor is not None:
                reference = _next_reference(cursor)
            else:
                span = inline.span
                reference = (
                    site["lookup"].get((span.uri, span.start, span.end))
                    if span is not None
                    else None
                )
            if inline.kind == "image":
                alt = _esc(inline.text) or _esc(inline.target or "")
                if (
                    reference is not None
                    and reference.status == "resource"
                    and reference.target_uri in site["resource_pages"]
                ):
                    href = _rel_href(
                        current_path, site["resource_pages"][reference.target_uri]
                    )
                    parts.append(
                        f'<img src="{_esc(href)}" alt="{alt}" loading="lazy">'
                    )
                elif (
                    reference is not None
                    and reference.status == "external"
                    and _safe_external(reference.spec)
                ):
                    parts.append(
                        f'<a class="external" href="{_esc(reference.spec)}" '
                        f'target="_blank" rel="noopener noreferrer">'
                        f'<span class="image-alt">[外部图片：{alt}]</span></a>'
                    )
                else:
                    title = _esc(
                        reference.spec
                        if reference is not None
                        else (inline.target or "")
                    )
                    parts.append(
                        f'<span class="image-alt unresolved-ref" '
                        f'title="未解析：{title}">[图片：{alt}]</span>'
                    )
                continue
            label = _esc(inline.text) or _esc(inline.target or "")
            if reference is None:
                parts.append(label)
            elif (
                reference.status == "resolved"
                and reference.target_uri in site["pages"]
            ):
                target_page = site["pages"][reference.target_uri]
                dom_anchor = None
                if reference.anchor:
                    dom_anchor = site["anchors"].get(reference.target_uri, {}).get(
                        reference.anchor
                    )
                href = _rel_href(current_path, target_page, dom_anchor)
                role = (
                    f' data-role="{_esc(reference.kind)}"'
                    if reference.kind != "navigates"
                    else ""
                )
                parts.append(f'<a href="{_esc(href)}"{role}>{label}</a>')
            elif (
                reference.status == "resource"
                and reference.target_uri in site["resource_pages"]
            ):
                href = _rel_href(
                    current_path,
                    site["resource_pages"][reference.target_uri],
                    reference.anchor,
                )
                parts.append(f'<a class="resource" href="{_esc(href)}">{label}</a>')
            elif reference.status == "external" and _safe_external(reference.spec):
                parts.append(
                    f'<a href="{_esc(reference.spec)}" class="external" '
                    f'target="_blank" rel="noopener noreferrer">{label}</a>'
                )
            else:
                title = _esc(reference.spec)
                parts.append(
                    f'<span class="unresolved-ref" title="未解析：{title}">{label}</span>'
                )
        else:
            parts.append(_esc(inline.text))
    return "".join(parts)


def _fragment_html(
    text: str,
    current_path: str,
    site: dict,
    cursor: dict,
) -> str:
    lines = text.replace("\r\n", "\n").replace("\r", "\n").split("\n")
    rendered = [
        _render_inlines(parse_inline_fragments(line), current_path, site, cursor)
        for line in lines
    ]
    return "<br>".join(rendered)


def _render_data_node(node) -> str:
    if not isinstance(node, dict):
        return f'<span class="data-empty">{_esc(str(node))}</span>'
    kind = node.get("kind")
    if kind == "scalar":
        value = _esc(str(node.get("value", "")))
        type_name = _esc(str(node.get("type", "")))
        return (
            f'<span class="data-scalar"><code>{value}</code>'
            f'<span class="data-type">{type_name}</span></span>'
        )
    if kind == "array":
        items = node.get("items", [])
        if not items:
            return '<span class="data-empty">[]</span>'
        rendered = "".join(
            f"<li>{_render_data_node(item)}</li>" for item in items
        )
        return f'<ol class="data-items">{rendered}</ol>'
    if kind == "object":
        entries = node.get("entries", [])
        if not entries:
            return '<span class="data-empty">{}</span>'
        rendered = "".join(
            f'<li><span class="data-key">{_render_data_node(entry.get("key"))}</span>'
            f'<span class="data-colon">: </span>'
            f'{_render_data_node(entry.get("value"))}</li>'
            for entry in entries
        )
        return f'<ul class="data-entries">{rendered}</ul>'
    if kind == "documents":
        items = node.get("items", [])
        rendered = "".join(
            f'<li><div class="data-doc-label">文档 {index + 1}</div>'
            f"{_render_data_node(item)}</li>"
            for index, item in enumerate(items)
        )
        return f'<ol class="data-documents">{rendered}</ol>'
    return f'<span class="data-empty">{_esc(str(node))}</span>'


def _render_block(block: Block, current_path: str, site: dict) -> str:
    attrs = block.attrs
    if block.kind == "data":
        node = attrs.get("tree")
        tree_html = _render_data_node(node) if node is not None else ""
        raw = _esc(str(attrs.get("raw", "")))
        return (
            f'<div class="data-view"><div class="data-format">'
            f'{_esc(str(attrs.get("format", "")))}</div>{tree_html}'
            f'<details class="data-raw"><summary>查看原文</summary>'
            f"<pre>{raw}</pre></details></div>"
        )
    if block.kind == "text":
        return f'<pre class="text-block">{_esc(str(attrs.get("text", "")))}</pre>'
    if block.kind == "paragraph":
        if not block.inlines:
            return ""
        return f"<p>{_render_inlines(block.inlines, current_path, site)}</p>"
    if block.kind == "list":
        tag = "ol" if attrs.get("ordered") else "ul"
        cursor = _new_cursor(_block_references(block, site["lookup"]))
        items = "".join(
            f"<li>{_fragment_html(str(item), current_path, site, cursor)}</li>"
            for item in attrs.get("items", [])
        )
        return f"<{tag}>{items}</{tag}>"
    if block.kind == "code":
        language = str(attrs.get("language", ""))
        code = _esc(str(attrs.get("code", "")))
        if language:
            return (
                f'<pre class="code"><code class="language-{_esc(language)}">'
                f"{code}</code></pre>"
            )
        return f'<pre class="code"><code>{code}</code></pre>'
    if block.kind == "table":
        header = attrs.get("header", [])
        rows = attrs.get("rows", [])
        cursor = _new_cursor(_block_references(block, site["lookup"]))
        head = "".join(
            f"<th>{_fragment_html(str(cell), current_path, site, cursor)}</th>"
            for cell in header
        )
        body = "".join(
            "<tr>"
            + "".join(
                f"<td>{_fragment_html(str(cell), current_path, site, cursor)}</td>"
                for cell in row
            )
            + "</tr>"
            for row in rows
        )
        return (
            '<div class="table-wrap"><table><thead><tr>'
            f"{head}</tr></thead><tbody>{body}</tbody></table></div>"
        )
    if block.kind == "quote":
        cursor = _new_cursor(_block_references(block, site["lookup"]))
        text = _fragment_html(str(attrs.get("text", "")), current_path, site, cursor)
        return f"<blockquote><p>{text}</p></blockquote>"
    if block.kind == "thematic_break":
        return "<hr>"
    if block.kind == "raw":
        return f'<pre class="raw">{_esc(str(attrs.get("raw", "")))}</pre>'
    if block.kind == "include":
        target = _esc(str(attrs.get("target", "")))
        return f'<div class="include-unexpanded">包含未展开：{target}</div>'
    return f"<pre>{_esc(str(attrs.get('raw', '')))}</pre>"


def _render_section(
    section: ExpandedSection,
    depth: int,
    current_path: str,
    doc_uri: str,
    site: dict,
    state: dict,
) -> str:
    if section.include_site is None:
        element_id = site["anchors"].get(doc_uri, {}).get(section.id)
        if element_id is None:
            state["fallback"] += 1
            element_id = f"x{state['fallback']}"
    else:
        state["included"] += 1
        element_id = f"inc-{state['included']}"
    heading_text = inline_text(section.heading)
    state["outline"].append({"id": element_id, "text": heading_text, "depth": depth})
    level = min(depth + 1, 6)
    parts = [
        f'<section class="doc-section" id="{_esc(element_id)}">',
        f"<h{level}>"
        + _render_inlines(section.heading, current_path, site)
        + f"</h{level}>",
    ]
    for item in section.content:
        if isinstance(item, ExpandedSection):
            parts.append(
                _render_section(item, depth + 1, current_path, doc_uri, site, state)
            )
        else:
            parts.append(_render_block(item.block, current_path, site))
    parts.append("</section>")
    return "".join(parts)


def _render_document(
    module: Module,
    expanded: ExpandedDocument,
    current_path: str,
    site: dict,
) -> tuple[str, list[dict]]:
    state = {"outline": [], "included": 0, "fallback": 0}
    parts = [
        '<header class="doc-header">',
        f'<h1 class="doc-title">{_esc(module.doc.title or module.doc.id)}</h1>',
        f'<div class="doc-meta">{_esc(module.doc.id)}</div>',
        "</header>",
        '<div class="doc-body">',
    ]
    for item in expanded.content:
        if isinstance(item, ExpandedSection):
            parts.append(
                _render_section(item, 1, current_path, module.uri, site, state)
            )
        else:
            parts.append(_render_block(item.block, current_path, site))
    parts.append("</div>")
    return "".join(parts), state["outline"]


def _build_nav_tree(documents: list[dict]) -> list:
    root: list = []
    dirs: dict[str, dict] = {}
    for doc in documents:
        page = doc["page"]
        if not page.startswith("pages/"):
            continue
        inner = page[len("pages/") :]
        parts = inner.split("/")
        if parts[-1].endswith(".html"):
            parts[-1] = parts[-1][: -len(".html")]
        current = root
        prefix = ""
        for part in parts[:-1]:
            key = prefix + part
            node = dirs.get(key)
            if node is None:
                node = {"kind": "dir", "name": part, "children": []}
                dirs[key] = node
                current.append(node)
            current = node["children"]
            prefix = key + "/"
        current.append(
            {
                "kind": "doc",
                "name": parts[-1],
                "uri": doc["uri"],
                "id": doc["id"],
                "page": page,
                "title": doc["title"],
                "orphan": doc["orphan"],
            }
        )

    def sort_items(items: list) -> None:
        for item in items:
            if item["kind"] == "dir":
                sort_items(item["children"])
        items.sort(key=lambda item: (0 if item["kind"] == "dir" else 1, item["name"]))

    sort_items(root)
    return root


def _nav_html(tree: list, current_path: str, active_uri: str | None) -> str:
    def render(items: list) -> str:
        out: list[str] = []
        for item in items:
            if item["kind"] == "dir":
                out.append(
                    f'<details open><summary>{_esc(item["name"])}</summary>'
                    f'<ul class="tree-list">{render(item["children"])}</ul></details>'
                )
                continue
            href = _rel_href(current_path, item["page"])
            cls = "tree-link active" if item["uri"] == active_uri else "tree-link"
            if item["orphan"]:
                cls += " orphan"
            title_attr = ' title="孤儿文档"' if item["orphan"] else ""
            out.append(
                f'<li class="tree-item"><a class="{cls}" href="{_esc(href)}"{title_attr}>'
                f'{_esc(item["title"] or item["name"])}'
                f'<span class="tree-uri">{_esc(item["id"])}</span></a></li>'
            )
        return "".join(out)

    return (
        '<div class="nav-heading">文件导航</div>'
        f'<ul class="tree-list">{render(tree)}</ul>'
    )


def _outline_html(outline: list[dict]) -> str:
    if not outline:
        return ""
    items = "".join(
        f'<li class="outline-item depth-{min(entry["depth"], 4)}">'
        f'<a class="outline-link" href="#{_esc(entry["id"])}">'
        f'{_esc(entry["text"] or "(无标题)")}</a></li>'
        for entry in outline
    )
    return (
        '<section id="outline-panel"><h2>本文大纲</h2>'
        f'<ul class="outline-list">{items}</ul></section>'
    )


def _backlinks_html(entries: list[dict], current_path: str) -> str:
    if not entries:
        return ""
    items = "".join(
        f'<li class="backlink-item"><a href="{_esc(_rel_href(current_path, entry["page"]))}">'
        f'{_esc(entry["title"])}</a><span> · {_esc(entry["label"])}'
        f'{" ×" + str(entry["count"]) if entry["count"] > 1 else ""}</span></li>'
        for entry in entries
    )
    return (
        '<section id="backlinks-panel"><h2>反向引用</h2>'
        f'<ul class="backlink-list">{items}</ul></section>'
    )


def _section_total(sections) -> int:
    return sum(1 + _section_total(section.sections) for section in sections)


def _index_html(
    rows: list[dict],
    current_path: str,
    reading_entry: str | None,
    artifacts: dict[str, str],
    diagnostics: list[dict],
    index_summary: dict,
) -> str:
    parts = ['<div class="overview index-page"><h1 class="doc-title">项目索引</h1>']
    stats = (
        f'文件 {index_summary["files"]} 个 · 文档 {index_summary["compiled"]} / {index_summary["documents"]} 篇'
        f' · 资源 {index_summary["referenced"]} / {index_summary["resources"]} 个'
        f' · 跨文档边 {index_summary["edges"]} 条'
    )
    if index_summary.get("orphans"):
        stats += f' · 孤儿文档 {index_summary["orphans"]} 篇'
    parts.append(f'<p class="overview-stats">{_esc(stats)}</p>')
    parts.append(
        f'<p class="overview-stats">错误 {index_summary["errors"]} · 警告 {index_summary["warnings"]}'
        f' · 提示 {index_summary["notes"]} · 规整编辑 {index_summary["edits"]}'
        f' · 未编译 {index_summary["excluded"]} · 不可读 {index_summary["unreadable"]}</p>'
    )
    if reading_entry:
        entry = next(
            (row for row in rows if row.get("uri") == reading_entry and row.get("page")),
            None,
        )
        if entry is not None:
            parts.append(
                f'<p class="reading-entry"><a href="{_esc(_rel_href(current_path, entry["page"]))}">'
                f'开始阅读：{_esc(entry.get("title") or entry["uri"])}</a></p>'
            )
    labels = [
        ("product", "产物总清单"),
        ("source", "源文件 SHA"),
        ("ast", "逐文件 AST"),
        ("compile", "逐文件 IR"),
        ("graph", "依赖/引用图"),
        ("link", "链接与组织"),
        ("bundle", "链接文档包"),
        ("cache", "构建缓存"),
        ("report", "验证报告"),
        ("log", "构建日志"),
        ("build", "构建清单"),
        ("runtime", "运行时清单"),
        ("serve", "启动服务 serve.py"),
    ]
    links = []
    for key, label in labels:
        path = artifacts.get(key)
        if path:
            links.append(f'<a href="{_esc(_rel_href(current_path, path))}">{label}</a>')
    if links:
        parts.append('<p class="overview-meta artifact-links">产物：' + " · ".join(links) + "</p>")
    parts.append(
        '<section class="index-section"><h2>全部文件</h2><div class="table-wrap">'
        '<table class="index-table"><thead><tr>'
        '<th>文件</th><th>类型</th><th>SHA-256</th><th>大小</th><th>组织关系</th>'
        '<th>整理内容</th><th>诊断</th>'
        '</tr></thead><tbody>'
    )
    for row in rows:
        uri = row["uri"]
        title = row.get("title") or uri
        page = row.get("page")
        text = _esc(title)
        if page:
            name_html = f'<a href="{_esc(_rel_href(current_path, page))}">{text}</a>'
        else:
            name_html = f'<span class="index-name">{text}</span>'
        if title != uri:
            name_html += f'<span class="tree-uri">{_esc(uri)}</span>'
        kind = "文档" if row.get("kind") == "document" else "资源"
        format_name = row.get("format") or ""
        type_text = kind + (f" · {format_name}" if format_name else "")
        status = row.get("status")
        status_labels = {
            "compiled": "",
            "unreadable": "不可读",
            "excluded": "未编译",
            "referenced": "已引用",
            "unreferenced": "未引用",
        }
        status_html = ""
        label = status_labels.get(status, status or "")
        if label:
            cls = "badge badge-danger" if status == "unreadable" else "badge"
            status_html = f'<span class="{cls}">{_esc(label)}</span>'
        if row.get("orphan"):
            status_html += '<span class="badge">孤儿</span>'
        digest = row.get("sha256")
        digest_html = f'<code class="sha">{_esc(digest)}</code>' if digest else "—"
        size = row.get("size")
        size_html = f"{size} B" if isinstance(size, int) else "—"
        if row.get("kind") == "document":
            if row.get("page"):
                relation = (
                    f'章节 {row.get("sectionCount", 0)} · 出 {row.get("outgoing", 0)}'
                    f' · 入 {row.get("incoming", 0)}'
                )
            else:
                relation = "未进入文档导航"
        else:
            relation = f'被引用 {len(row.get("referencedBy", []))} 次'
        content_links = []
        if row.get("compilePath"):
            content_links.append(
                f'<a href="{_esc(_rel_href(current_path, row["compilePath"]))}">整理内容</a>'
            )
        if row.get("astPath"):
            content_links.append(
                f'<a href="{_esc(_rel_href(current_path, row["astPath"]))}">AST</a>'
            )
        if row.get("buildPath"):
            content_links.append(
                f'<a href="{_esc(_rel_href(current_path, row["buildPath"]))}">内容副本</a>'
            )
        if page:
            content_links.append(f'<a href="{_esc(_rel_href(current_path, page))}">页面</a>')
        issue = row.get("issues") or {}
        issue_parts = []
        for key, short in (("error", "错"), ("warning", "警"), ("note", "注")):
            if issue.get(key):
                issue_parts.append(f'{issue[key]} {short}')
        issue_html = " · ".join(issue_parts) or "—"
        parts.append(
            "<tr>"
            f'<td class="index-file">{name_html}</td>'
            f'<td>{_esc(type_text)} {status_html}</td>'
            f'<td>{digest_html}</td>'
            f'<td>{size_html}</td>'
            f'<td>{_esc(relation)}</td>'
            f'<td>{" · ".join(content_links) or "—"}</td>'
            f'<td>{_esc(issue_html)}</td>'
            "</tr>"
        )
    parts.append("</tbody></table></div></section>")
    if diagnostics:
        parts.append(
            '<section class="index-section"><h2>诊断</h2><ul class="diagnostic-list">'
        )
        for item in diagnostics:
            location = item.get("uri") or "(项目)"
            if item.get("line") is not None:
                location += f':{item["line"]}'
            severity = item.get("severity") or ""
            parts.append(
                f'<li class="diagnostic-item severity-{_esc(severity)}">'
                f'<code>{_esc(str(item.get("code", "")))}</code> {_esc(severity)}'
                f' <span class="tree-uri">{_esc(location)}</span> {_esc(str(item.get("message", "")))}</li>'
            )
        parts.append("</ul></section>")
    parts.append("</div>")
    return "".join(parts)


def _page_html(
    current_path: str,
    title_text: str,
    main_html: str,
    nav_html: str,
    aside_html: str,
    has_context: bool,
) -> str:
    prefix = _prefix(current_path)
    brand = _esc(_rel_href(current_path, "overview.html"))
    return (
        _PAGE_TEMPLATE.replace("__TITLE__", _esc(title_text))
        .replace("__BRAND__", brand)
        .replace("__NAV__", nav_html)
        .replace("__MAIN__", main_html)
        .replace("__ASIDE__", aside_html)
        .replace("__LAYOUT_CLASS__", "layout" if has_context else "layout no-context")
        .replace("__PREFIX__", prefix)
    )


def _block_text(block: Block) -> str:
    attrs = block.attrs
    if block.kind == "paragraph":
        return inline_text(block.inlines)
    if block.kind == "list":
        return "\n".join(str(item) for item in attrs.get("items", []))
    if block.kind == "code":
        return str(attrs.get("code", ""))
    if block.kind == "table":
        lines = [" | ".join(str(cell) for cell in attrs.get("header", []))]
        lines.extend(
            " | ".join(str(cell) for cell in row) for row in attrs.get("rows", [])
        )
        return "\n".join(lines)
    if block.kind == "quote":
        return str(attrs.get("text", ""))
    if block.kind == "raw":
        return str(attrs.get("raw", ""))
    if block.kind == "data":
        return str(attrs.get("raw", ""))
    if block.kind == "text":
        return str(attrs.get("text", ""))
    return ""


def _search_entries(modules: list[Module], site: dict) -> list[dict]:
    entries: list[dict] = []

    def blocks_text(blocks: list[Block]) -> str:
        return "\n".join(
            text for text in (_block_text(block) for block in blocks) if text
        )

    for module in modules:
        doc = module.doc
        page = site["pages"][module.uri]
        anchor_map = site["anchors"].get(module.uri, {})
        entries.append(
            {
                "page": page,
                "title": doc.title,
                "heading": "",
                "anchor": None,
                "text": blocks_text(doc.preamble),
            }
        )

        def walk(sections) -> None:
            for section in sections:
                entries.append(
                    {
                        "page": page,
                        "title": doc.title,
                        "heading": inline_text(section.heading),
                        "anchor": anchor_map.get(section.id),
                        "text": blocks_text(section.blocks),
                    }
                )
                walk(section.sections)

        walk(doc.sections)
    return entries


def _search_index_script(entries: list[dict]) -> str:
    data = json.dumps(
        entries, ensure_ascii=False, sort_keys=True, separators=(",", ":")
    )
    data = (
        data.replace("&", "\\u0026")
        .replace("<", "\\u003c")
        .replace(">", "\\u003e")
        .replace("\u2028", "\\u2028")
        .replace("\u2029", "\\u2029")
    )
    return "window.DOCDEV_SEARCH = " + data + ";\n"


def _manifest(
    project: LinkedDocSet,
    modules: list[Module],
    pages: dict[str, str],
    anchor_maps: dict[str, dict[str, str]],
    reading_entry: str | None,
    resource_pages: dict[str, str],
    *,
    navigation: list,
    artifacts: dict[str, str],
    index_summary: dict,
) -> str:
    documents_out = []
    for module in modules:
        documents_out.append(
            {
                "uri": module.uri,
                "id": module.doc.id,
                "title": module.doc.title,
                "format": module.format,
                "sha256": module.hash,
                "path": pages[module.uri],
                "orphan": module.uri in set(project.orphans),
                "outline": _own_outline(module.doc, anchor_maps.get(module.uri, {})),
            }
        )
    edges_out = []
    for edge in project.edges:
        if edge.source not in pages or edge.target not in pages:
            continue
        edges_out.append(
            {
                "source": edge.source,
                "sourcePage": pages[edge.source],
                "target": edge.target,
                "targetPage": pages[edge.target],
                "kind": edge.kind,
            }
        )
    manifest = {
        "schemaVersion": "0.1",
        "kind": "docdev.build",
        "entry": "index.html",
        "overview": "overview.html",
        "readingEntry": reading_entry,
        "summary": {
            "documents": len(modules),
            "edges": len(project.edges),
            "orphans": len(project.orphans),
        },
        "indexSummary": dict(index_summary),
        "documents": documents_out,
        "edges": edges_out,
        "orphans": sorted(project.orphans),
        "resources": [
            {"uri": uri, "path": path}
            for uri, path in sorted(resource_pages.items())
        ],
        "navigation": navigation,
        "artifacts": dict(artifacts),
        "assets": ["assets/style.css", "assets/app.js", "assets/search-index.js"],
    }
    return json.dumps(manifest, ensure_ascii=False, sort_keys=True, indent=2) + "\n"


def render_project_site(
    project: LinkedDocSet,
    reading_entry: str | None = None,
    resource_files: dict[str, bytes] | None = None,
    *,
    source_entries: list[dict] | None = None,
    diagnostics: list[dict] | None = None,
    artifacts: dict[str, str] | None = None,
) -> dict[str, str | bytes]:
    """渲染离线站点：高密度索引、文档页面、搜索、清单与资源副本。"""

    modules = sorted(project.documents, key=lambda item: item.uri)
    modules_by_uri = {module.uri: module for module in modules}
    pages = _page_paths(modules)
    anchor_maps = {
        module.uri: _own_anchors(project.expanded.get(module.uri))
        for module in modules
    }
    resource_data = resource_files or {}
    resource_pages: dict[str, str] = {}
    for module in modules:
        for reference in module.references:
            if (
                reference.status == "resource"
                and reference.target_uri
                and reference.target_uri in resource_data
            ):
                resource_pages[reference.target_uri] = (
                    "resources/" + reference.target_uri
                )
    site = {
        "pages": pages,
        "anchors": anchor_maps,
        "lookup": _reference_lookup(modules),
        "resource_pages": resource_pages,
    }
    orphan_set = set(project.orphans)
    documents = [
        {
            "uri": module.uri,
            "id": module.doc.id,
            "title": module.doc.title,
            "page": pages[module.uri],
            "orphan": module.uri in orphan_set,
        }
        for module in modules
    ]
    doc_by_uri = {doc["uri"]: doc for doc in documents}

    grouped: dict[str, dict[tuple[str, str], int]] = {}
    for edge in project.edges:
        if edge.source not in doc_by_uri or edge.target not in doc_by_uri:
            continue
        counts = grouped.setdefault(edge.target, {})
        key = (edge.source, edge.kind)
        counts[key] = counts.get(key, 0) + 1
    backlinks: dict[str, list[dict]] = {doc["uri"]: [] for doc in documents}
    for target_uri, counts in grouped.items():
        entries = []
        for (source_uri, kind), count in sorted(counts.items()):
            entries.append(
                {
                    "uri": source_uri,
                    "page": pages[source_uri],
                    "title": doc_by_uri[source_uri]["title"],
                    "kind": kind,
                    "label": _EDGE_LABELS.get(kind, kind),
                    "count": count,
                }
            )
        backlinks[target_uri] = entries

    nav_tree = _build_nav_tree(documents)
    summary = {
        "documents": len(modules),
        "edges": len(project.edges),
        "orphans": len(project.orphans),
    }

    def render_doc_file(module: Module, current_path: str, active_uri: str) -> str:
        expanded = project.expanded.get(module.uri)
        if expanded is None:
            expanded = ExpandedDocument(
                doc_id=module.doc.id,
                source_uri=module.uri,
                title=module.doc.title,
                content=[],
            )
        main_html, outline = _render_document(module, expanded, current_path, site)
        nav_html = _nav_html(nav_tree, current_path, active_uri)
        aside_html = _outline_html(outline) + _backlinks_html(
            backlinks.get(module.uri, []), current_path
        )
        title_text = (module.doc.title or module.doc.id) + " · DocDev"
        return _page_html(
            current_path, title_text, main_html, nav_html, aside_html, True
        )

    diagnostics_data = list(diagnostics or [])
    issue_counts: dict[str, dict[str, int]] = {}
    for item in diagnostics_data:
        uri = item.get("uri")
        if not uri:
            continue
        counts = issue_counts.setdefault(
            uri, {"error": 0, "warning": 0, "note": 0}
        )
        severity = item.get("severity")
        if severity in counts:
            counts[severity] += 1

    outgoing: dict[str, int] = {}
    incoming: dict[str, int] = {}
    for edge in project.edges:
        if edge.source in pages:
            outgoing[edge.source] = outgoing.get(edge.source, 0) + 1
        if edge.target in pages:
            incoming[edge.target] = incoming.get(edge.target, 0) + 1
    resource_referrers: dict[str, list[dict]] = {}
    for module in modules:
        for reference in module.references:
            if reference.status == "resource" and reference.target_uri:
                resource_referrers.setdefault(reference.target_uri, []).append(
                    {"source": module.uri, "kind": reference.kind, "spec": reference.spec}
                )

    if source_entries is None:
        source_rows: list[dict] = [
            {
                "uri": module.uri,
                "sha256": module.hash,
                "size": None,
                "kind": "document",
                "format": module.format,
                "status": "compiled",
            }
            for module in modules
        ]
        for uri, data in sorted(resource_data.items()):
            suffix = uri.rsplit(".", 1)[-1].lower() if "." in uri else "file"
            source_rows.append(
                {
                    "uri": uri,
                    "sha256": hashlib.sha256(data).hexdigest(),
                    "size": len(data),
                    "kind": "resource",
                    "format": suffix,
                    "status": "referenced",
                    "buildPath": "resources/" + uri,
                }
            )
    else:
        source_rows = [dict(item) for item in source_entries]
    for row in source_rows:
        uri = row.get("uri", "")
        row["issues"] = issue_counts.get(
            uri, {"error": 0, "warning": 0, "note": 0}
        )
        if row.get("kind") == "document":
            module = modules_by_uri.get(uri)
            if module is not None:
                row["title"] = module.doc.title
                row["page"] = pages[uri]
                row["sectionCount"] = _section_total(module.doc.sections)
                row["outgoing"] = outgoing.get(uri, 0)
                row["incoming"] = incoming.get(uri, 0)
                row["orphan"] = uri in orphan_set
        else:
            row["referencedBy"] = resource_referrers.get(uri, [])
    source_rows.sort(
        key=lambda item: (0 if item.get("kind") == "document" else 1, item.get("uri", ""))
    )
    index_summary = {
        "files": len(source_rows),
        "documents": sum(1 for item in source_rows if item.get("kind") == "document"),
        "compiled": sum(1 for item in source_rows if item.get("status") == "compiled"),
        "resources": sum(1 for item in source_rows if item.get("kind") == "resource"),
        "referenced": sum(1 for item in source_rows if item.get("status") == "referenced"),
        "unreferenced": sum(1 for item in source_rows if item.get("status") == "unreferenced"),
        "excluded": sum(1 for item in source_rows if item.get("status") == "excluded"),
        "unreadable": sum(1 for item in source_rows if item.get("status") == "unreadable"),
        "errors": sum(1 for item in diagnostics_data if item.get("severity") == "error"),
        "warnings": sum(1 for item in diagnostics_data if item.get("severity") == "warning"),
        "notes": sum(1 for item in diagnostics_data if item.get("severity") == "note"),
        "edits": sum(len(module.doc.edits) for module in modules),
        "edges": len(project.edges),
        "orphans": len(project.orphans),
    }
    artifact_paths = dict(artifacts or {})

    files: dict[str, str | bytes] = {}
    for module in modules:
        page = pages[module.uri]
        files[page] = render_doc_file(module, page, module.uri)

    for page_name in ("overview.html", "index.html"):
        files[page_name] = _page_html(
            page_name,
            "项目索引 · DocDev",
            _index_html(
                source_rows,
                page_name,
                reading_entry,
                artifact_paths,
                diagnostics_data,
                index_summary,
            ),
            _nav_html(nav_tree, page_name, None),
            "",
            False,
        )
    files["assets/style.css"] = _STYLE_CSS
    files["assets/app.js"] = _APP_JS
    files["assets/search-index.js"] = _search_index_script(
        _search_entries(modules, site)
    )
    files["site.json"] = _manifest(
        project,
        modules,
        pages,
        anchor_maps,
        reading_entry,
        resource_pages,
        navigation=nav_tree,
        artifacts=artifact_paths,
        index_summary=index_summary,
    )
    for uri, data in sorted(resource_data.items()):
        target = resource_pages.get(uri)
        if target is not None:
            files[target] = data
    return files


_PAGE_TEMPLATE = """<!DOCTYPE html>
<html lang="zh-CN">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>__TITLE__</title>
<link rel="stylesheet" href="__PREFIX__assets/style.css">
</head>
<body data-base="__PREFIX__">
<header class="topbar">
  <a class="brand" href="__BRAND__">DocDev</a>
  <div class="search">
    <input id="search" type="search" placeholder="搜索文档、章节与正文" aria-label="搜索" autocomplete="off" spellcheck="false">
    <div id="search-results" class="search-results" hidden></div>
  </div>
  <a class="overview-link" href="__BRAND__">项目索引</a>
  <div id="runtime-status" class="runtime-status" hidden></div>
</header>
<div class="__LAYOUT_CLASS__">
  <nav id="file-tree" class="sidebar" aria-label="文件导航">__NAV__</nav>
  <main class="main"><article id="content">__MAIN__</article></main>
  <aside class="context">__ASIDE__</aside>
</div>
<script src="__PREFIX__assets/search-index.js"></script>
<script src="__PREFIX__assets/app.js"></script>
</body>
</html>
"""


_STYLE_CSS = r""":root {
  color-scheme: light dark;
  --bg: #f7f7f5;
  --panel: #ffffff;
  --text: #1f2328;
  --muted: #65707c;
  --border: #d9dee4;
  --accent: #1f6feb;
  --accent-soft: #e7f0ff;
  --code-bg: #f2f4f7;
  --warn: #9a6700;
  --danger: #b42318;
  --radius: 8px;
  font-family: system-ui, -apple-system, "Segoe UI", "PingFang SC", "Microsoft YaHei", sans-serif;
}
@media (prefers-color-scheme: dark) {
  :root {
    --bg: #111418;
    --panel: #181c21;
    --text: #e6edf3;
    --muted: #9aa7b4;
    --border: #2c333c;
    --accent: #6ea8fe;
    --accent-soft: #1b2a45;
    --code-bg: #20252c;
    --warn: #d29922;
    --danger: #ff7b72;
  }
}
* { box-sizing: border-box; }
[hidden] { display: none !important; }
html, body { margin: 0; padding: 0; background: var(--bg); color: var(--text); }
body { font-size: 15px; line-height: 1.65; }
a { color: var(--accent); text-decoration: none; }
a:hover { text-decoration: underline; }
.topbar { position: sticky; top: 0; z-index: 10; display: flex; align-items: center; gap: 16px; padding: 10px 18px; background: var(--panel); border-bottom: 1px solid var(--border); }
.brand { font-weight: 700; font-size: 18px; color: var(--text); letter-spacing: 0.2px; }
.search { position: relative; flex: 1; max-width: 560px; }
#search { width: 100%; padding: 7px 10px; border: 1px solid var(--border); border-radius: 6px; background: var(--bg); color: var(--text); font: inherit; }
.search-results { position: absolute; top: calc(100% + 6px); left: 0; right: 0; max-height: 60vh; overflow: auto; background: var(--panel); border: 1px solid var(--border); border-radius: var(--radius); box-shadow: 0 8px 24px rgba(0, 0, 0, 0.12); padding: 6px; z-index: 20; }
.search-hit { display: block; padding: 7px 9px; border-radius: 6px; color: var(--text); }
.search-hit:hover { background: var(--accent-soft); text-decoration: none; }
.search-title { font-weight: 600; }
.search-snippet, .search-empty { color: var(--muted); font-size: 13px; }
.search-empty { padding: 8px; }
.overview-link { margin-left: auto; white-space: nowrap; }
.layout { display: grid; grid-template-columns: 270px minmax(0, 1fr) 240px; align-items: start; }
.layout.no-context { grid-template-columns: 270px minmax(0, 1fr); }
.layout.no-context .context { display: none; }
.sidebar { position: sticky; top: 57px; max-height: calc(100vh - 57px); overflow: auto; padding: 16px 12px 24px 18px; border-right: 1px solid var(--border); }
.nav-heading { font-size: 12px; font-weight: 700; color: var(--muted); text-transform: uppercase; letter-spacing: 0.08em; margin-bottom: 8px; }
.tree-list, .outline-list, .backlink-list, .overview-list { list-style: none; margin: 0; padding-left: 0; }
.tree-list .tree-list { padding-left: 14px; margin: 2px 0; }
details > summary { cursor: pointer; color: var(--muted); font-weight: 600; padding: 3px 0; }
.tree-link { display: block; padding: 3px 6px; border-radius: 5px; color: var(--text); }
.tree-link.active { background: var(--accent-soft); color: var(--accent); }
.tree-link.orphan { font-style: italic; }
.tree-uri { display: block; font-size: 11px; color: var(--muted); overflow-wrap: anywhere; }
.main { padding: 26px 34px 60px; min-width: 0; }
#content { max-width: 820px; }
.doc-header { border-bottom: 1px solid var(--border); margin-bottom: 20px; padding-bottom: 10px; }
.doc-title { font-size: 30px; line-height: 1.25; margin: 0 0 6px; }
.doc-meta { color: var(--muted); font-size: 12px; overflow-wrap: anywhere; }
.doc-section { margin-top: 20px; scroll-margin-top: 80px; }
.doc-section h2, .doc-section h3, .doc-section h4, .doc-section h5, .doc-section h6 { line-height: 1.3; scroll-margin-top: 80px; }
p { margin: 0.65em 0; }
code { background: var(--code-bg); padding: 0.12em 0.35em; border-radius: 4px; font-family: ui-monospace, SFMono-Regular, Consolas, "Liberation Mono", monospace; font-size: 0.9em; }
pre.code, pre.raw { background: var(--code-bg); padding: 12px 14px; border-radius: var(--radius); overflow: auto; border: 1px solid var(--border); }
pre.code code { background: transparent; padding: 0; }
pre.raw { border-style: dashed; }
blockquote { border-left: 3px solid var(--border); margin: 0.8em 0; padding: 0.1em 1em; color: var(--muted); }
.table-wrap { overflow: auto; }
table { border-collapse: collapse; margin: 0.8em 0; width: 100%; }
th, td { border: 1px solid var(--border); padding: 6px 10px; text-align: left; vertical-align: top; }
.external::after { content: " \2197"; font-size: 0.8em; }
.unresolved-ref { color: var(--danger); text-decoration: underline dotted; cursor: help; }
.include-unexpanded { color: var(--warn); border: 1px dashed var(--border); padding: 6px 10px; border-radius: 6px; margin: 0.6em 0; }
.image-alt { color: var(--muted); font-style: italic; }
.context { position: sticky; top: 57px; max-height: calc(100vh - 57px); overflow: auto; padding: 22px 16px 24px 10px; border-left: 1px solid var(--border); }
.context h2 { font-size: 12px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); margin: 0 0 8px; }
.context section { margin-bottom: 22px; }
.outline-item { margin: 3px 0; font-size: 13px; }
.outline-link { color: var(--text); }
.outline-link:hover { color: var(--accent); text-decoration: underline; }
.depth-2 { padding-left: 14px; }
.depth-3 { padding-left: 28px; }
.depth-4 { padding-left: 42px; }
.backlink-item { margin: 4px 0; color: var(--muted); }
.backlink-item a { color: var(--accent); }
.overview-list li { display: flex; flex-wrap: wrap; align-items: baseline; gap: 8px; padding: 6px 0; border-bottom: 1px solid var(--border); }
.overview-stats { color: var(--muted); }
.overview-meta { color: var(--muted); font-size: 13px; }
.reading-entry { font-weight: 600; }
.badge { font-size: 11px; color: var(--warn); border: 1px solid var(--border); border-radius: 999px; padding: 0 6px; }
@media (max-width: 1080px) {
  .layout { grid-template-columns: 240px minmax(0, 1fr); }
  .context { display: none; }
  .main { padding: 22px 22px 50px; }
}
@media (max-width: 760px) {
  .layout { grid-template-columns: 1fr; }
  .sidebar { position: static; max-height: none; border-right: 0; border-bottom: 1px solid var(--border); }
  .main { padding: 18px 16px 40px; }
  .topbar { flex-wrap: wrap; }
  .overview-link { margin-left: 0; }
}
.text-block { background: var(--code-bg); padding: 12px 14px; border-radius: var(--radius); overflow: auto; border: 1px solid var(--border); white-space: pre-wrap; }
.data-view { border: 1px solid var(--border); border-radius: var(--radius); padding: 12px 16px; margin: 1em 0; }
.data-format { font-size: 11px; text-transform: uppercase; letter-spacing: 0.08em; color: var(--muted); margin-bottom: 6px; }
.data-entries, .data-items, .data-documents { margin: 2px 0; padding-left: 20px; }
.data-entries { list-style: none; padding-left: 0; }
.data-entries > li { margin: 4px 0; }
.data-key { font-weight: 600; }
.data-key .data-type { display: none; }
.data-scalar code { white-space: pre-wrap; overflow-wrap: anywhere; }
.data-type { font-size: 10px; color: var(--muted); margin-left: 6px; border: 1px solid var(--border); border-radius: 999px; padding: 0 5px; vertical-align: middle; }
.data-empty { color: var(--muted); }
.data-raw { margin-top: 10px; }
.data-raw summary { color: var(--muted); cursor: pointer; }
.data-raw pre { background: var(--code-bg); padding: 10px; overflow: auto; border-radius: 6px; }
.data-doc-label { font-size: 11px; color: var(--muted); }

.layout.no-context #content { max-width: 1440px; }
.index-section { margin-top: 22px; }
.index-section h2 { font-size: 14px; letter-spacing: 0.06em; text-transform: uppercase; color: var(--muted); margin: 0 0 8px; }
.index-table { font-size: 13px; }
.index-table th { font-size: 11px; letter-spacing: 0.04em; color: var(--muted); text-transform: uppercase; }
.index-table td { padding: 6px 8px; overflow-wrap: anywhere; }
.index-table .sha { background: transparent; padding: 0; font-size: 11px; word-break: break-all; color: var(--muted); }
.index-table .tree-uri { display: block; }
.index-file a, .index-name { font-weight: 600; }
.index-file .index-name { overflow-wrap: anywhere; }
.artifact-links a { font-size: 12px; }
.badge-danger { color: var(--danger); }
.diagnostic-list { padding-left: 18px; margin: 0.4em 0; }
.diagnostic-item { margin: 6px 0; font-size: 13px; overflow-wrap: anywhere; }
.diagnostic-item .tree-uri { display: inline; }
.severity-error code { color: var(--danger); }
.severity-warning code { color: var(--warn); }
.runtime-status { margin-left: 12px; border: 1px solid var(--border); border-radius: 999px; padding: 2px 8px; font-size: 12px; color: var(--muted); white-space: nowrap; }
.runtime-status.ok { color: var(--accent); }
.runtime-status.error { color: var(--danger); }

"""


_APP_JS = r"""(function () {
  "use strict";
  var input = document.getElementById("search");
  var results = document.getElementById("search-results");
  if (!input || !results) return;
  var entries = window.DOCDEV_SEARCH || [];
  var base = document.body.getAttribute("data-base") || "";

  function make(tag, className, text) {
    var node = document.createElement(tag);
    if (className) node.className = className;
    if (text !== undefined && text !== null) node.textContent = String(text);
    return node;
  }

  function encodePath(path) {
    var parts = path.split("/");
    for (var i = 0; i < parts.length; i++) parts[i] = encodeURIComponent(parts[i]);
    return parts.join("/");
  }

  function runSearch() {
    results.textContent = "";
    var query = (input.value || "").trim().toLowerCase();
    if (!query) {
      results.hidden = true;
      return;
    }
    var hits = [];
    for (var i = 0; i < entries.length; i++) {
      var entry = entries[i];
      var haystack = ((entry.title || "") + "\n" + (entry.heading || "") + "\n" + (entry.text || "")).toLowerCase();
      if (haystack.indexOf(query) === -1) continue;
      hits.push(entry);
      if (hits.length >= 30) break;
    }
    if (!hits.length) {
      results.appendChild(make("div", "search-empty", "没有匹配结果"));
      results.hidden = false;
      return;
    }
    for (var j = 0; j < hits.length; j++) {
      var hit = hits[j];
      var link = make("a", "search-hit");
      link.href = base + encodePath(hit.page) + (hit.anchor ? "#" + encodeURIComponent(hit.anchor) : "");
      var label = (hit.title || hit.page) + (hit.heading ? " › " + hit.heading : "");
      link.appendChild(make("div", "search-title", label));
      var plain = (hit.text || "").replace(/\s+/g, " ");
      var at = plain.toLowerCase().indexOf(query);
      if (at !== -1) {
        var start = Math.max(0, at - 30);
        var end = Math.min(plain.length, at + query.length + 50);
        var snippet = (start > 0 ? "…" : "") + plain.slice(start, end) + (end < plain.length ? "…" : "");
        link.appendChild(make("div", "search-snippet", snippet));
      }
      results.appendChild(link);
    }
    results.hidden = false;
  }

  input.addEventListener("input", runSearch);
  document.addEventListener("keydown", function (event) {
    if (event.key === "Escape") results.hidden = true;
  });
})();

(function () {
  "use strict";
  var status = document.getElementById("runtime-status");
  if (!status) return;
  var protocol = window.location.protocol;
  if (protocol !== "http:" && protocol !== "https:") return;
  var base = document.body.getAttribute("data-base") || "";
  var labels = {
    up_to_date: "索引已是最新",
    incremental: "增量同步",
    clean: "全量 clean",
    failed: "同步失败"
  };
  fetch(base + "__docdev/status", { cache: "no-store" })
    .then(function (response) {
      if (!response.ok) throw new Error("status " + response.status);
      return response.json();
    })
    .then(function (data) {
      var parts = [labels[data.mode] || data.mode || "已连接"];
      if (data.mode === "incremental") parts.push("编译 " + (data.compiled || []).length + " 个文件");
      if ((data.removed || []).length) parts.push("移除 " + data.removed.length + " 个文件");
      if (data.documents != null) parts.push("文档 " + data.documents);
      if (data.cleanReason) parts.push("原因：" + data.cleanReason);
      if (data.errors) parts.push("错误 " + data.errors);
      status.textContent = parts.join(" · ");
      status.className = "runtime-status " + (data.ok ? "ok" : "error");
      status.hidden = false;
    })
    .catch(function () { status.hidden = true; });
})();
"""