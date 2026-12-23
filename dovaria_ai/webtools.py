"""Web search and safe public page reading for Dovaria AI.

Search is keyless and multi-route. Bing HTML and Marginalia's public
JSON endpoint run before DuckDuckGo Lite and Brave because the latter
two rate-limited Render's shared address on Dec 22, 2026.
Page reading is SSRF-guarded: http/https only, every resolved address
must be public, redirects are re-validated hop by hop, response size
and time are capped, and only text-like content is returned.
"""
from __future__ import annotations

import base64
import html
import json
import ipaddress
import re
import socket
import urllib.error
import urllib.parse
import urllib.request
from html.parser import HTMLParser

_UA = "DovariaAI/1.0 (+https://dovaria-ai.onrender.com)"
MAX_PAGE_BYTES = 600_000
MAX_TEXT_CHARS = 12_000
TIMEOUT_S = 15


class UnsafeURLError(ValueError):
    def __init__(self, message, status=None, retry_after=None):
        super().__init__(message)
        self.status = status
        self.retry_after = retry_after


def _check_host(host: str) -> None:
    if not host or host.lower() in ("localhost",):
        raise UnsafeURLError("That host is not a public address.")
    try:
        infos = socket.getaddrinfo(host, None)
    except socket.gaierror as exc:
        raise UnsafeURLError(f"Could not resolve {host}.") from exc
    if not infos:
        raise UnsafeURLError(f"Could not resolve {host}.")
    try:
        ipaddress.ip_address(host)
        literal = True
    except ValueError:
        literal = False
    for info in infos:
        ip = ipaddress.ip_address(info[4][0])
        # Some DNS proxies map public hostnames into the 198.18.0.0/15
        # benchmarking range. Allow that only for hostname lookups,
        # never for literal IP URLs an attacker could aim directly.
        if (not literal and isinstance(ip, ipaddress.IPv4Address)
                and ip in ipaddress.ip_network("198.18.0.0/15")):
            continue
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_multicast or ip.is_reserved or ip.is_unspecified):
            raise UnsafeURLError("That address is not public. I only read "
                                 "public web pages.")


def validate_public_url(url: str) -> str:
    parsed = urllib.parse.urlparse(url.strip())
    if parsed.scheme not in ("http", "https"):
        raise UnsafeURLError("Only http and https pages can be read.")
    if parsed.username or parsed.password:
        raise UnsafeURLError("URLs with embedded credentials are refused.")
    _check_host(parsed.hostname or "")
    return url.strip()


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


_BROWSER_UA = ("Mozilla/5.0 (X11; Linux x86_64) AppleWebKit/537.36 "
               "(KHTML, like Gecko) Chrome/120 Safari/537.36")


def fetch_public(url: str, max_bytes: int = MAX_PAGE_BYTES,
                 timeout: float = TIMEOUT_S,
                 browser_ua: bool = False) -> tuple[str, bytes, str]:
    """Fetch a public URL. Returns (final_url, body, content_type)."""
    opener = urllib.request.build_opener(_NoRedirect)
    current = validate_public_url(url)
    for _ in range(4):
        req = urllib.request.Request(current, headers={
            "User-Agent": _BROWSER_UA if browser_ua else _UA,
            "Accept": "text/html,text/plain,*/*;q=0.5",
            "Accept-Language": "en-US,en;q=0.8"})
        try:
            with opener.open(req, timeout=timeout) as resp:
                ctype = resp.headers.get_content_type()
                body = resp.read(max_bytes + 1)
                if len(body) > max_bytes:
                    body = body[:max_bytes]
                return current, body, ctype
        except urllib.error.HTTPError as exc:
            if exc.code in (301, 302, 303, 307, 308):
                location = exc.headers.get("Location")
                if not location:
                    raise UnsafeURLError("Redirect with no destination.") from exc
                current = validate_public_url(
                    urllib.parse.urljoin(current, location))
                continue
            retry = exc.headers.get("Retry-After") if exc.headers else None
            raise UnsafeURLError(
                f"That page answered HTTP {exc.code}.", status=exc.code,
                retry_after=int(retry) if retry and retry.isdigit() else None,
            ) from exc
        except Exception as exc:
            if isinstance(exc, UnsafeURLError):
                raise
            raise UnsafeURLError(f"Could not fetch that page: "
                                 f"{type(exc).__name__}.") from exc
    raise UnsafeURLError("Too many redirects.")


