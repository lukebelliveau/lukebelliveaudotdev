#!/usr/bin/env python3
"""Local preview server for lukebelliveaudotdev with drafts/site/ overlay.

Serves files from drafts/site/ first and falls back to site/, so unpublished
drafts can be previewed at real root URLs using the live site/style.css and
site/images/ without placing them inside site/, which GitHub Pages publishes
directly. Published posts live only in site/blog/<slug>/ (never duplicated in
drafts/site/blog/), and /blog/ automatically appends a "Local drafts" section
for any articles under drafts/site/blog/.

Blog articles in either drafts/site/blog/ or site/blog/ get an in-memory inline
prose editor overlay backed by surgical disk saves.
"""

from __future__ import annotations

import argparse
import html
import http.server
import json
import mimetypes
import posixpath
import re
import sys
import threading
from pathlib import Path
from urllib.parse import SplitResult, parse_qs, unquote, urlsplit

SCRIPTS_DIR = Path(__file__).resolve().parent
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

from draft_editor import (  # noqa: E402
    DraftHistory,
    apply_block_ops,
    atomic_write_bytes,
    inject_editor_markup,
    parse_editable_blocks,
    sha256_bytes,
)
from read_pages import ARTICLE_RE, render_read_page  # noqa: E402

ROOT = SCRIPTS_DIR.parent
SITE_DIR = ROOT / "site"
DRAFT_SITE_DIR = ROOT / "drafts" / "site"

NAV_ANCHOR_RE = re.compile(r'(<nav\s+aria-label="Main">\s*<ul>)', flags=re.I)
READ_ROUTE_RE = re.compile(r"^/blog/([A-Za-z0-9._-]+)/read/?$")
H1_RE = re.compile(r"<h1[^>]*>(.*?)</h1>", flags=re.I | re.S)
SUBTITLE_RE = re.compile(r'<p\s+class="subtitle"[^>]*>(.*?)</p>', flags=re.I | re.S)
META_RE = re.compile(r'<p\s+class="meta"[^>]*>(.*?)</p>', flags=re.I | re.S)
TAG_RE = re.compile(r"<[^>]+>")
MAX_BODY_BYTES = 2 * 1024 * 1024
EDITOR_ASSETS = {
    "/__draft_edit/editor.js": (SCRIPTS_DIR / "draft-editor.js", "application/javascript; charset=utf-8"),
    "/__draft_edit/editor.css": (SCRIPTS_DIR / "draft-editor.css", "text/css; charset=utf-8"),
}

HISTORY = DraftHistory(max_entries=50)
WRITE_LOCK = threading.Lock()


def resolve_path(url_path: str) -> tuple[Path | None, bool]:
    """Return (file_path, is_draft) for a request path, rejecting traversal."""
    clean = unquote(urlsplit(url_path).path)
    normalized = posixpath.normpath(clean)
    if not normalized.startswith("/"):
        return None, False
    rel = normalized.lstrip("/")
    if ".." in Path(rel).parts:
        return None, False

    for base, is_draft in ((DRAFT_SITE_DIR, True), (SITE_DIR, False)):
        if not base.exists():
            continue
        candidate = base / rel if rel else base / "index.html"
        if candidate.is_dir():
            candidate = candidate / "index.html"
        try:
            resolved = candidate.resolve(strict=True)
            resolved.relative_to(base.resolve())
        except (OSError, ValueError):
            continue
        if resolved.is_file():
            return resolved, is_draft
    return None, False


def _is_editable_article(file_path: Path, is_draft: bool) -> bool:
    if file_path.suffix.lower() != ".html":
        return False
    if is_draft:
        return True
    blog_dir = (SITE_DIR / "blog").resolve()
    try:
        rel = file_path.resolve().relative_to(blog_dir)
    except ValueError:
        return False
    return len(rel.parts) >= 2


def resolve_editable_html(url_path: str) -> Path | None:
    """Resolve a URL path to an editable .html file in drafts/site/ or site/blog/<slug>/."""
    file_path, is_draft = resolve_path(url_path)
    if file_path is None or not _is_editable_article(file_path, is_draft):
        return None
    return file_path


def _clean_text(fragment: str) -> str:
    return " ".join(html.unescape(TAG_RE.sub("", fragment)).split())


