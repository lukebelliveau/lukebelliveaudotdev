# lukebelliveaudotdev Repo Instructions

Read `README.md` for site layout, preview server, CSS syncing, and GitHub Pages deployment.

## Commits & Pushes
- **Private drafts repo (`drafts/`, `lukebelliveau/lukebelliveaudotdev-drafts`):** Standing permission to commit and push to `origin main` without asking. When Luke finishes a draft or says "save", "save as draft", or "save it", commit the draft changes and push `origin main` in `drafts/` immediately. Never ask permission to commit or push drafts.
- **Public site repo (`lukebelliveau/lukebelliveaudotdev`):** Pushing to `main` deploys live to `https://www.lukebelliveau.dev` via GitHub Pages.
  - Never move a draft into `site/` or push live site content unless Luke asks to publish or make that live change.
  - Once Luke asks to publish a post or make a live site/repo change, commit and push to `origin main` without asking a second confirmation question.
- Stage only your task's files (preserve unrelated WIP in the working tree). Keep commit messages brief and lowercase with zero AI attribution (`Co-authored-by`, etc.).

## Publishing & Preview Workflow
- Drafts live under `drafts/site/blog/<slug>/index.html` with `<meta name="robots" content="noindex, nofollow" />`, `.draft-strip`, and `<link rel="stylesheet" href="/style.css" />`.
- Preview drafts with `python3 scripts/dev-server.py` (default `http://127.0.0.1:3001/`). Check if it is already running before spawning another instance.
- **Link pages via localhost, not file paths:** When referring to blog posts, drafts, or site pages in replies to Luke, always link to the local preview URL (`http://127.0.0.1:3001/...`, e.g. `http://127.0.0.1:3001/blog/speculative-decoding/`), plus `https://www.lukebelliveau.dev/...` after a live push. Never send filesystem paths or `file://` links for rendered HTML pages — reserve file paths for non-page files (scripts, CSS, config, `sitemap.xml`).
- When publishing a draft: move it to `site/blog/<slug>/`, strip the `noindex` meta tag and `.draft-strip`, add the Cloudflare Web Analytics beacon and `/blog/index.html` entry, run `python3 scripts/sync-css.py` to inline minified CSS, remove the `drafts/site/blog/<slug>/` copy, and commit and push both repos.
