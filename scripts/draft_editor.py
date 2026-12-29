#!/usr/bin/env python3
"""Surgical block-level HTML editor helpers for local draft previews.

Parses editable prose blocks inside <article>...</article> with exact character
spans so edits rewrite only modified blocks while keeping SVGs, tables, styles,
comments, and untouched paragraphs byte-for-byte identical on disk.
"""

from __future__ import annotations

import hashlib
import html
import json
import os
import re
import tempfile
import threading
from dataclasses import dataclass, field
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urlsplit

EDITABLE_BLOCK_TAGS = frozenset({"h1", "h2", "h3", "h4", "p", "li", "dt", "dd", "figcaption"})
CONTAINER_BLOCK_TAGS = frozenset(
    {
        "p",
        "ul",
        "ol",
        "div",
        "table",
        "figure",
        "pre",
        "blockquote",
        "h1",
        "h2",
        "h3",
        "h4",
        "aside",
        "dl",
        "section",
        "header",
        "footer",
        "nav",
    }
)
SKIP_SUBTREE_TAGS = frozenset({"svg", "table", "nav", "pre", "script", "style"})
SKIP_CLASSES = frozenset({"draft-strip", "matrix-wrap", "matrix-legend"})
DELETABLE_TAGS = frozenset({"p", "li", "h2", "h3", "h4"})
ALLOWED_NEW_TAGS = frozenset({"p", "li", "h2", "h3", "h4"})
VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)
SAFE_HREF_SCHEMES = frozenset({"", "http", "https", "mailto"})

SN_NUM_RE = re.compile(r'^\s*<span\s+class="sn-num">(.*?)</span>\s*', flags=re.S | re.I)


@dataclass(frozen=True)
class EditableBlock:
    id: str
    tag: str
    classes: tuple[str, ...]
    open_tag: str
    open_start: int
    open_end: int
    close_start: int
    close_end: int
    indent: str
    multiline: bool
    sn_num: str | None = None


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _line_offsets(text: str) -> list[int]:
    offsets = [0]
    for line in text.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def _leading_indent(text: str, pos: int) -> str:
    line_start = text.rfind("\n", 0, pos) + 1
    prefix = text[line_start:pos]
    if prefix.strip() == "":
        return prefix
    m = re.match(r"[ \t]*", text[line_start:])
    return m.group(0) if m else ""


def _parse_classes(attrs: list[tuple[str, str | None]]) -> tuple[str, ...]:
    for key, val in attrs:
        if key == "class" and val:
            return tuple(val.split())
    return ()


@dataclass
class _OpenFrame:
    tag: str
    classes: tuple[str, ...]
    is_skip: bool
    is_candidate: bool
    open_tag: str = ""
    open_start: int = 0
    open_end: int = 0
    has_block_child: bool = False


