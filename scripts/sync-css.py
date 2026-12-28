#!/usr/bin/env python3
"""Minify site/style.css and inline it into <style id="site-css"> across site/*.html."""

from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent.parent
SITE = ROOT / "site"
CSS_PATH = SITE / "style.css"


def minify_css(css: str) -> str:
    # Strip block comments
    css = re.sub(r"/\*.*?\*/", "", css, flags=re.S)
    # Collapse runs of whitespace
    css = re.sub(r"\s+", " ", css).strip()
    # Strip space around structural punctuation without touching calc() operators or quotes
    css = re.sub(r"\s*([{}:;,>])\s*", r"\1", css)
    # Restore required space after : inside media queries / pseudo / etc.? No: (max-width:36rem) is valid CSS,
    # and we keep space before `and (` in @media queries cleanly.
    css = re.sub(r"\band\(", "and (", css)
    # Drop trailing semicolons before }
    css = css.replace(";}", "}")
    return css


def main() -> None:
    minified = minify_css(CSS_PATH.read_text(encoding="utf-8"))
    tag = f'<style id="site-css">{minified}</style>'
    pattern = re.compile(
        r'<style id="site-css">.*?</style>|<link rel="stylesheet" href="/style\.css"\s*/?>',
        flags=re.S,
    )

    updated = 0
    for html_path in sorted(SITE.rglob("*.html")):
        src = html_path.read_text(encoding="utf-8")
        out, count = pattern.subn(lambda _: tag, src, count=1)
        if count != 1:
            raise SystemExit(f"Expected 1 style target in {html_path}, found {count}")
        html_path.write_text(out, encoding="utf-8")
        updated += 1

    print(f"Inlined {len(minified)}B minified CSS into {updated} HTML files.")


if __name__ == "__main__":
    main()
