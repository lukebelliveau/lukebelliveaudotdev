#!/usr/bin/env python3
"""Generate the chrome-less lubaloop.org blog under _site/lubaloop/.

lubaloop.org is a Cloudflare Worker in front of the main site (see
lubaloop/worker.js). It serves /blog/ and /blog/<slug>/ from the copies
generated here, which drop the lukebelliveau.dev header and footer and point
their titles, canonical URLs and social cards at lubaloop.org.
"""

from __future__ import annotations

import argparse
import re
import shutil
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from read_pages import find_articles, render_bare_page  # noqa: E402

SITE_ORIGIN = "https://www.lukebelliveau.dev"
LUBA_ORIGIN = "https://lubaloop.org"
LUBA_OG_IMAGE = f"{LUBA_ORIGIN}/images/og-lubaloop.png"
LUBA_OG_ALT = "lubaloop — notes on local LLMs, developer infrastructure, and personal projects."
SITE_NAME = "Luke Belliveau"
LUBA_NAME = "lubaloop"
ANALYTICS_RE = re.compile(
    r"[ \t]*<!-- Cloudflare Web Analytics -->.*?<!-- End Cloudflare Web Analytics -->\n?",
    re.S,
)
ROBOTS_RE = re.compile(r'^[ \t]*<meta name="robots"[^>]*>\n', re.M)
FAVICON_LINK = '    <link rel="icon" href="/favicon.ico" sizes="32x32" />'


def _set_meta_content(head: str, attr: str, key: str, value: str) -> str:
    pattern = re.compile(
        rf'(<meta\s+{attr}="{re.escape(key)}"\s+content=")[^"]*("\s*/>)',
        re.S,
    )
    escaped = value.replace('"', "&quot;")
    updated, count = pattern.subn(lambda match: match.group(1) + escaped + match.group(2), head, count=1)
    if count != 1:
        raise ValueError(f"missing {attr}={key} meta tag")
    return updated


def _lubaloop_head(head: str, *, url: str, is_index: bool) -> str:
    """Rewrite the head for lubaloop.org and make it noindex."""
    head = ANALYTICS_RE.sub("", head)
    head = ROBOTS_RE.sub("", head)

    title_match = re.search(r"<title>(.*?)</title>", head, re.S)
    if not title_match:
        raise ValueError("missing <title>")
    title = title_match.group(1).strip()
    suffix = f" - {SITE_NAME}"
    if title.endswith(suffix):
        title = title[: -len(suffix)]
    luba_title = f"{title} - {LUBA_NAME}"
    head = head[: title_match.start()] + f"<title>{luba_title}</title>" + head[title_match.end():]

    if is_index:
        head = head.replace(
            "Notes and technical posts by Luke Belliveau on",
            "Notes and technical posts on",
        )

    head = _set_meta_content(head, "property", "og:title", luba_title)
    head = _set_meta_content(head, "property", "og:url", url)
    head = _set_meta_content(head, "property", "og:image", LUBA_OG_IMAGE)
    head = _set_meta_content(head, "property", "og:image:alt", LUBA_OG_ALT)

    if not re.search(r'<meta\s+property="og:site_name"', head):
        og_title = re.search(r'<meta\s+property="og:title"[^>]*/>\n', head)
        if not og_title:
            raise ValueError("missing og:title tag")
        head = (
            head[: og_title.end()]
            + f'    <meta property="og:site_name" content="{LUBA_NAME}" />\n'
            + head[og_title.end():]
        )

    if FAVICON_LINK not in head:
        raise ValueError("missing favicon link")
    head = head.replace(
        FAVICON_LINK,
        f'    <meta name="robots" content="noindex, nofollow" />\n{FAVICON_LINK}',
        1,
    )

    if 'rel="canonical"' not in head:
        head = head.rstrip() + f'\n    <link rel="canonical" href="{url}" />\n  '

    if SITE_ORIGIN in head or "lukebelliveau.dev" in head or SITE_NAME in head:
        raise ValueError("head still references the main identity")
    return head


def _render_page(html_text: str, *, url: str, is_index: bool, require_article: bool) -> str:
    page = render_bare_page(html_text, require_article=require_article)
    head, sep, body = page.partition("</head>")
    if not sep:
        raise ValueError("missing </head>")
    head = _lubaloop_head(head, url=url, is_index=is_index)
    if '<header class="site-header"' in body or '<footer class="site-footer"' in body:
        raise ValueError("site chrome survived stripping")
    return head + sep + body


def render_lubaloop_post(html_text: str, *, slug: str) -> str:
    page = _render_page(
        html_text,
        url=f"{LUBA_ORIGIN}/blog/{slug}/",
        is_index=False,
        require_article=True,
    )
    return page.replace('<a href="/">Luke Belliveau</a>', '<a href="/blog/">lubaloop</a>')


def render_lubaloop_index(html_text: str) -> str:
    return _render_page(
        html_text,
        url=f"{LUBA_ORIGIN}/blog/",
        is_index=True,
        require_article=False,
    )


def build_lubaloop_pages(src: Path, out: Path) -> int:
    """Write the lubaloop blog index and posts under out/lubaloop/."""
    src = src.resolve()
    out = out.resolve()
    if not src.is_dir():
        raise ValueError(f"source directory does not exist: {src}")
    if out == src or out.is_relative_to(src) or src.is_relative_to(out):
        raise ValueError("--out must not equal, be inside, or contain --src")
    index = src / "blog" / "index.html"
    if not index.is_file():
        raise ValueError(f"missing blog index: {index}")

    pages: list[tuple[Path, str]] = [
        (out / "lubaloop" / "index.html", render_lubaloop_index(index.read_text(encoding="utf-8")))
    ]
    for slug, article in find_articles(src):
        page = render_lubaloop_post(article.read_text(encoding="utf-8"), slug=slug)
        pages.append((out / "lubaloop" / "blog" / slug / "index.html", page))

    lubaloop_dir = out / "lubaloop"
    if lubaloop_dir.exists():
        shutil.rmtree(lubaloop_dir)
    for path, page in pages:
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(page, encoding="utf-8")
    return len(pages)


def main() -> None:
    parser = argparse.ArgumentParser(description="Generate the lubaloop.org blog pages")
    parser.add_argument("--src", default="site", help="source site directory (default: site)")
    parser.add_argument("--out", default="_site", help="staging directory (default: _site)")
    args = parser.parse_args()
    try:
        count = build_lubaloop_pages(Path(args.src), Path(args.out))
    except ValueError as exc:
        raise SystemExit(f"lubaloop_pages: {exc}")
    print(f"Wrote {count} lubaloop page(s) to {(Path(args.out) / 'lubaloop').resolve()}")


if __name__ == "__main__":
    main()
