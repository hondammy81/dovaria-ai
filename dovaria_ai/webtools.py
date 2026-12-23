"""Web search and safe public page reading for Dovaria AI.

Search is multi-route. When TAVILY_API_KEY or EXA_API_KEY is set in
the environment, that keyed route runs first (Tavily basic, then Exa
lite only if Tavily returns too little relevant material, so free
credits are not spent twice on one question). Otherwise, and as
fallback or gap filler, Brave and DuckDuckGo Lite are tried and
merged when they answer; Bing HTML and Marginalia's public
JSON endpoint fill gaps when the preferred routes are rate-limited or
return too little. Every candidate is relevance-scored against the
query before it is shown, so a route returning unrelated pages cannot
fill the answer with junk. Page reading is SSRF-guarded: http/https
only, every resolved address must be public, redirects are
re-validated hop by hop, response size and time are capped, and only
text-like content is returned.
"""
from __future__ import annotations

import base64
import html
import json
import ipaddress
import math
import os
import re
import socket
import unicodedata
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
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


class SearchQualityError(UnsafeURLError):
    """Search routes answered, but nothing was relevant enough to show."""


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
           + urllib.parse.quote_plus(query) + "&kl=us-en")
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
           + urllib.parse.quote_plus(query)
           + "&country=US&search_lang=en&ui_lang=en-US&source=web")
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
           + f"&count={max(limit, 10)}&cc=US&mkt=en-US&setlang=en-US")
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


TAVILY_SEARCH_URL = "https://api.tavily.com/search"
EXA_SEARCH_URL = "https://api.exa.ai/search"


def _api_post_json(url: str, payload: dict, headers: dict) -> dict:
    """POST JSON to a fixed search API. Keys travel in headers only
    and are never logged or included in error messages."""
    request = urllib.request.Request(
        url, data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json",
                 "User-Agent": _UA, **headers}, method="POST")
    try:
        with urllib.request.urlopen(request, timeout=12) as resp:
            body = resp.read(MAX_PAGE_BYTES + 1)[:MAX_PAGE_BYTES]
    except urllib.error.HTTPError as exc:
        raise UnsafeURLError("Search API answered an error.",
                             status=exc.code) from exc
    except Exception as exc:
        raise UnsafeURLError("Search API could not be reached.") from exc
    try:
        data = json.loads(body.decode("utf-8", "replace"))
    except ValueError as exc:
        raise UnsafeURLError("Search API returned unreadable data.") from exc
    if not isinstance(data, dict):
        raise UnsafeURLError("Search API returned unreadable data.")
    return data


def parse_tavily_payload(payload, limit: int = 6) -> list[dict]:
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    return _dedupe([
        _valid_result(row.get("title"), row.get("url"),
                      row.get("content") or "")
        for row in rows if isinstance(row, dict)], limit)


def _tavily_search(query: str, limit: int) -> list[dict]:
    key = os.environ.get("TAVILY_API_KEY", "").strip()
    if not key:
        raise UnsafeURLError("Tavily key is not set.")
    # basic depth is 1 credit; advanced (2) is never used. No answer,
    # raw content, or images: those add cost or latency for nothing
    # the relevance filter needs.
    payload = {"query": query[:400], "search_depth": "basic",
               "max_results": max(1, min(10, limit)),
               "include_answer": False, "include_raw_content": False,
               "include_images": False, "chunks_per_source": 1}
    data = _api_post_json(TAVILY_SEARCH_URL, payload,
                          {"Authorization": f"Bearer {key}"})
    return parse_tavily_payload(data, limit)


def parse_exa_payload(payload, limit: int = 6) -> list[dict]:
    rows = payload.get("results") if isinstance(payload, dict) else None
    if not isinstance(rows, list):
        return []
    results = []
    for row in rows:
        if not isinstance(row, dict):
            continue
        highlights = row.get("highlights")
        if isinstance(highlights, list) and highlights:
            snippet = " ".join(str(h) for h in highlights)
        else:
            snippet = row.get("text") or row.get("summary") or ""
        results.append(_valid_result(row.get("title"), row.get("url"),
                                     snippet))
    return _dedupe(results, limit)