class _TextExtractor(HTMLParser):
    SKIP = {"script", "style", "noscript", "svg", "head", "nav", "footer"}

    def __init__(self):
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.title = ""
        self._skip = 0
        self._in_title = False

    def handle_starttag(self, tag, attrs):
        if tag in self.SKIP:
            self._skip += 1
        if tag == "title":
            self._in_title = True
        if tag in ("p", "br", "li", "h1", "h2", "h3", "tr"):
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if tag in self.SKIP and self._skip:
            self._skip -= 1
        if tag == "title":
            self._in_title = False

    def handle_data(self, data):
        if self._in_title:
            self.title += data
        elif not self._skip:
            text = data.strip()
            if text:
                self.parts.append(text)


def html_to_text(body: bytes) -> tuple[str, str]:
    parser = _TextExtractor()
    try:
        parser.feed(body.decode("utf-8", "replace"))
    except Exception:
        pass
    text = re.sub(r"\n{3,}", "\n\n", "\n".join(parser.parts))
    text = re.sub(r"[ \t]{2,}", " ", text).strip()
    return parser.title.strip(), text[:MAX_TEXT_CHARS]


def read_page(url: str) -> dict:
    final, body, ctype = fetch_public(url)
    if ctype in ("text/html", "application/xhtml+xml"):
        title, text = html_to_text(body)
    elif ctype.startswith("text/") or ctype == "application/json":
        title, text = "", body.decode("utf-8", "replace")[:MAX_TEXT_CHARS]
    else:
        raise UnsafeURLError(f"That link is {ctype}, not a readable page.")
    if not text:
        raise UnsafeURLError("That page had no readable text.")
    return {"url": final, "title": title, "text": text}


_RESULT_RE = re.compile(
    r"<a[^>]+href=['\"]([^'\"]+)['\"][^>]*class=['\"]result-link['\"][^>]*>"
    r"(.*?)</a>", re.S | re.I)
_SNIPPET_RE = re.compile(
    r"<td[^>]*class=['\"]result-snippet['\"][^>]*>(.*?)</td>", re.S | re.I)


def _clean(fragment: str) -> str:
    text = html.unescape(re.sub(r"<[^>]+>", " ", str(fragment)))
    return re.sub(r"\s+", " ", text).strip()


def _valid_result(title, url, snippet=""):
    title, url = _clean(title), html.unescape(str(url or "")).strip()
    if url.startswith("//"):
        url = "https:" + url
    if not title or not url.startswith(("http://", "https://")):
        return None
    return {"title": title[:300], "url": url,
            "snippet": _clean(snippet)[:500]}


def _dedupe(results, limit):
    seen, out = set(), []
    for result in results:
        if not result or result["url"] in seen:
            continue
        seen.add(result["url"])
        out.append(result)
        if len(out) >= limit:
            break
    return out


def _ddg_search(query: str, limit: int) -> list[dict]:
    url = ("https://lite.duckduckgo.com/lite/?q="
           + urllib.parse.quote_plus(query))
    _, body, _ = fetch_public(url, max_bytes=400_000, timeout=10,
                              browser_ua=True)
    page = body.decode("utf-8", "replace")
    snippets = [_clean(s) for s in _SNIPPET_RE.findall(page)]
    results = []
    for i, (href, title) in enumerate(_RESULT_RE.findall(page)):
        href = html.unescape(href)
        if "uddg=" in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            href = (qs.get("uddg") or [href])[0]
        results.append(_valid_result(
            title, href, snippets[i] if i < len(snippets) else ""))
    return _dedupe(results, limit)


_BRAVE_BLOCK_RE = re.compile(
    r'data-type="web".*?<cite[^>]*>(.*?)</cite>.*?'
    r'class="title search-snippet-title[^"]*" title="([^"]*)".*?'
    r'class="generic-snippet[^"]*">(.*?)</div>', re.S)


def _brave_search(query: str, limit: int) -> list[dict]:
    url = ("https://search.brave.com/search?q="
           + urllib.parse.quote_plus(query))
    _, body, _ = fetch_public(url, max_bytes=900_000, timeout=10,
                              browser_ua=True)
    page = body.decode("utf-8", "replace")
    results = []
    for cite, title, snippet in _BRAVE_BLOCK_RE.findall(page):
        cite_text = _clean(cite).replace("›", "/").replace(" ", "")
        if not cite_text.startswith("http"):
            cite_text = "https://" + cite_text
        results.append(_valid_result(title, cite_text, snippet))
    return _dedupe(results, limit)


_BING_BLOCK_RE = re.compile(
    r'<li[^>]+class="[^"]*\bb_algo\b[^"]*"[^>]*>(.*?)</li>', re.S | re.I)
