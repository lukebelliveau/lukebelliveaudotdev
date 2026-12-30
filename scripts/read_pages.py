#!/usr/bin/env python3
"""Generate chrome-less /blog/<slug>/read/ copies of published articles.

The deploy workflow stages site/ to _site/ and writes an extra read/index.html
next to each article with the site header, footer, and in-article back-nav
removed, so a post can be shared as a clean link (for example
https://www.lukebelliveau.dev/blog/valis/read/) without committing duplicate
HTML to git. scripts/dev-server.py imports render_read_page() to serve the same
output locally for drafts and published posts.
"""

from __future__ import annotations

import argparse
import html
import re
import shutil
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import urljoin

SITE_ORIGIN = "https://www.lukebelliveau.dev"

VOID_TAGS = frozenset(
    {"area", "base", "br", "col", "embed", "hr", "img", "input", "link", "meta", "param", "source", "track", "wbr"}
)

# Elements stripped from read pages: (tag, exact class token) -> (min, max) count.
REMOVED_ELEMENTS = {
    ("header", "site-header"): (1, 1),
    ("footer", "site-footer"): (1, 1),
    ("nav", "article-nav"): (0, 1),
    ("p", "draft-strip"): (0, 1),
}

URL_ATTRS = frozenset({"src", "href", "poster"})
SCHEME_RE = re.compile(r"^[A-Za-z][A-Za-z0-9+.-]*:")
ARTICLE_RE = re.compile(r"<article[\s>]", re.I)


def _line_offsets(text: str) -> list[int]:
    offsets = [0]
    for line in text.splitlines(keepends=True):
        offsets.append(offsets[-1] + len(line))
    return offsets


def _classes(attrs: list[tuple[str, str | None]]) -> tuple[str, ...]:
    for key, val in attrs:
        if key == "class" and val:
            return tuple(val.split())
    return ()


def _is_relative_url(value: str) -> bool:
    stripped = value.strip()
    if not stripped or stripped.startswith(("/", "#", "?")):
        return False
    return not SCHEME_RE.match(stripped)


def _rewrite_url(value: str, base: str) -> str | None:
    if not _is_relative_url(value):
        return None
    return urljoin(base, value.strip())


def _rewrite_srcset(value: str, base: str) -> str | None:
    # Leave srcset alone if it contains data URIs, whose commas make splitting unsafe.
    if "data:" in value.lower():
        return None
    parts = value.split(",")
    changed = False
    out: list[str] = []
    for part in parts:
        stripped = part.strip()
        if not stripped:
            out.append(part)
            continue
        tokens = stripped.split(None, 1)
        if _is_relative_url(tokens[0]):
            tokens[0] = urljoin(base, tokens[0])
            changed = True
        out.append(" ".join(tokens))
    return ", ".join(out) if changed else None


def _escape_attr(value: str, quote: str) -> str:
    escaped = value.replace("&", "&amp;")
    if quote == '"':
        escaped = escaped.replace('"', "&quot;")
    elif quote == "'":
        escaped = escaped.replace("'", "&#x27;")
    return escaped


def _scan_attrs(raw_tag: str, tag_start: int):
    """Yield (name, raw_value, value_start, value_end, quote) for a raw start tag."""
    i = 1
    n = len(raw_tag)
    while i < n and raw_tag[i] not in " \t\r\n/>":
        i += 1
    while i < n:
        while i < n and raw_tag[i] in " \t\r\n":
            i += 1
        if i >= n or raw_tag[i] in "/>":
            break
        name_start = i
        while i < n and raw_tag[i] not in " \t\r\n=/>":
            i += 1
        name = raw_tag[name_start:i].lower()
        while i < n and raw_tag[i] in " \t\r\n":
            i += 1
        if i >= n or raw_tag[i] != "=":
            continue
        i += 1
        while i < n and raw_tag[i] in " \t\r\n":
            i += 1
        if i >= n:
            break
        if raw_tag[i] in "\"'":
            quote = raw_tag[i]
            i += 1
            value_start = i
            while i < n and raw_tag[i] != quote:
                i += 1
            value_end = i
            if i < n:
                i += 1
        else:
            quote = ""
            value_start = i
            while i < n and raw_tag[i] not in " \t\r\n>":
                i += 1
            value_end = i
        yield name, raw_tag[value_start:value_end], tag_start + value_start, tag_start + value_end, quote


