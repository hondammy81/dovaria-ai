"""Web search and safe public page reading for Dovaria AI.

Search uses DuckDuckGo Lite (keyless, verified live Dec 22, 2026).
Page reading is SSRF-guarded: http/https only, every resolved address
must be public, redirects are re-validated hop by hop, response size
and time are capped, and only text-like content is returned.
"""
from __future__ import annotations

import html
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
    return html.unescape(re.sub(r"<[^>]+>", "", fragment)).strip()


def _ddg_search(query: str, limit: int) -> list[dict]:
    url = ("https://lite.duckduckgo.com/lite/?q="
           + urllib.parse.quote_plus(query))
    _, body, _ = fetch_public(url, max_bytes=400_000, browser_ua=True)
    page = body.decode("utf-8", "replace")
    snippets = [_clean(s) for s in _SNIPPET_RE.findall(page)]
    results = []
    for i, (href, title) in enumerate(_RESULT_RE.findall(page)):
        href = html.unescape(href)
        if "uddg=" in href:
            qs = urllib.parse.parse_qs(urllib.parse.urlparse(href).query)
            href = (qs.get("uddg") or [href])[0]
        if href.startswith("//"):
            href = "https:" + href
        if not href.startswith(("http://", "https://")):
            continue
        results.append({"title": _clean(title), "url": href,
                        "snippet": snippets[i] if i < len(snippets) else ""})
        if len(results) >= limit:
            break
    return results


_BRAVE_BLOCK_RE = re.compile(
    r'data-type="web".*?<cite[^>]*>(.*?)</cite>.*?'
    r'class="title search-snippet-title[^"]*" title="([^"]*)".*?'
    r'class="generic-snippet[^"]*">(.*?)</div>', re.S)


def _brave_search(query: str, limit: int) -> list[dict]:
    url = ("https://search.brave.com/search?q="
           + urllib.parse.quote_plus(query))
    _, body, _ = fetch_public(url, max_bytes=900_000, browser_ua=True)
    page = body.decode("utf-8", "replace")
    results = []
    for cite, title, snippet in _BRAVE_BLOCK_RE.findall(page):
        cite_text = _clean(cite).replace("›", "/").replace(" ", "")
        if not cite_text.startswith("http"):
            cite_text = "https://" + cite_text
        results.append({"title": html.unescape(title), "url": cite_text,
                        "snippet": _clean(snippet)[:300]})
        if len(results) >= limit:
            break
    return results


def web_search(query: str, limit: int = 6) -> list[dict]:
    """Keyless search: DuckDuckGo Lite, Brave fallback when DDG
    rate-limits the shared IP (anomaly page). [{title,url,snippet}]."""
    query = query.strip()[:200]
    if not query:
        raise UnsafeURLError("Search needs a query.")
    errors = []
    for engine in (_ddg_search, _brave_search):
        try:
            results = engine(query, limit)
            if results:
                return results
        except UnsafeURLError as exc:
            errors.append(str(exc))
    if errors:
        raise UnsafeURLError("Search routes are rate limited right now. "
                             "Try again in a few minutes.")
    return []