def inject_local_drafts_list(html_text: str) -> str:
    """Append a local-only list of drafts/site/blog/*/ articles to /blog/."""
    draft_blog = DRAFT_SITE_DIR / "blog"
    if not draft_blog.is_dir():
        return html_text
    items: list[tuple[float, str]] = []
    for entry in sorted(draft_blog.iterdir()):
        if not entry.is_dir():
            continue
        index = entry / "index.html"
        if not index.is_file():
            continue
        try:
            src = index.read_text(encoding="utf-8")
        except OSError:
            continue
        if not ARTICLE_RE.search(src):
            continue
        h1_m = H1_RE.search(src)
        title = _clean_text(h1_m.group(1)) if h1_m else entry.name
        sub_m = SUBTITLE_RE.search(src)
        dek = _clean_text(sub_m.group(1)) if sub_m else ""
        meta_m = META_RE.search(src)
        date_str = _clean_text(meta_m.group(1)) if meta_m else ""
        meta_label = f"{date_str} · draft" if date_str else "draft"
        dek_html = f'\n            <p class="post-dek">{html.escape(dek)}</p>' if dek else ""
        li = (
            "          <li>\n"
            f'            <a class="post-title" href="/blog/{html.escape(entry.name)}/">{html.escape(title)}</a>\n'
            f'            <span class="meta">{html.escape(meta_label)}</span>{dek_html}\n'
            "          </li>"
        )
        items.append((index.stat().st_mtime, li))
    if not items:
        return html_text
    items.sort(key=lambda pair: pair[0], reverse=True)
    section = (
        "\n        <h2>Local drafts</h2>\n"
        '        <ul class="post-list">\n'
        + "\n".join(li for _, li in items)
        + "\n        </ul>\n      </main>"
    )
    return html_text.replace("      </main>", section, 1) if "      </main>" in html_text else html_text.replace("</main>", section, 1)