def _exa_search(query: str, limit: int) -> list[dict]:
    key = os.environ.get("EXA_API_KEY", "").strip()
    if not key:
        raise UnsafeURLError("Exa key is not set.")
    # lite is Exa's low-cost type; results above 10 cost extra, so the
    # count is capped at 10. Highlights only, no summary (extra cost,
    # unsupported on lite) and no live-crawl parameters (rejected).
    payload = {"query": query, "type": "lite",
               "numResults": max(1, min(10, limit)),
               "contents": {"highlights": True},
               "userLocation": "US"}
    data = _api_post_json(EXA_SEARCH_URL, payload, {"x-api-key": key})
    return parse_exa_payload(data, limit)



_STOPWORDS = {
    "a", "about", "an", "and", "are", "at", "be", "by", "do", "does",
    "find", "for", "from", "how", "i", "in", "is", "it", "look", "me",
    "near", "of", "on", "or", "please", "search", "the", "to", "up",
    "what", "when", "where", "who", "why", "with",
}
_GENERIC_TERMS = {
    "ai", "app", "best", "guide", "home", "homepage", "hours", "info",
    "information", "login", "news", "official", "online", "page",
    "price", "prices", "site", "top", "website",
}
_SYNONYMS = (
    {"address", "directions", "location"},
    {"career", "careers", "hiring", "job", "jobs"},
    {"college", "school", "university"},
    {"contact", "email", "phone"},
    {"cost", "fee", "fees", "price", "prices", "tuition"},
    {"hours", "open", "opening"},
)
_URL_NOISE = {"www", "com", "org", "net", "edu", "gov", "html", "htm",
              "php", "aspx", "index", "home"}


def _stem(token: str) -> str:
    if len(token) > 4 and token.endswith("ies"):
        return token[:-3] + "y"
    for suffix in ("ing", "ed", "es", "s"):
        if len(token) > len(suffix) + 3 and token.endswith(suffix):
            return token[:-len(suffix)]
    return token


def _tokens(text: str) -> list[str]:
    folded = unicodedata.normalize("NFKD", str(text or ""))
    folded = "".join(c for c in folded if not unicodedata.combining(c))
    return [_stem(t) for t in re.findall(r"[a-z0-9]+", folded.lower())]


def _query_terms(query: str) -> list[str]:
    terms = []
    for token in _tokens(query.strip().strip('"')):
        if token not in _STOPWORDS and token not in terms:
            terms.append(token)
    return terms or _tokens(query)


def _term_variants(term: str) -> set[str]:
    variants = {term}
    for group in _SYNONYMS:
        if term in group:
            variants.update(_stem(word) for word in group)
    return variants


def _field_terms(query_terms: list[str], field_tokens: list[str]) -> set[str]:
    token_set = set(field_tokens)
    # An acronym in a title or URL can stand for the whole named thing:
    # WCCCD matches Wayne County Community College District.
    if len(query_terms) >= 3:
        acronym = "".join(term[0] for term in query_terms)
        if acronym in token_set:
            return set(query_terms)
    return {term for term in query_terms
            if _term_variants(term) & token_set}


def _url_tokens(url: str) -> list[str]:
    parsed = urllib.parse.urlparse(str(url or ""))
    raw = " ".join([parsed.netloc, urllib.parse.unquote(parsed.path),
                    urllib.parse.unquote(parsed.query)])
    return [t for t in _tokens(raw) if t not in _URL_NOISE]


def relevance_score(query: str, result: dict) -> float:
    """Score 0-100 for how clearly a result is about the query.

    Title matches weigh most, then URL, then snippet. An exact phrase
    in the title is the strongest single signal.
    """
    terms = _query_terms(query)
    if not terms:
        return 0.0
    title_tokens = _tokens(result.get("title", ""))
    snippet_tokens = _tokens(result.get("snippet", ""))
    url_tokens = _url_tokens(result.get("url", ""))
    title_hits = _field_terms(terms, title_tokens)
    snippet_hits = _field_terms(terms, snippet_tokens)
    url_hits = _field_terms(terms, url_tokens)
    all_hits = title_hits | snippet_hits | url_hits
    n = len(terms)
    score = (50 * len(all_hits) / n
             + 25 * len(title_hits) / n
             + 15 * len(url_hits) / n
             + 10 * len(snippet_hits) / n)
    phrase = " ".join(terms)
    if len(terms) > 1:
        if phrase in " ".join(title_tokens):
            score += 20
        elif phrase in " ".join(url_tokens):
            score += 10
        elif phrase in " ".join(snippet_tokens):
            score += 8
    return min(100.0, round(score, 2))