class _BlockFinder(HTMLParser):
    def __init__(self, source: str) -> None:
        super().__init__(convert_charrefs=False)
        self.source = source
        self.offsets = _line_offsets(source)
        self.in_article = 0
        self.skip_depth = 0
        self.stack: list[_OpenFrame] = []
        self.raw_blocks: list[tuple[str, tuple[str, ...], str, int, int, int, int]] = []

    def _abs_pos(self) -> int:
        lineno, col = self.getpos()
        return self.offsets[lineno - 1] + col

    def _is_candidate(self, tag: str, classes: tuple[str, ...]) -> bool:
        if tag in EDITABLE_BLOCK_TAGS:
            return True
        if tag == "aside" and "sidenote" in classes:
            return True
        return False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in VOID_TAGS:
            return

        if tag == "article":
            self.in_article += 1
            self.stack.append(_OpenFrame(tag=tag, classes=(), is_skip=False, is_candidate=False))
            return

        if self.in_article == 0:
            return

        classes = _parse_classes(attrs)
        is_skip = self.skip_depth > 0 or tag in SKIP_SUBTREE_TAGS or bool(SKIP_CLASSES.intersection(classes))
        if is_skip:
            self.skip_depth += 1
            self.stack.append(_OpenFrame(tag=tag, classes=classes, is_skip=True, is_candidate=False))
            return

        # Mark any enclosing candidate as containing a nested block so we don't emit nested editables.
        if tag in CONTAINER_BLOCK_TAGS:
            for frame in self.stack:
                if frame.is_candidate:
                    frame.has_block_child = True

        is_candidate = self._is_candidate(tag, classes)
        if is_candidate:
            open_start = self._abs_pos()
            raw_open = self.get_starttag_text() or ""
            open_end = open_start + len(raw_open)
            self.stack.append(
                _OpenFrame(
                    tag=tag,
                    classes=classes,
                    is_skip=False,
                    is_candidate=True,
                    open_tag=raw_open,
                    open_start=open_start,
                    open_end=open_end,
                )
            )
        else:
            self.stack.append(_OpenFrame(tag=tag, classes=classes, is_skip=False, is_candidate=False))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        return

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        if self.in_article == 0:
            return

        # Unwind stack to matching open tag (defensive against minor HTML quirks).
        match_idx = -1
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx].tag == tag:
                match_idx = idx
                break
        if match_idx < 0:
            return

        close_start = self._abs_pos()
        gt_idx = self.source.find(">", close_start)
        close_end = (gt_idx + 1) if gt_idx >= 0 else close_start

        popped = self.stack[match_idx:]
        del self.stack[match_idx:]
        for frame in reversed(popped):
            if frame.tag == "article":
                self.in_article = max(0, self.in_article - 1)
            if frame.is_skip:
                self.skip_depth = max(0, self.skip_depth - 1)
            elif frame.is_candidate and not frame.has_block_child and frame.tag == tag:
                self.raw_blocks.append(
                    (
                        frame.tag,
                        frame.classes,
                        frame.open_tag,
                        frame.open_start,
                        frame.open_end,
                        close_start,
                        close_end,
                    )
                )


def parse_editable_blocks(html_text: str) -> list[EditableBlock]:
    finder = _BlockFinder(html_text)
    finder.feed(html_text)
    finder.close()

    # Sort by open_start (closing order for non-nested blocks is already document order,
    # sorting guarantees strict document order).
    raw = sorted(finder.raw_blocks, key=lambda b: b[3])
    blocks: list[EditableBlock] = []
    for idx, (tag, classes, open_tag, open_start, open_end, close_start, close_end) in enumerate(raw):
        inner = html_text[open_end:close_start]
        sn_num: str | None = None
        if tag == "aside" and "sidenote" in classes:
            m = SN_NUM_RE.match(inner)
            if m:
                sn_num = html.unescape(m.group(1)).strip()
        blocks.append(
            EditableBlock(
                id=f"b{idx}",
                tag=tag,
                classes=classes,
                open_tag=open_tag,
                open_start=open_start,
                open_end=open_end,
                close_start=close_start,
                close_end=close_end,
                indent=_leading_indent(html_text, open_start),
                multiline="\n" in html_text[open_start:close_end],
                sn_num=sn_num,
            )
        )
    return blocks


def inject_editor_markup(
    html_text: str,
    *,
    url_path: str,
    file_rel: str,
    file_hash: str,
    undo_depth: int,
    redo_depth: int,
) -> str:
    blocks = parse_editable_blocks(html_text)
    if not blocks:
        return html_text

    # Insert data-edit-origin attributes into opening tags in reverse offset order.
    updated = html_text
    for block in reversed(blocks):
        insert_at = block.open_end - 1
        if insert_at > block.open_start and updated[insert_at] == ">":
            updated = updated[:insert_at] + f' data-edit-origin="{block.id}"' + updated[insert_at:]

    css_link = '    <link rel="stylesheet" href="/__draft_edit/editor.css" />\n'
    head_close = re.search(r"</head>", updated, flags=re.I)
    if head_close:
        updated = updated[: head_close.start()] + css_link + updated[head_close.start() :]

    meta_payload = json.dumps(
        {
            "path": url_path,
            "file": file_rel,
            "hash": file_hash,
            "undoDepth": undo_depth,
            "redoDepth": redo_depth,
            "blocks": [{"id": b.id, "tag": b.tag} for b in blocks],
        },
        ensure_ascii=False,
    ).replace("</", "<\\/")

    scripts = (
        f'    <script id="__draft-edit-meta" type="application/json">{meta_payload}</script>\n'
        '    <script defer src="/__draft_edit/editor.js"></script>\n'
    )
    body_close = re.search(r"</body>", updated, flags=re.I)
    if body_close:
        updated = updated[: body_close.start()] + scripts + updated[body_close.start() :]
    else:
        updated += scripts
    return updated