_BING_LINK_RE = re.compile(
    r'<h2[^>]*>\s*<a[^>]+href=["\']([^"\']+)["\'][^>]*>(.*?)</a>',
    re.S | re.I)
_BING_SNIPPET_RE = re.compile(
    r'class="[^"]*\bb_caption\b[^"]*"[^>]*>.*?<p[^>]*>(.*?)</p>',
    re.S | re.I)
_BING_ANY_P_RE = re.compile(r"<p[^>]*>(.*?)</p>", re.S | re.I)


def _bing_destination(href: str) -> str:
    """Decode Bing's /ck/a?...&u=a1<base64url> click wrapper."""
    href = html.unescape(href)
    parsed = urllib.parse.urlparse(href)
    if parsed.netloc.endswith("bing.com") and parsed.path.startswith("/ck/"):
        encoded = (urllib.parse.parse_qs(parsed.query).get("u") or [""])[0]
        if encoded.startswith("a1"):
            encoded = encoded[2:]
        try:
            padded = encoded + "=" * (-len(encoded) % 4)
            decoded = base64.urlsafe_b64decode(padded).decode("utf-8")
            if decoded.startswith(("http://", "https://")):
                return decoded
        except Exception:
            pass
    return href


def parse_bing_html(page: str, limit: int = 6) -> list[dict]:
    results = []
    for block in _BING_BLOCK_RE.findall(page):
        match = _BING_LINK_RE.search(block)
        if not match:
            continue
        href = _bing_destination(match.group(1))
        host = urllib.parse.urlparse(href).netloc.lower()
        if host.endswith("bing.com") or host.endswith("microsoft.com"):
            continue
        snippet = _BING_SNIPPET_RE.search(block) or _BING_ANY_P_RE.search(block)
        results.append(_valid_result(
            match.group(2), href, snippet.group(1) if snippet else ""))
    return _dedupe(results, limit)


def _bing_search(query: str, limit: int) -> list[dict]:
    url = ("https://www.bing.com/search?q="
           + urllib.parse.quote_plus(query)
           + f"&count={max(limit, 10)}&setlang=en-US")
    _, body, _ = fetch_public(url, max_bytes=900_000, timeout=10,
                              browser_ua=True)
    return parse_bing_html(body.decode("utf-8", "replace"), limit)


def parse_marginalia_payload(payload, limit: int = 6) -> list[dict]:
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    return _dedupe([
        _valid_result(row.get("title"), row.get("url"),
                      row.get("description") or row.get("snippet") or "")
        for row in rows if isinstance(row, dict)], limit)


def _marginalia_search(query: str, limit: int) -> list[dict]:
    # Marginalia's documented public endpoint: no account or personal
    # key, shared rate limit, JSON results. It is a niche index, so it
    # backs up Bing rather than replacing mainstream search.
    url = ("https://api.marginalia.nu/public/search/"
           + urllib.parse.quote(query, safe="")
           + f"?count={limit}")
    _, body, _ = fetch_public(url, max_bytes=400_000, timeout=10)
    try:
        payload = json.loads(body.decode("utf-8", "replace"))
    except ValueError as exc:
        raise UnsafeURLError("Marginalia returned unreadable data.") from exc
    return parse_marginalia_payload(payload, limit)


def web_search(query: str, limit: int = 6) -> list[dict]:
    """Keyless search, ordered for shared-IP reliability.

    Bing (mainstream index, lighter bot wall) -> Marginalia public
    JSON (official endpoint, tolerant of automation, niche index) ->
    DuckDuckGo Lite -> Brave. The last two stay as fallbacks even
    though both rate-limited Render's shared IP on Dec 22, 2026.
    Failure is reported only after every route fails or returns no
    usable results, with each route's status named.
    """
    query = query.strip()[:200]
    if not query:
        raise UnsafeURLError("Search needs a query.")
    limit = max(1, min(10, int(limit)))
    engines = (("Bing", _bing_search),
               ("Marginalia", _marginalia_search),
               ("DuckDuckGo", _ddg_search),
               ("Brave", _brave_search))
    failures = []
    for name, engine in engines:
        try:
            results = engine(query, limit)
        except UnsafeURLError as exc:
            failures.append(f"{name} HTTP {exc.status}" if exc.status
                            else f"{name} unavailable")
            continue
        except Exception:
            failures.append(f"{name} unavailable")
            continue
        if results:
            return results
        failures.append(f"{name} no results")
    if all(item.endswith("no results") for item in failures):
        return []
    raise UnsafeURLError(
        "every free search route failed (" + "; ".join(failures) +
        "). Try again in a few minutes.")