def _is_relevant(query: str, result: dict) -> bool:
    terms = _query_terms(query)
    if not terms:
        return False
    hits = set()
    for tokens in (_tokens(result.get("title", "")),
                   _tokens(result.get("snippet", "")),
                   _url_tokens(result.get("url", ""))):
        hits |= _field_terms(terms, tokens)
    n = len(terms)
    if n == 1:
        enough = len(hits) == 1
    elif n == 2:
        if len(hits) == 2:
            enough = True
        elif len(hits) == 1:
            matched = next(iter(hits))
            other = next(term for term in terms if term != matched)
            # One distinctive term can carry a two-word query when the
            # other word is generic or tiny: "Dovaria AI" matching a
            # Dovaria title is a match; "pizza Detroit" matching only
            # Detroit is not.
            enough = (other in _GENERIC_TERMS
                      or (len(matched) >= 7 and len(other) <= 3))
        else:
            enough = False
    else:
        enough = len(hits) >= math.ceil(n * 0.55)
    return enough and relevance_score(query, result) >= 30


def _canonical_url(url: str) -> str:
    parsed = urllib.parse.urlparse(str(url or ""))
    host = parsed.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    query = [(k, v) for k, v in urllib.parse.parse_qsl(parsed.query)
             if not k.lower().startswith("utm_")
             and k.lower() not in ("fbclid", "gclid")]
    return (host + parsed.path.rstrip("/")
            + ("?" + urllib.parse.urlencode(sorted(query)) if query else ""))


def _merge_and_rank(query: str, annotated: list[dict],
                    limit: int) -> list[dict]:
    """Dedupe across routes, drop junk, rank by relevance then route."""
    merged: dict[str, dict] = {}
    for item in annotated:
        result = item["result"]
        key = _canonical_url(result["url"])
        bonus = (item["priority"] * 1.5
                 + max(0.0, 3 - item["rank"] * 0.3)
                 + (3 if item.get("exact") else 0))
        if key not in merged:
            merged[key] = {
                "title": result["title"], "url": result["url"],
                "snippet": result.get("snippet", ""),
                "sources": [item["engine"]],
                "_priority": item["priority"], "_rank": item["rank"],
                "_bonus": bonus,
            }
            continue
        kept = merged[key]
        if item["engine"] not in kept["sources"]:
            kept["sources"].append(item["engine"])
            kept["_bonus"] += 4  # independent routes agreeing matters
        kept["_bonus"] = max(kept["_bonus"], bonus + 4)
        if len(result.get("snippet", "")) > len(kept["snippet"]):
            kept["snippet"] = result["snippet"]
        if item["priority"] > kept["_priority"]:
            kept["title"], kept["url"] = result["title"], result["url"]
            kept["_priority"], kept["_rank"] = item["priority"], item["rank"]
    ranked = []
    for item in merged.values():
        if not _is_relevant(query, item):
            continue
        item["relevance"] = relevance_score(query, item)
        item["source"] = item["sources"][0]
        ranked.append(item)
    ranked.sort(key=lambda r: (-(r["relevance"] + r["_bonus"]),
                               -r["_priority"], r["_rank"]))
    out = []
    for item in ranked[:limit]:
        out.append({k: item[k] for k in
                    ("title", "url", "snippet", "source", "sources",
                     "relevance")})
    return out