# --- Inline HTML sanitization ---


@dataclass
class _TextNode:
    text: str


@dataclass
class _ElemNode:
    tag: str
    attrs: tuple[tuple[str, str], ...] = ()
    children: list[_TextNode | _ElemNode] = field(default_factory=list)


_Node = _TextNode | _ElemNode


def _safe_href(href: str) -> str | None:
    cleaned = href.strip()
    if not cleaned:
        return None
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() not in SAFE_HREF_SCHEMES:
        return None
    return cleaned


def _style_semantic_tag(style: str) -> str | None:
    lower = style.lower()
    if re.search(r"font-weight\s*:\s*(bold|[6-9]00)", lower):
        return "strong"
    if re.search(r"font-style\s*:\s*italic", lower):
        return "em"
    return None


class _InlineSanitizer(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.root = _ElemNode(tag="__root__")
        self.elem_stack: list[_ElemNode] = [self.root]
        self.tag_trace: list[tuple[str, bool, bool]] = []  # (raw_tag, pushed_elem, incremented_drop)
        self.drop_depth = 0

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        if tag in VOID_TAGS:
            if tag == "br" and self.drop_depth == 0:
                self.elem_stack[-1].children.append(_ElemNode(tag="br"))
            return

        if self.drop_depth > 0 or tag in ("script", "style"):
            self.drop_depth += 1
            self.tag_trace.append((tag, False, True))
            return

        attr_map = {k.lower(): (v or "") for k, v in attrs}
        mapped_tag: str | None = None
        kept_attrs: list[tuple[str, str]] = []

        if tag in ("strong", "b"):
            mapped_tag = "strong"
        elif tag in ("em", "i"):
            mapped_tag = "em"
        elif tag == "code":
            mapped_tag = "code"
        elif tag == "a":
            href = _safe_href(attr_map.get("href", ""))
            if href is not None:
                mapped_tag = "a"
                kept_attrs.append(("href", href))
                if attr_map.get("target") in ("_blank", "_self"):
                    kept_attrs.append(("target", attr_map["target"]))
                if attr_map.get("rel"):
                    kept_attrs.append(("rel", attr_map["rel"].strip()))
        elif tag == "sup" and "note-ref" in attr_map.get("class", "").split():
            mapped_tag = "sup"
            kept_attrs.append(("class", "note-ref"))
        elif tag == "span":
            classes = attr_map.get("class", "").split()
            if "sn-num" in classes:
                mapped_tag = "span"
                kept_attrs.append(("class", "sn-num"))
            else:
                mapped_tag = _style_semantic_tag(attr_map.get("style", ""))

        if mapped_tag is not None:
            node = _ElemNode(tag=mapped_tag, attrs=tuple(kept_attrs))
            self.elem_stack[-1].children.append(node)
            self.elem_stack.append(node)
            self.tag_trace.append((tag, True, False))
        else:
            self.tag_trace.append((tag, False, False))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag.lower() == "br" and self.drop_depth == 0:
            self.elem_stack[-1].children.append(_ElemNode(tag="br"))

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for idx in range(len(self.tag_trace) - 1, -1, -1):
            if self.tag_trace[idx][0] == tag:
                popped = self.tag_trace[idx:]
                del self.tag_trace[idx:]
                for _, pushed, inc_drop in reversed(popped):
                    if inc_drop:
                        self.drop_depth = max(0, self.drop_depth - 1)
                    if pushed and len(self.elem_stack) > 1:
                        self.elem_stack.pop()
                break

    def handle_data(self, data: str) -> None:
        if self.drop_depth > 0 or not data:
            return
        self.elem_stack[-1].children.append(_TextNode(data))


def _normalize_text_chunk(text: str) -> str:
    # Convert newlines/tabs to regular spaces and collapse runs of regular spaces.
    text = re.sub(r"[\r\n\t]+", " ", text)
    # Turn NBSPs adjacent to regular spaces into regular spaces (browser typing artifacts).
    text = re.sub(r"[ \u00a0]* [ \u00a0]*", " ", text)
    # Collapse multiple consecutive NBSPs to a single regular space.
    text = re.sub(r"\u00a0{2,}", " ", text)
    return text


def _clean_tree(nodes: list[_Node], ancestor_tags: frozenset[str] = frozenset()) -> list[_Node]:
    out: list[_Node] = []
    for node in nodes:
        if isinstance(node, _TextNode):
            cleaned = _normalize_text_chunk(node.text)
            if not cleaned:
                continue
            if out and isinstance(out[-1], _TextNode):
                out[-1].text = _normalize_text_chunk(out[-1].text + cleaned)
            else:
                out.append(_TextNode(cleaned))
        else:
            if node.tag == "br":
                out.append(node)
                continue
            children = _clean_tree(node.children, ancestor_tags | {node.tag})
            # Unwrap redundant nested formatting (e.g. <strong> inside <strong>).
            if node.tag in ("strong", "em", "code") and node.tag in ancestor_tags:
                for ch in children:
                    if isinstance(ch, _TextNode) and out and isinstance(out[-1], _TextNode):
                        out[-1].text = _normalize_text_chunk(out[-1].text + ch.text)
                    else:
                        out.append(ch)
                continue

            # Drop empty elements; if an inline tag contains only whitespace, unwrap to space.
            all_text = "".join(c.text for c in children if isinstance(c, _TextNode))
            has_elem = any(isinstance(c, _ElemNode) for c in children)
            if not has_elem and all_text.strip(" \u00a0") == "":
                if all_text and node.tag not in ("sup", "span"):
                    if out and isinstance(out[-1], _TextNode):
                        out[-1].text = _normalize_text_chunk(out[-1].text + " ")
                    else:
                        out.append(_TextNode(" "))
                continue

            # Merge with previous identical inline element.
            if (
                out
                and isinstance(out[-1], _ElemNode)
                and out[-1].tag == node.tag
                and out[-1].attrs == node.attrs
                and node.tag in ("strong", "em", "code", "a")
            ):
                out[-1].children = _clean_tree(out[-1].children + children, ancestor_tags | {node.tag})
            else:
                out.append(_ElemNode(tag=node.tag, attrs=node.attrs, children=children))
    return out


def _trim_tree_edges(nodes: list[_Node]) -> list[_Node]:
    while nodes and isinstance(nodes[0], _TextNode):
        trimmed = nodes[0].text.lstrip(" \u00a0")
        if trimmed:
            nodes[0].text = trimmed
            break
        nodes.pop(0)
    while nodes and isinstance(nodes[-1], _TextNode):
        trimmed = nodes[-1].text.rstrip(" \u00a0")
        if trimmed:
            nodes[-1].text = trimmed
            break
        nodes.pop()
    return nodes


def _escape_text(text: str) -> str:
    # Escape HTML special chars and preserve intentional NBSPs between non-space characters.
    escaped = text.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")
    # Any NBSP at the start/end of a text node adjacent to a tag boundary is usually a browser artifact
    # (e.g. typing a space before <code>), so convert edge NBSPs to normal spaces while keeping internal ones.
    if escaped.startswith("\u00a0"):
        escaped = " " + escaped[1:]
    if escaped.endswith("\u00a0"):
        escaped = escaped[:-1] + " "
    return escaped.replace("\u00a0", "&nbsp;")


def _strip_trailing_breaks(nodes: list[_Node]) -> list[_Node]:
    while nodes and isinstance(nodes[-1], _ElemNode) and nodes[-1].tag == "br":
        nodes.pop()
    return nodes


def _trim_around_breaks(nodes: list[_Node]) -> list[_Node]:
    for i, node in enumerate(nodes):
        if isinstance(node, _ElemNode) and node.tag == "br":
            if i > 0 and isinstance(nodes[i - 1], _TextNode):
                nodes[i - 1].text = nodes[i - 1].text.rstrip(" \u00a0")
            if i + 1 < len(nodes) and isinstance(nodes[i + 1], _TextNode):
                nodes[i + 1].text = nodes[i + 1].text.lstrip(" \u00a0")
    return [n for n in nodes if not (isinstance(n, _TextNode) and n.text == "")]


def _serialize_nodes(nodes: list[_Node]) -> str:
    parts: list[str] = []
    for node in nodes:
        if isinstance(node, _TextNode):
            parts.append(_escape_text(node.text))
        elif node.tag == "br":
            parts.append("<br />")
        else:
            attr_str = ""
            if node.attrs:
                attr_str = "".join(f' {k}="{html.escape(v, quote=True)}"' for k, v in node.attrs)
            inner = _serialize_nodes(node.children)
            parts.append(f"<{node.tag}{attr_str}>{inner}</{node.tag}>")
    return "".join(parts)


def sanitize_inline_html(raw_html: str) -> str:
    parser = _InlineSanitizer()
    parser.feed(raw_html)
    parser.close()
    cleaned = _trim_tree_edges(_clean_tree(parser.root.children))
    cleaned = _trim_around_breaks(cleaned)
    cleaned = _trim_tree_edges(_strip_trailing_breaks(cleaned))
    return _serialize_nodes(cleaned).strip()


# --- Formatting & wrapping ---


def _tokenize_html_words(inner_html: str) -> list[str]:
    """Split HTML into wrap tokens at whitespace outside of <...> tags."""
    tokens: list[str] = []
    buf: list[str] = []
    in_tag = False
    quote: str | None = None

    for ch in inner_html:
        if in_tag:
            buf.append(ch)
            if quote:
                if ch == quote:
                    quote = None
            elif ch in ('"', "'"):
                quote = ch
            elif ch == ">":
                in_tag = False
        else:
            if ch == "<":
                in_tag = True
                buf.append(ch)
            elif ch in (" ", "\t", "\n", "\r"):
                if buf:
                    tokens.append("".join(buf))
                    buf = []
            else:
                buf.append(ch)
    if buf:
        tokens.append("".join(buf))
    return tokens


def _wrap_html_lines(inner_html: str, line_indent: str, width: int = 78) -> str:
    tokens = _tokenize_html_words(inner_html)
    if not tokens:
        return ""
    lines: list[str] = []
    cur = line_indent + tokens[0]
    for tok in tokens[1:]:
        candidate = cur + " " + tok
        if len(candidate) <= width:
            cur = candidate
        else:
            lines.append(cur)
            cur = line_indent + tok
    lines.append(cur)
    return "\n".join(lines)


def format_block(
    open_tag: str,
    tag: str,
    inner_html: str,
    indent: str,
    multiline: bool,
    width: int = 78,
) -> str:
    if not multiline:
        single = f"{open_tag}{inner_html}</{tag}>"
        if tag in ("h1", "h2", "h3", "h4", "dt", "dd") or len(indent) + len(single) <= width:
            return single

    inner_indent = indent + "  "
    if tag == "aside":
        m = SN_NUM_RE.match(inner_html)
        if m:
            sn_span = m.group(0).strip()
            rest = inner_html[m.end() :].strip()
            wrapped_rest = _wrap_html_lines(rest, inner_indent, width=width) if rest else ""
            if wrapped_rest:
                return f"{open_tag}\n{inner_indent}{sn_span}\n{wrapped_rest}\n{indent}</{tag}>"
            return f"{open_tag}\n{inner_indent}{sn_span}\n{indent}</{tag}>"

    wrapped = _wrap_html_lines(inner_html, inner_indent, width=width)
    if not wrapped:
        return f"{open_tag}</{tag}>"
    return f"{open_tag}\n{wrapped}\n{indent}</{tag}>"


# --- Surgical patching ---


def apply_block_ops(
    html_text: str,
    ops: dict[str, list[dict[str, str]]],
) -> tuple[str, int]:
    """Apply block replacements/splits/deletions to html_text.

    ops maps original block ID (e.g. "b4") to a list of replacement blocks:
      - [] deletes the block cleanly
      - [{"tag": "p", "html": "..."}] updates the block in place
      - [{"tag": "p", "html": "..."}, {"tag": "p", "html": "..."}] splits it
    """
    blocks = parse_editable_blocks(html_text)
    by_id = {b.id: b for b in blocks}

    targets: list[tuple[EditableBlock, list[dict[str, str]]]] = []
    for origin_id, items in ops.items():
        if origin_id not in by_id:
            raise ValueError(f"Unknown block id: {origin_id}")
        if not isinstance(items, list):
            raise ValueError(f"Invalid replacement list for {origin_id}")
        targets.append((by_id[origin_id], items))

    # Apply in reverse character order so earlier spans stay valid.
    targets.sort(key=lambda pair: pair[0].open_start, reverse=True)

    updated = html_text
    changed = 0

    for block, items in targets:
        if len(items) == 0:
            if block.tag not in DELETABLE_TAGS or "subtitle" in block.classes or "meta" in block.classes:
                raise ValueError(f"Block {block.id} (<{block.tag}>) cannot be deleted")
            del_start = block.open_start
            del_end = block.close_end
            line_start = updated.rfind("\n", 0, del_start) + 1
            if updated[line_start:del_start].strip() == "":
                del_start = line_start
            if del_end < len(updated) and updated[del_end : del_end + 1] == "\n":
                del_end += 1
            elif del_end + 1 < len(updated) and updated[del_end : del_end + 2] == "\r\n":
                del_end += 2
            updated = updated[:del_start] + updated[del_end:]
            changed += 1
            continue

        rendered_parts: list[str] = []
        for idx, item in enumerate(items):
            if not isinstance(item, dict) or "html" not in item:
                raise ValueError(f"Malformed item in {block.id}")
            req_tag = str(item.get("tag", block.tag)).lower()
            if idx == 0:
                tag = block.tag if req_tag == block.tag else (req_tag if req_tag in ALLOWED_NEW_TAGS else block.tag)
                open_tag = block.open_tag if tag == block.tag else f"<{tag}>"
                multiline = block.multiline if tag == block.tag else (tag in ("p", "li"))
            else:
                if req_tag not in ALLOWED_NEW_TAGS:
                    raise ValueError(f"Disallowed new block tag: {req_tag}")
                tag = req_tag
                open_tag = f"<{tag}>"
                multiline = tag in ("p", "li")

            clean_inner = sanitize_inline_html(str(item["html"]))
            if idx == 0 and block.tag == "aside" and block.sn_num is not None:
                if not SN_NUM_RE.match(clean_inner):
                    clean_inner = f'<span class="sn-num">{html.escape(block.sn_num)}</span> {clean_inner}'.strip()

            rendered_parts.append(
                format_block(
                    open_tag=open_tag,
                    tag=tag,
                    inner_html=clean_inner,
                    indent=block.indent,
                    multiline=multiline,
                )
            )

        replacement = f"\n{block.indent}".join(rendered_parts)
        original_slice = updated[block.open_start : block.close_end]
        if replacement != original_slice:
            updated = updated[: block.open_start] + replacement + updated[block.close_end :]
            changed += 1

    return updated, changed


# --- Atomic file writes & in-memory undo/redo ---


def atomic_write_bytes(path: Path, data: bytes) -> None:
    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", suffix=".tmp", dir=str(path.parent))
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        os.replace(tmp_name, path)
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


class DraftHistory:
    """Thread-safe in-memory undo/redo stack per draft file path."""

    def __init__(self, max_entries: int = 50) -> None:
        self._lock = threading.Lock()
        self._max_entries = max_entries
        self._undo: dict[Path, list[bytes]] = {}
        self._redo: dict[Path, list[bytes]] = {}

    def depths(self, path: Path) -> tuple[int, int]:
        with self._lock:
            return len(self._undo.get(path, ())), len(self._redo.get(path, ()))

    def push_before_save(self, path: Path, previous_bytes: bytes) -> tuple[int, int]:
        with self._lock:
            stack = self._undo.setdefault(path, [])
            stack.append(previous_bytes)
            if len(stack) > self._max_entries:
                del stack[:-self._max_entries]
            self._redo[path] = []
            return len(stack), 0

    def pop_undo(self, path: Path, current_bytes: bytes) -> tuple[bytes | None, int, int]:
        with self._lock:
            u = self._undo.get(path)
            if not u:
                return None, 0, len(self._redo.get(path, ()))
            prev = u.pop()
            r = self._redo.setdefault(path, [])
            r.append(current_bytes)
            if len(r) > self._max_entries:
                del r[:-self._max_entries]
            return prev, len(u), len(r)

    def pop_redo(self, path: Path, current_bytes: bytes) -> tuple[bytes | None, int, int]:
        with self._lock:
            r = self._redo.get(path)
            if not r:
                return None, len(self._undo.get(path, ())), 0
            nxt = r.pop()
            u = self._undo.setdefault(path, [])
            u.append(current_bytes)
            if len(u) > self._max_entries:
                del u[:-self._max_entries]
            return nxt, len(u), len(r)
