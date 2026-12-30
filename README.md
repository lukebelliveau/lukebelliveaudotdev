# lukebelliveaudotdev

Personal website at https://www.lukebelliveau.dev. Plain HTML and CSS, no
build step.

## Local development

Serve the site directory:

    python3 -m http.server 3001 --bind 127.0.0.1 --directory site

Then open http://127.0.0.1:3001/. Links and assets use root paths, so open the
site through a server rather than as files.

To preview drafts under `drafts/site/` at their real URLs (with the inline
prose editor and `/blog/<slug>/read/` pages), use the preview server
instead:

    python3 scripts/dev-server.py

It serves the same read pages in memory, appends any local drafts under
`drafts/site/blog/` to `/blog/`, and enables inline editing for blog posts in
both `drafts/site/blog/` and `site/blog/`.

## Layout

- `site/` is published as-is. Each page is an `index.html` in its own directory,
  so URLs stay `/projects/`, `/background/` and so on.
- Unpublished drafts live under `drafts/site/blog/<slug>/` (tracked in the
  private `lukebelliveaudotdev-drafts` repo). Publishing a post moves it into
  `site/blog/<slug>/` and removes the copy from `drafts/site/blog/` so each
  post has one source of truth.
- `site/style.css` is the stylesheet source of truth. After editing it, run
  `python3 scripts/sync-css.py` to minify and inline it into each page's `<head>`
  so first paint takes a single round-trip.
- The header and footer are repeated in each page. Change them everywhere when
  editing navigation.
- `scripts/read_pages.py` generates a chrome-less copy of every article at
  `/blog/<slug>/read/` (no site header, footer, or in-article back-nav) so
  a post can be shared as just the text. The copies are generated at deploy
  time and never committed.

## CV

The CV source is `cv/index.html`. After editing, regenerate the PDF used by
the site's CV links. From the repository root on macOS with Chrome installed:

```sh
cv_profile_dir=$(mktemp -d "${TMPDIR:-/tmp}/cv-print.XXXXXX")
"/Applications/Google Chrome.app/Contents/MacOS/Google Chrome" \
  --headless --disable-gpu --no-first-run --no-default-browser-check \
  --user-data-dir="$cv_profile_dir" --no-pdf-header-footer \
  --print-to-pdf="$PWD/site/files/Luke_Belliveau_CV.pdf" \
  "file://$PWD/cv/index.html"
```

Open the generated PDF and check that it remains two pages with no clipped
text or awkward breaks before publishing. The source sets US Letter paper
and print margins; browser headers and footers are disabled by the command.

## Deployment

Pushing to main runs `.github/workflows/pages.yml`, which runs
`python3 scripts/read_pages.py --src site --out _site` to stage `site/` to
`_site/` and write the `/blog/<slug>/read/` pages, then uploads `_site/` to
GitHub Pages. The custom domain is set in the repository's Pages settings.

To inspect the exact deploy artifact locally:

    python3 scripts/read_pages.py --src site --out _site
    python3 scripts/lubaloop_pages.py --src site --out _site
    python3 -m http.server 3002 --bind 127.0.0.1 --directory _site

## lubaloop.org blog

`lubaloop.org` serves the blog without the lukebelliveau.dev header and footer.
The workflow writes noindex chrome-less copies to `_site/lubaloop/` with
`scripts/lubaloop_pages.py`: `/blog/` becomes `_site/lubaloop/index.html` and
`/blog/<slug>/` becomes `_site/lubaloop/blog/<slug>/index.html`, with titles,
canonical URLs, and social cards pointing at lubaloop.org.

`lubaloop/worker.js` is a Cloudflare Worker in front of GitHub Pages that maps
those paths, serves only the blog pages and their assets, and redirects `/` to
`/blog/`. Deploy it from `lubaloop/` after `npx wrangler login`:

    npx wrangler deploy

`lubaloop/wrangler.toml` attaches `lubaloop.org` and `www.lubaloop.org` as
custom domains, which requires `lubaloop.org` to be a zone on the Cloudflare
account you deploy to. To preview the generated pages with the Worker's
routing locally, run the deploy-artifact commands above, serve `_site/` on port
3002, and in another terminal run `npx wrangler dev --port 8787 --var
ORIGIN:http://127.0.0.1:3002` from `lubaloop/`; open
`http://127.0.0.1:8787/blog/`.