def _run_engines(engines, query: str, fetch_limit: int,
                 exact: bool = False):
    """Run routes in parallel. Returns (annotated, failures, succeeded)."""
    annotated, failures, succeeded = [], {}, []

    def call(name, engine, priority):
        return engine(query, fetch_limit)

    with ThreadPoolExecutor(max_workers=len(engines)) as pool:
        futures = [(name, priority,
                    pool.submit(call, name, engine, priority))
                   for name, engine, priority in engines]
        for name, priority, future in futures:
            try:
                results = future.result()
            except UnsafeURLError as exc:
                failures[name] = (f"{name} HTTP {exc.status}" if exc.status
                                  else f"{name} unavailable")
                continue
            except Exception:
                failures[name] = f"{name} unavailable"
                continue
            succeeded.append(name)
            if not results:
                failures[name] = f"{name} no results"
            for rank, result in enumerate(results or []):
                annotated.append({"engine": name, "priority": priority,
                                  "rank": rank, "result": result,
                                  "exact": exact})
    return annotated, failures, succeeded


def web_search(query: str, limit: int = 6) -> list[dict]:
    """Search, merged and relevance-filtered.

    Keyed routes run first when their environment keys are set:
    Tavily basic, then Exa lite only if Tavily left the list short,
    so one question does not spend both free allowances. Keyless
    Brave and DuckDuckGo Lite then fill any remaining gap, and Bing
    and Marginalia fill further. If fewer than two relevant results
    survive, the keyless routes that answered are retried once with
    the exact quoted phrase; keyed routes are never retried, to
    conserve credits. Results that do not clearly match the query
    are dropped whoever returned them; if everything that came back
    is low-relevance, SearchQualityError says so instead of
    presenting junk as matches.
    """
    query = query.strip()[:200]
    if not query:
        raise UnsafeURLError("Search needs a query.")
    limit = max(1, min(10, int(limit)))
    fetch_limit = 10
    keyed = tuple(
        engine for engine, env in (
            (("Tavily", _tavily_search, 6), "TAVILY_API_KEY"),
            (("Exa", _exa_search, 5), "EXA_API_KEY"))
        if os.environ.get(env, "").strip())
    preferred = (("Brave", _brave_search, 4),
                 ("DuckDuckGo", _ddg_search, 3))
    fallback = (("Bing", _bing_search, 2),
                ("Marginalia", _marginalia_search, 1))
    order = [name for name, _, _ in keyed + preferred + fallback]

    annotated, failures, succeeded = [], {}, []
    results = []
    for engine in keyed:
        if len(results) >= limit:
            break
        more, more_failures, more_ok = _run_engines(
            (engine,), query, limit)
        annotated += more
        failures.update(more_failures)
        succeeded += more_ok
        results = _merge_and_rank(query, annotated, limit)
    if len(results) < limit:
        more, more_failures, more_ok = _run_engines(
            preferred, query, fetch_limit)
        annotated += more
        failures.update(more_failures)
        succeeded += more_ok
        results = _merge_and_rank(query, annotated, limit)
    if len(results) < limit:
        more, more_failures, more_ok = _run_engines(
            fallback, query, fetch_limit)
        annotated += more
        failures.update(more_failures)
        succeeded += more_ok
        results = _merge_and_rank(query, annotated, limit)

    already_quoted = query.startswith('"') and query.endswith('"')
    if (len(results) < 2 and len(_query_terms(query)) >= 2
            and not already_quoted and succeeded):
        retry = tuple(engine for engine in preferred + fallback
                      if engine[0] in succeeded)
        more, _, _ = _run_engines(retry, f'"{query}"', fetch_limit,
                                  exact=True)
        if more:
            annotated += more
            results = _merge_and_rank(query, annotated, limit)

    if results:
        return results
    failure_text = "; ".join(failures[name] for name in order
                             if name in failures)
    if annotated:
        message = (f"only low-relevance results came back for "
                   f"\"{query}\" from the search routes, so I am "
                   f"not presenting them as matches. Try adding a "
                   f"place, an organization, or an exact phrase.")
        if failure_text:
            message += f" Route status: {failure_text}."
        raise SearchQualityError(message)
    if failures and not all(v.endswith("no results")
                            for v in failures.values()):
        raise UnsafeURLError(
            "every search route failed (" + failure_text +
            "). Try again in a few minutes.")
    return []
