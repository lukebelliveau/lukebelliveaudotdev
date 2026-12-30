const DEFAULT_ORIGIN = "https://www.lukebelliveau.dev";
const SLUG = "([A-Za-z0-9][A-Za-z0-9._-]*)";
const POST_PATH = new RegExp(`^/blog/${SLUG}/(?:index\\.html)?$`);
const SLUG_PATH = new RegExp(`^/blog/${SLUG}$`);
const READ_PATH = new RegExp(`^/blog/${SLUG}/read(?:/(?:index\\.html)?)?$`);
const ASSET_PATH = new RegExp(
  `^/blog/${SLUG}/[A-Za-z0-9][A-Za-z0-9._-]*\\.(?:jpe?g|png|gif|webp|avif|svg|ico|mp4|webm|pdf)$`,
  "i",
);
const STATIC_ASSETS = new Set(["/favicon.ico", "/favicon.svg", "/images/og-lubaloop.png"]);
const ORIGIN_HEADERS = new Set([
  "content-type",
  "cache-control",
  "etag",
  "last-modified",
  "vary",
  "accept-ranges",
  "content-range",
]);
const REQUEST_HEADERS = ["accept", "if-none-match", "if-modified-since", "range", "if-range"];

const NOT_FOUND_HTML = `<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8" />
<meta name="viewport" content="width=device-width, initial-scale=1" />
<meta name="robots" content="noindex, nofollow" />
<title>Not found - lubaloop</title>
<style>
:root{color-scheme:light dark;--bg:#ffffff;--text:#111111;--muted:#555555;--orange:#ff5c00}
@media (prefers-color-scheme:dark){:root{--bg:#0d0d0d;--text:#f3f3f3;--muted:#a0a0a0;--orange:#ff6a00}}
body{margin:0;background:var(--bg);color:var(--text);font:400 18px/1.68 "Charter","Iowan Old Style",ui-serif,Georgia,serif}
main{max-width:40rem;margin:0 auto;padding:3.5rem 1.25rem}
a{color:var(--text);text-decoration-color:var(--orange);text-underline-offset:.22em}
p{color:var(--muted)}
</style>
</head>
<body>
<main>
<h1>Not found</h1>
<p>That page isn't here. <a href="/blog/">Back to the blog</a>.</p>
</main>
</body>
</html>
`;

function buildUrl(base, path, search = "") {
  const url = new URL(base);
  const origin = url.origin;
  url.pathname = path;
  url.search = search;
  if (url.origin !== origin) {
    throw new Error("unexpected origin");
  }
  return url;
}

function redirect(location, status = 301) {
  return new Response(null, { status, headers: { location } });
}

function notFound(method) {
  return new Response(method === "HEAD" ? null : NOT_FOUND_HTML, {
    status: 404,
    headers: {
      "content-type": "text/html; charset=utf-8",
      "cache-control": "public, max-age=60",
      "x-content-type-options": "nosniff",
      "x-robots-tag": "noindex, nofollow",
    },
  });
}

async function fetchOrigin(origin, path, request) {
  const headers = new Headers();
  for (const name of REQUEST_HEADERS) {
    const value = request.headers.get(name);
    if (value) headers.set(name, value);
  }
  return fetch(buildUrl(origin, path), {
    method: request.method,
    headers,
    redirect: "manual",
    cf: {
      cacheEverything: true,
      cacheTtlByStatus: { "200-299": 600, 404: 60, "500-599": 0 },
    },
  });
}

function cleanResponse(response, publicOrigin, origin, { html = false } = {}) {
  const headers = new Headers();
  for (const [name, value] of response.headers) {
    if (ORIGIN_HEADERS.has(name.toLowerCase())) headers.set(name, value);
  }
  const location = response.headers.get("location");
  if (location) {
    headers.set("location", location.replaceAll(origin, publicOrigin));
  }
  headers.set("x-content-type-options", "nosniff");
  if (html) {
    headers.set("x-robots-tag", "noindex, nofollow");
  }
  return new Response(response.body, { status: response.status, headers });
}

export default {
  async fetch(request, env) {
    const url = new URL(request.url);
    if (url.hostname === "www.lubaloop.org") {
      url.protocol = "https:";
      url.hostname = "lubaloop.org";
      return redirect(url.toString(), 301);
    }
    if (request.method !== "GET" && request.method !== "HEAD") {
      return new Response("Method Not Allowed\n", {
        status: 405,
        headers: { allow: "GET, HEAD" },
      });
    }

    const origin = (env && env.ORIGIN) || DEFAULT_ORIGIN;
    const publicOrigin = url.origin;
    const path = url.pathname;
    const search = url.search;

    if (path === "/" || path === "/index.html") {
      return redirect(buildUrl(publicOrigin, "/blog/", search).toString(), 302);
    }
    if (path === "/blog" || path === "/blog/index.html") {
      return redirect(buildUrl(publicOrigin, "/blog/", search).toString(), 301);
    }
    if (path === "/robots.txt") {
      return new Response(request.method === "HEAD" ? null : "User-agent: *\nAllow: /\n", {
        headers: {
          "content-type": "text/plain; charset=utf-8",
          "cache-control": "public, max-age=3600",
          "x-content-type-options": "nosniff",
        },
      });
    }

    const readMatch = path.match(READ_PATH);
    if (readMatch) {
      return redirect(buildUrl(publicOrigin, `/blog/${readMatch[1]}/`, search).toString(), 301);
    }
    const slugMatch = path.match(SLUG_PATH);
    if (slugMatch) {
      return redirect(buildUrl(publicOrigin, `/blog/${slugMatch[1]}/`, search).toString(), 301);
    }

    let originPath;
    let isHtml = false;
    if (path === "/blog/") {
      originPath = "/lubaloop/index.html";
      isHtml = true;
    } else {
      const postMatch = path.match(POST_PATH);
      if (postMatch) {
        if (path.endsWith("/index.html")) {
          return redirect(buildUrl(publicOrigin, `/blog/${postMatch[1]}/`, search).toString(), 301);
        }
        originPath = `/lubaloop/blog/${postMatch[1]}/index.html`;
        isHtml = true;
      } else if (ASSET_PATH.test(path) || STATIC_ASSETS.has(path)) {
        originPath = path;
      } else {
        return notFound(request.method);
      }
    }

    const response = await fetchOrigin(origin, originPath, request);
    if (response.status === 404) {
      await response.body?.cancel();
      return notFound(request.method);
    }
    return cleanResponse(response, publicOrigin, origin, { html: isHtml });
  },
};