def _full_line_span(text: str, start: int, end: int) -> tuple[int, int]:
    """Expand a removal span to whole lines when the element sits alone on them."""
    line_start = text.rfind("\n", 0, start) + 1
    line_end = text.find("\n", end)
    if line_end < 0:
        line_end = len(text)
    else:
        line_end += 1
    if text[line_start:start].strip() == "" and text[end:line_end].strip() == "":
        return line_start, line_end
    return start, end


class _ReadPageParser(HTMLParser):
    def __init__(
        self,
        source: str,
        *,
        base: str | None,
        removed: dict[tuple[str, str], tuple[int, int]] | None = None,
    ) -> None:
        super().__init__(convert_charrefs=False)
        self.source = source
        self.base = base
        self.removed = REMOVED_ELEMENTS if removed is None else removed
        self.offsets = _line_offsets(source)
        self.stack: list[tuple[str, int, int, tuple[str, str] | None]] = []
        self.removals: list[tuple[int, int]] = []
        self.edits: list[tuple[int, int, str]] = []
        self.counts = {key: 0 for key in self.removed}
        self.unclosed: list[tuple[str, str]] = []
        self.has_article = False
        self.has_canonical = False
        self.head_close_start: int | None = None

    def _abs_pos(self) -> int:
        lineno, col = self.getpos()
        return self.offsets[lineno - 1] + col

    def _collect_attr_edits(self, raw_tag: str, tag_start: int) -> None:
        if self.base is None:
            return
        for name, raw_value, value_start, value_end, quote in _scan_attrs(raw_tag, tag_start):
            value = html.unescape(raw_value)
            if name == "srcset":
                new_value = _rewrite_srcset(value, self.base)
            elif name in URL_ATTRS:
                new_value = _rewrite_url(value, self.base)
            else:
                continue
            if new_value is None:
                continue
            self.edits.append((value_start, value_end, _escape_attr(new_value, quote)))

    def _note_tag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "article":
            self.has_article = True
        if tag == "link":
            for name, value in attrs:
                if name.lower() == "rel" and value and "canonical" in value.lower().split():
                    self.has_canonical = True
                    break

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        raw_tag = self.get_starttag_text() or ""
        start = self._abs_pos()
        end = start + len(raw_tag)
        self._collect_attr_edits(raw_tag, start)
        self._note_tag(tag, attrs)
        if tag in VOID_TAGS:
            return
        classes = _classes(attrs)
        match = None
        for selector in self.removed:
            if selector[0] == tag and selector[1] in classes:
                match = selector
                break
        if match is not None:
            self.counts[match] += 1
        self.stack.append((tag, start, end, match))

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        raw_tag = self.get_starttag_text() or ""
        self._collect_attr_edits(raw_tag, self._abs_pos())
        self._note_tag(tag.lower(), attrs)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        match_idx = -1
        for idx in range(len(self.stack) - 1, -1, -1):
            if self.stack[idx][0] == tag:
                match_idx = idx
                break
        if match_idx < 0:
            return
        close_start = self._abs_pos()
        if tag == "head" and self.head_close_start is None:
            self.head_close_start = close_start
        gt_idx = self.source.find(">", close_start)
        close_end = (gt_idx + 1) if gt_idx >= 0 else close_start
        popped = self.stack[match_idx:]
        del self.stack[match_idx:]
        for _frame_tag, _frame_start, _frame_end, frame_match in popped[1:]:
            if frame_match is not None:
                self.unclosed.append(frame_match)
        _frame_tag, frame_start, _frame_end, frame_match = popped[0]
        if frame_match is not None:
            self.removals.append((frame_start, close_end))


def _render_stripped(
    html_text: str,
    *,
    removed: dict[tuple[str, str], tuple[int, int]],
    base: str | None,
    require_article: bool,
) -> tuple[str, _ReadPageParser, list[tuple[int, int, str]]]:
    parser = _ReadPageParser(html_text, base=base, removed=removed)
    parser.feed(html_text)
    parser.close()

    for _tag, _start, _end, frame_match in parser.stack:
        if frame_match is not None:
            parser.unclosed.append(frame_match)

    for (tag, cls), (lo, hi) in removed.items():
        count = parser.counts[(tag, cls)]
        if not (lo <= count <= hi):
            expected = f"exactly {lo}" if lo == hi else f"{lo} or {hi}"
            raise ValueError(f'expected {expected} <{tag} class="{cls}"> elements, found {count}')

    if parser.unclosed:
        tag, cls = parser.unclosed[0]
        raise ValueError(f'unclosed <{tag} class="{cls}"> element')

    if require_article and not parser.has_article:
        raise ValueError("missing <article> element")

    removal_spans = sorted(_full_line_span(html_text, start, end) for start, end in parser.removals)
    merged_removals: list[tuple[int, int]] = []
    for start, end in removal_spans:
        if merged_removals and start <= merged_removals[-1][1]:
            merged_removals[-1] = (merged_removals[-1][0], max(merged_removals[-1][1], end))
        else:
            merged_removals.append((start, end))

    def inside_removal(start: int, end: int) -> bool:
        return any(r_start <= start and end <= r_end for r_start, r_end in merged_removals)

    spans: list[tuple[int, int, str]] = [(start, end, "") for start, end in merged_removals]
    spans.extend(edit for edit in parser.edits if not inside_removal(edit[0], edit[1]))

    result = html_text
    for start, end, replacement in sorted(spans, key=lambda span: span[0], reverse=True):
        result = result[:start] + replacement + result[end:]

    return result, parser, spans