class PreviewHandler(http.server.BaseHTTPRequestHandler):
    def do_HEAD(self) -> None:
        self._serve(head_only=True)

    def do_GET(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path in EDITOR_ASSETS:
            self._serve_editor_asset(parsed.path, head_only=False)
            return
        if parsed.path == "/__draft_edit/stat":
            self._handle_stat(parsed.query)
            return
        self._serve(head_only=False)

    def do_POST(self) -> None:
        parsed = urlsplit(self.path)
        if parsed.path not in ("/__draft_edit/save", "/__draft_edit/undo", "/__draft_edit/redo"):
            self._send_json(404, {"error": "Not found"})
            return
        if not self._check_local_post_headers():
            return
        payload = self._read_json_body()
        if payload is None:
            return
        if parsed.path == "/__draft_edit/save":
            self._handle_save(payload)
        elif parsed.path == "/__draft_edit/undo":
            self._handle_history_step(payload, direction="undo")
        elif parsed.path == "/__draft_edit/redo":
            self._handle_history_step(payload, direction="redo")

    def _check_local_post_headers(self) -> bool:
        if self.headers.get("X-Draft-Editor") != "1":
            self._send_json(403, {"error": "Missing X-Draft-Editor header"})
            return False
        origin = self.headers.get("Origin")
        if origin:
            o = urlsplit(origin)
            same_host = o.netloc.lower() == self.headers.get("Host", "").lower()
            if o.scheme not in ("http", "https") or (
                o.hostname not in ("127.0.0.1", "localhost") and not same_host
            ):
                self._send_json(403, {"error": "Disallowed Origin"})
                return False
        return True

    def _read_json_body(self) -> dict | None:
        raw_len = self.headers.get("Content-Length")
        try:
            length = int(raw_len or "0")
        except ValueError:
            self._send_json(400, {"error": "Invalid Content-Length"})
            return None
        if length <= 0 or length > MAX_BODY_BYTES:
            self._send_json(400, {"error": "Invalid request body size"})
            return None
        raw = self.rfile.read(length)
        try:
            data = json.loads(raw.decode("utf-8"))
        except (UnicodeDecodeError, json.JSONDecodeError):
            self._send_json(400, {"error": "Invalid JSON body"})
            return None
        if not isinstance(data, dict):
            self._send_json(400, {"error": "JSON body must be an object"})
            return None
        return data

    def _send_json(self, status: int, obj: dict) -> None:
        body = json.dumps(obj, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _serve_editor_asset(self, route: str, head_only: bool) -> None:
        asset_path, ctype = EDITOR_ASSETS[route]
        if not asset_path.is_file():
            self.send_error(404)
            return
        data = asset_path.read_bytes()
        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _handle_stat(self, query: str) -> None:
        params = parse_qs(query)
        target_path = (params.get("path") or [""])[0]
        file_path = resolve_editable_html(target_path)
        if file_path is None:
            self._send_json(404, {"error": "Draft file not found"})
            return
        raw = file_path.read_bytes()
        undo_depth, redo_depth = HISTORY.depths(file_path)
        self._send_json(
            200,
            {
                "hash": sha256_bytes(raw),
                "mtime": file_path.stat().st_mtime,
                "undoDepth": undo_depth,
                "redoDepth": redo_depth,
            },
        )

    def _handle_save(self, payload: dict) -> None:
        target_path = str(payload.get("path", ""))
        base_hash = str(payload.get("baseHash", ""))
        force = bool(payload.get("force", False))
        ops = payload.get("ops")

        file_path = resolve_editable_html(target_path)
        if file_path is None:
            self._send_json(404, {"error": "Editable file not found"})
            return
        if not isinstance(ops, dict):
            self._send_json(400, {"error": "ops must be an object"})
            return

        with WRITE_LOCK:
            current_bytes = file_path.read_bytes()
            current_hash = sha256_bytes(current_bytes)
            if not force and base_hash and base_hash != current_hash:
                self._send_json(
                    409,
                    {
                        "error": "File changed on disk",
                        "currentHash": current_hash,
                    },
                )
                return

            current_text = current_bytes.decode("utf-8")
            try:
                updated_text, changed_count = apply_block_ops(current_text, ops)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
                return

            if changed_count > 0:
                updated_bytes = updated_text.encode("utf-8")
                undo_depth, redo_depth = HISTORY.push_before_save(file_path, current_bytes)
                atomic_write_bytes(file_path, updated_bytes)
                new_hash = sha256_bytes(updated_bytes)
            else:
                updated_text = current_text
                new_hash = current_hash
                undo_depth, redo_depth = HISTORY.depths(file_path)

            new_blocks = parse_editable_blocks(updated_text)

        self._send_json(
            200,
            {
                "ok": True,
                "hash": new_hash,
                "changed": changed_count,
                "undoDepth": undo_depth,
                "redoDepth": redo_depth,
                "blocks": [{"id": b.id, "tag": b.tag} for b in new_blocks],
            },
        )

    def _handle_history_step(self, payload: dict, *, direction: str) -> None:
        target_path = str(payload.get("path", ""))
        base_hash = str(payload.get("baseHash", ""))
        file_path = resolve_editable_html(target_path)
        if file_path is None:
            self._send_json(404, {"error": "Editable file not found"})
            return

        with WRITE_LOCK:
            current_bytes = file_path.read_bytes()
            current_hash = sha256_bytes(current_bytes)
            if base_hash and base_hash != current_hash:
                self._send_json(409, {"error": "File changed on disk", "currentHash": current_hash})
                return

            if direction == "undo":
                restored, undo_depth, redo_depth = HISTORY.pop_undo(file_path, current_bytes)
            else:
                restored, undo_depth, redo_depth = HISTORY.pop_redo(file_path, current_bytes)

            if restored is None:
                self._send_json(400, {"error": f"Nothing to {direction}"})
                return

            atomic_write_bytes(file_path, restored)
            new_hash = sha256_bytes(restored)

        self._send_json(
            200,
            {
                "ok": True,
                "hash": new_hash,
                "undoDepth": undo_depth,
                "redoDepth": redo_depth,
            },
        )

    def _send_not_found(self, head_only: bool) -> None:
        not_found = SITE_DIR / "404.html"
        data = not_found.read_bytes() if not_found.is_file() else b"Not found\n"
        self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _send_plain(self, status: int, message: str, head_only: bool) -> None:
        data = (message.rstrip("\n") + "\n").encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "text/plain; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _serve_read_page(self, slug: str, parsed: SplitResult, head_only: bool) -> None:
        parent_path, is_draft = resolve_path(f"/blog/{slug}/")
        if (
            parent_path is None
            or parent_path.name != "index.html"
            or parent_path.parent.name != slug
        ):
            self._send_not_found(head_only)
            return
        try:
            source = parent_path.read_text(encoding="utf-8")
        except OSError:
            self._send_not_found(head_only)
            return
        if not ARTICLE_RE.search(source):
            self._send_not_found(head_only)
            return
        if not parsed.path.endswith("/"):
            target = f"/blog/{slug}/read/" + (f"?{parsed.query}" if parsed.query else "")
            self.send_response(301)
            self.send_header("Location", target)
            self.end_headers()
            return
        try:
            rendered = render_read_page(source, slug=slug)
        except ValueError as exc:
            self.log_message("read page render failed for %s: %s", slug, exc)
            self._send_plain(500, f"read page render failed for {slug}: {exc}", head_only)
            return
        data = rendered.encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if is_draft:
            self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def _serve(self, head_only: bool) -> None:
        parsed = urlsplit(self.path)
        raw_path = parsed.path

        if raw_path in EDITOR_ASSETS:
            self._serve_editor_asset(raw_path, head_only=head_only)
            return

        read_match = READ_ROUTE_RE.match(raw_path)
        if read_match:
            slug = read_match.group(1)
            if slug not in (".", "..", "read"):
                self._serve_read_page(slug, parsed, head_only)
                return

        # Redirect bare directory paths without trailing slash (e.g. /blog/valis -> /blog/valis/)
        if not raw_path.endswith("/") and "." not in posixpath.basename(raw_path):
            rel = posixpath.normpath(unquote(raw_path)).lstrip("/")
            for base in (DRAFT_SITE_DIR, SITE_DIR):
                if (base / rel).is_dir():
                    target = f"{raw_path}/" + (f"?{parsed.query}" if parsed.query else "")
                    self.send_response(301)
                    self.send_header("Location", target)
                    self.end_headers()
                    return

        file_path, is_draft = resolve_path(raw_path)
        if file_path is None:
            self._send_not_found(head_only)
            return

        data = file_path.read_bytes()
        ctype, _ = mimetypes.guess_type(str(file_path))
        if not ctype:
            ctype = "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript", "image/svg+xml"):
            ctype = f"{ctype}; charset=utf-8"

        if file_path.suffix == ".html":
            if not is_draft and file_path.resolve() == (SITE_DIR / "blog" / "index.html").resolve():
                data = inject_local_drafts_list(data.decode("utf-8", errors="replace")).encode("utf-8")
            elif _is_editable_article(file_path, is_draft):
                file_hash = sha256_bytes(data)
                undo_depth, redo_depth = HISTORY.depths(file_path)
                try:
                    file_rel = str(file_path.relative_to(ROOT.resolve()))
                except ValueError:
                    file_rel = file_path.name
                injected = inject_editor_markup(
                    data.decode("utf-8", errors="replace"),
                    url_path=raw_path,
                    file_rel=file_rel,
                    file_hash=file_hash,
                    undo_depth=undo_depth,
                    redo_depth=redo_depth,
                )
                data = injected.encode("utf-8")

        self.send_response(200)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(data)))
        self.send_header("Cache-Control", "no-store")
        if is_draft:
            self.send_header("X-Robots-Tag", "noindex, nofollow")
        self.end_headers()
        if not head_only:
            self.wfile.write(data)

    def log_message(self, fmt: str, *args: object) -> None:
        msg = html.escape(fmt % args)
        print(f"[dev] {self.address_string()} {msg}", flush=True)


def main() -> None:
    parser = argparse.ArgumentParser(description="Local preview server with drafts/site overlay")
    parser.add_argument("--host", default="127.0.0.1")
    parser.add_argument("--port", type=int, default=3001)
    args = parser.parse_args()

    server = http.server.ThreadingHTTPServer((args.host, args.port), PreviewHandler)
    print(f"Previewing site/ + drafts/site/ on http://{args.host}:{args.port}/", flush=True)
    print(f"Blog: http://{args.host}:{args.port}/blog/", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nStopped.")


if __name__ == "__main__":
    main()