def render_read_page(html_text: str, *, slug: str) -> str:
    """Return a chrome-less copy of an article page for /blog/<slug>/read/."""
    base = f"/blog/{slug}/"
    result, parser, spans = _render_stripped(
        html_text, removed=REMOVED_ELEMENTS, base=base, require_article=True
    )

    if not parser.has_canonical:
        if parser.head_close_start is None:
            raise ValueError("missing </head>")
        pos = parser.head_close_start
        for start, end, replacement in spans:
            if end <= pos:
                pos += len(replacement) - (end - start)
            elif start < pos:
                raise ValueError("unexpected span overlapping </head>")
        line_start = result.rfind("\n", 0, pos) + 1
        indent = result[line_start:pos]
        link = f'<link rel="canonical" href="{SITE_ORIGIN}/blog/{slug}/" />'
        if indent.strip() == "":
            result = result[:line_start] + f"{indent}  {link}\n" + result[line_start:]
        else:
            result = result[:pos] + f"{link}\n" + result[pos:]

    return result


BARE_REMOVED = {
    ("header", "site-header"): (1, 1),
    ("footer", "site-footer"): (1, 1),
    ("p", "draft-strip"): (0, 1),
}


def render_bare_page(html_text: str, *, require_article: bool) -> str:
    """Strip the site header and footer while keeping the main content and article nav."""
    result, _parser, _spans = _render_stripped(
        html_text, removed=BARE_REMOVED, base=None, require_article=require_article
    )
    return result


def find_articles(src: Path) -> list[tuple[str, Path]]:
    """Return (slug, index_path) for published article directories under src/blog/."""
    blog = src / "blog"
    if not blog.is_dir():
        return []
    articles: list[tuple[str, Path]] = []
    for entry in sorted(blog.iterdir()):
        if not entry.is_dir() or entry.name == "read":
            continue
        index = entry / "index.html"
        if not index.is_file():
            continue
        try:
            text = index.read_text(encoding="utf-8")
        except OSError:
            continue
        if ARTICLE_RE.search(text):
            articles.append((entry.name, index))
    return articles


def build_read_pages(src: Path, out: Path) -> int:
    """Stage src to out and write read/index.html for every article found."""
    src = src.resolve()
    out = out.resolve()
    if not src.is_dir():
        raise ValueError(f"source directory does not exist: {src}")
    if out == src or out.is_relative_to(src) or src.is_relative_to(out):
        raise ValueError("--out must not equal, be inside, or contain --src")

    rendered: list[tuple[str, str]] = []
    for slug, index in find_articles(src):
        try:
            rendered.append((slug, render_read_page(index.read_text(encoding="utf-8"), slug=slug)))
        except ValueError as exc:
            raise ValueError(f"{index}: {exc}") from exc

    if out.exists():
        shutil.rmtree(out)
    shutil.copytree(src, out)

    for slug, page in rendered:
        dest = out / "blog" / slug / "read" / "index.html"
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(page, encoding="utf-8")
    return len(rendered)


def main() -> None:
    parser = argparse.ArgumentParser(description="Stage site/ and generate /blog/<slug>/read/ pages")
    parser.add_argument("--src", default="site", help="source site directory (default: site)")
    parser.add_argument("--out", default="_site", help="output directory (default: _site)")
    args = parser.parse_args()
    try:
        count = build_read_pages(Path(args.src), Path(args.out))
    except ValueError as exc:
        raise SystemExit(f"read_pages: {exc}")
    print(f"Wrote {count} read page(s) to {Path(args.out).resolve()}")


if __name__ == "__main__":
    main()
