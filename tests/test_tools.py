import sys

import pytest
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dovaria_ai.agent import DovariaAI
from dovaria_ai.capabilities import EXTENSIONS, capability_report
from dovaria_ai.documents import get_artifact, make_document, store_artifact
from dovaria_ai.media import sniff_image
from dovaria_ai.memory_store import MemoryStore
from dovaria_ai.tasks import TaskStore
from dovaria_ai.tools import (calculate, csv_summary, json_check,
                              number_stats, word_count)
from dovaria_ai.webtools import UnsafeURLError, html_to_text, validate_public_url


@pytest.fixture(autouse=True)
def _no_search_keys(monkeypatch):
    # Keyed search must never fire from ambient environment in tests.
    monkeypatch.delenv("TAVILY_API_KEY", raising=False)
    monkeypatch.delenv("EXA_API_KEY", raising=False)


def make_agent():
    tmp = tempfile.mkdtemp()
    return DovariaAI(memory=MemoryStore(f"{tmp}/m.db"),
                     tasks=TaskStore(f"{tmp}/t.db"))


def test_calculator_safe():
    assert calculate("17 + 25") == 42
    assert calculate("(3+4)*2^3") == 56
    assert calculate("sqrt(144) + 50%") == 12.5
    for bad in ("__import__('os')", "open('/etc/passwd')", "1;2", "x+1",
                "2**1000"):
        try:
            calculate(bad)
            raise AssertionError(f"accepted {bad}")
        except ValueError:
            pass


def test_data_tools():
    stats = number_stats("10, 20, 30")
    assert stats["mean"] == 20 and stats["sum"] == 60
    summary = csv_summary("name,score\na,10\nb,20\n")
    assert summary["rows"] == 2
    assert summary["columns"][1]["mean"] == 15
    assert word_count("one two three.")["words"] == 3
    assert json_check('{"a": 1}')["valid"] is True
    assert json_check("{nope")["valid"] is False


def test_documents_all_formats():
    for fmt, marker in (("txt", b"Title"), ("md", b"# Title"),
                        ("csv", b"a,b"), ("html", b"&lt;script&gt;"),
                        ("pdf", b"%PDF-1.4")):
        content = "a,b\n1,2" if fmt == "csv" else "<script>alert(1)</script> hello"
        filename, body, _ = make_document(fmt, "Title", content)
        assert filename.endswith("." + fmt), filename
        assert marker in body, (fmt, body[:200])
    filename, body, _ = make_document("pdf", "Long", "word " * 500)
    assert body.count(b"/Type /Page") >= 2


def test_artifact_roundtrip():
    token = store_artifact("p1", "x.txt", b"hello", "text/plain")
    assert get_artifact(token)["body"] == b"hello"
    assert get_artifact("nope") is None


def test_ssrf_guard():
    for bad in ("file:///etc/passwd", "http://127.0.0.1/admin",
                "http://localhost/", "http://10.0.0.5/",
                "https://user:pass@example.com/", "gopher://example.com",
                "http://198.18.0.1/"):
        try:
            validate_public_url(bad)
            raise AssertionError(f"accepted {bad}")
        except UnsafeURLError:
            pass


def test_html_to_text_strips_scripts():
    title, text = html_to_text(
        b"<html><head><title>T</title><script>evil()</script></head>"
        b"<body><p>Hello world</p></body></html>")
    assert title == "T" and "Hello world" in text and "evil" not in text


def test_sniff_image():
    assert sniff_image(b"\xff\xd8\xff\xe0rest") == "image/jpeg"
    assert sniff_image(b"not an image") is None


def test_agent_tool_routing():
    a = make_agent()
    assert a.talk("p", "calculate 6*7")["reply"].endswith("42")
    assert "Task 1 added" in a.talk("p", "add task: water plants")["reply"]
    assert "Goal 2 added" in a.talk("p", "add goal: ship it")["reply"]
    assert "ship it" in a.talk("p", "my goals")["reply"]
    assert "proof" in a.talk("p", "complete task 1")["reply"]
    assert "closed with proof" in a.talk(
        "p", "complete task 1: photo sent")["reply"]
    a.talk("p", "remember that I like tea")
    assert "tea" in a.talk("p", "what do you remember")["reply"]
    assert "deleted" in a.talk("p", "forget 1")["reply"]
    assert "Live now" in a.talk("p", "what can you do")["reply"]
    doc = a.talk("p", "make a pdf called Notes: hello world")
    assert doc["attachments"][0]["url"].startswith("/artifact/")


def test_attachment_text_and_csv_and_reject():
    a = make_agent()
    r = a.talk("p", "", {"name": "data.csv",
                         "bytes": b"name,score\na,10\nb,20\n"})
    assert "2 rows" in r["reply"] and "mean 15" in r["reply"]
    r = a.talk("p", "", {"name": "evil.exe", "bytes": b"MZ...."})
    assert "cannot read" in r["reply"]
    r = a.talk("p", "what is this", {"name": "x.jpg",
                                     "bytes": b"\xff\xd8\xff" + b"0" * 100})
    # No GROQ key in test env: honest vision limit, never fake.
    assert "vision" in r["reply"].lower() or r["route"] == "vision"


def test_memory_export_delete_isolation():
    a = make_agent()
    a.memory.remember("p1", "fact", "one")
    a.memory.remember("p2", "fact", "two")
    assert [m["text"] for m in a.memory.export("p1")] == ["one"]
    assert a.memory.delete("p2", a.memory.export("p1")[0]["id"]) is False
    assert a.memory.delete_all("p1") == 1
    assert a.memory.export("p2")[0]["text"] == "two"


def test_capabilities_honest_buckets():
    report = capability_report()
    assert report["live"] and report["not_built"]
    names = [c["name"] for c in report["not_built"]]
    assert any("Payments" in n for n in names)
    needs = [c["name"] for c in report["needs_account_or_decision"]]
    assert any("Video" in n for n in needs)
    assert EXTENSIONS.status()["connectors"] == []


def test_bing_parser_decodes_redirect_and_snippet():
    import base64
    from dovaria_ai.webtools import parse_bing_html
    target = "https://example.com/dovaria"
    encoded = "a1" + base64.urlsafe_b64encode(target.encode()).decode().rstrip("=")
    page = f"""
    <ol id="b_results">
      <li class="b_algo"><h2><a href="https://www.bing.com/ck/a?u={encoded}">
        Dovaria <strong>AI</strong></a></h2>
        <div class="b_caption"><p>A live agent &amp; friend.</p></div></li>
      <li class="b_algo"><h2><a href="https://www.bing.com/search?q=x">
        Internal</a></h2><p>skip</p></li>
      <li class="b_algo"><h2><a href="{target}">Duplicate</a></h2></li>
    </ol>"""
    results = parse_bing_html(page)
    assert results == [{"title": "Dovaria AI", "url": target,
                        "snippet": "A live agent & friend."}]


def test_marginalia_parser():
    from dovaria_ai.webtools import parse_marginalia_payload
    payload = {"results": [
        {"title": "Small web", "url": "https://example.org/",
         "description": "Plain text page"},
        {"title": "Bad", "url": "javascript:alert(1)", "description": "x"},
        {"title": "Dup", "url": "https://example.org/", "description": "y"},
    ]}
    assert parse_marginalia_payload(payload) == [
        {"title": "Small web", "url": "https://example.org/",
         "snippet": "Plain text page"}]
    assert parse_marginalia_payload({"nope": []}) == []


def test_relevance_filtering_drops_reported_junk():
    from dovaria_ai.webtools import _is_relevant, relevance_score
    query = "Wayne County Community College District"
    junk = {"title": "Wayne County TV",
            "url": "https://waynecountytv.example/",
            "snippet": "Local television for Wayne County."}
    real = {"title": "WCCCD - Wayne County Community College District",
            "url": "https://www.wcccd.edu/", "snippet": "Official site"}
    assert not _is_relevant(query, junk)
    assert _is_relevant(query, real)
    assert relevance_score(query, real) > relevance_score(query, junk)
    assert not _is_relevant("Dovaria AI", {
        "title": "Harbor Freight Tools",
        "url": "https://www.harborfreight.com/",
        "snippet": "Tools, coupons, and store hours"})
    assert _is_relevant("Dovaria AI", {
        "title": "Dovaria AI", "url": "https://dovaria-ai.onrender.com/",
        "snippet": "A live agent"})
    # One distinctive term carries a generic second word; one common
    # place name does not carry a missing subject.
    assert _is_relevant("Dovaria AI", {
        "title": "Dovaria", "url": "https://example.com/", "snippet": ""})
    assert not _is_relevant("pizza Detroit", {
        "title": "Detroit travel guide",
        "url": "https://example.com/detroit", "snippet": "Visit Detroit"})


def test_web_search_merges_preferred_and_filters_fallback(monkeypatch):
    import dovaria_ai.webtools as webtools
    calls = []

    def engine(name, results):
        def run(query, limit):
            calls.append((name, query))
            return results
        return run

    monkeypatch.setattr(webtools, "_brave_search", engine("Brave", [
        {"title": "Wayne County Community College District",
         "url": "https://www.wcccd.edu/", "snippet": "Official college site"},
        {"title": "Harbor Freight", "url": "https://harborfreight.example/",
         "snippet": "Tools"},
    ]))
    monkeypatch.setattr(webtools, "_ddg_search", engine("DuckDuckGo", [
        {"title": "WCCCD admissions",
         "url": "https://www.wcccd.edu/admissions",
         "snippet": "Wayne County Community College District admissions"},
    ]))
    monkeypatch.setattr(webtools, "_bing_search", engine("Bing", [
        {"title": "Wayne County TV", "url": "https://waynetv.example/",
         "snippet": "Wayne County television"},
        {"title": "Wayne County Community College District catalog",
         "url": "https://catalog.wcccd.edu/", "snippet": "Courses"},
    ]))
    monkeypatch.setattr(webtools, "_marginalia_search",
                        engine("Marginalia", []))
    results = webtools.web_search(
        "Wayne County Community College District", limit=3)
    titles = [r["title"] for r in results]
    assert "Harbor Freight" not in titles
    assert "Wayne County TV" not in titles
    assert titles[0] == "Wayne County Community College District"
    assert len(results) == 3
    assert {name for name, _ in calls} == {
        "Brave", "DuckDuckGo", "Bing", "Marginalia"}


def test_web_search_quoted_retry_and_honest_low_relevance(monkeypatch):
    import dovaria_ai.webtools as webtools
    seen = []

    def brave(query, limit):
        seen.append(("Brave", query))
        if query.startswith('"'):
            return [{"title": "Dovaria AI",
                     "url": "https://dovaria-ai.onrender.com/",
                     "snippet": "Dovaria AI live agent"}]
        return [{"title": "Harbor Freight",
                 "url": "https://www.harborfreight.com/",
                 "snippet": "Tools and coupons"}]

    def empty(name):
        def run(query, limit):
            seen.append((name, query))
            return []
        return run

    monkeypatch.setattr(webtools, "_brave_search", brave)
    monkeypatch.setattr(webtools, "_ddg_search", empty("DuckDuckGo"))
    monkeypatch.setattr(webtools, "_bing_search", empty("Bing"))
    monkeypatch.setattr(webtools, "_marginalia_search", empty("Marginalia"))
    results = webtools.web_search("Dovaria AI")
    assert results[0]["url"] == "https://dovaria-ai.onrender.com/"
    assert ("Brave", '"Dovaria AI"') in seen

    # Quoted retry still junk: refuse it honestly, never present it.
    monkeypatch.setattr(webtools, "_brave_search", lambda q, limit: [
        {"title": "Harbor Freight", "url": "https://harborfreight.example/",
         "snippet": "Tools"}])
    try:
        webtools.web_search("Dovaria AI")
        raise AssertionError("low-relevance junk should be refused")
    except webtools.SearchQualityError as exc:
        assert "low-relevance" in str(exc)
        assert "not presenting them as matches" in str(exc)


def test_web_search_locale_params(monkeypatch):
    import dovaria_ai.webtools as webtools
    urls = []

    def fake_fetch(url, **kwargs):
        urls.append(url)
        return url, b"", "text/html"

    monkeypatch.setattr(webtools, "fetch_public", fake_fetch)
    webtools._brave_search("Dovaria AI", 6)
    webtools._ddg_search("Dovaria AI", 6)
    webtools._bing_search("Dovaria AI", 6)
    assert "country=US" in urls[0] and "ui_lang=en-US" in urls[0]
    assert "kl=us-en" in urls[1]
    assert "cc=US" in urls[2] and "mkt=en-US" in urls[2]


def test_web_search_fallback_order_and_honest_failure(monkeypatch):
    import dovaria_ai.webtools as webtools
    calls = []

    def fail(status):
        def engine(query, limit):
            calls.append(status)
            raise webtools.UnsafeURLError("x", status=status)
        return engine

    monkeypatch.setattr(webtools, "_brave_search", fail(429))
    monkeypatch.setattr(webtools, "_ddg_search", fail(403))
    monkeypatch.setattr(webtools, "_bing_search", fail(503))
    monkeypatch.setattr(webtools, "_marginalia_search",
                        lambda q, limit: [{
                            "title": "Dovaria AI",
                            "url": "https://dovaria-ai.onrender.com/",
                            "snippet": "Live agent"}])
    assert webtools.web_search("Dovaria AI")[0]["title"] == "Dovaria AI"
    assert sorted(calls) == [403, 429, 503]

    monkeypatch.setattr(webtools, "_marginalia_search", fail(502))
    try:
        webtools.web_search("Dovaria AI")
        raise AssertionError("search should fail after all routes")
    except webtools.UnsafeURLError as exc:
        message = str(exc)
        for part in ("Brave HTTP 429", "DuckDuckGo HTTP 403",
                     "Bing HTTP 503", "Marginalia HTTP 502"):
            assert part in message
def test_vision_groq_403_falls_back_to_openrouter_free(monkeypatch):
    import io
    import json
    import urllib.error
    import urllib.request
    import dovaria_ai.media as media

    monkeypatch.setenv("GROQ_API_KEY", "groq-test-not-real")
    monkeypatch.setenv("OPENROUTER_API_KEY", "or-test-not-real")
    seen = []

    class Response:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return json.dumps({"choices": [{"message": {
                "content": "A red tower at dusk."}}]}).encode()

    def fake_urlopen(req, timeout=0):
        payload = json.loads(req.data.decode())
        seen.append((req.full_url, payload, req.headers))
        if "api.groq.com" in req.full_url:
            body = io.BytesIO(json.dumps({"error": {
                "code": "model_permission_denied",
                "message": "Model access denied for this organization"}}).encode())
            raise urllib.error.HTTPError(
                req.full_url, 403, "Forbidden", hdrs=None, fp=body)
        return Response()

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    text = media.describe_image(b"\xff\xd8\xff" + b"x" * 100,
                                "image/jpeg", "What is this?")
    assert text == "A red tower at dusk."
    groq_payload = seen[0][1]
    assert groq_payload["model"] == "qwen/qwen3.8-27b"
    assert groq_payload["max_completion_tokens"] == 1024
    assert "max_tokens" not in groq_payload
    assert groq_payload["reasoning_format"] == "hidden"
    content = groq_payload["messages"][0]["content"]
    assert content[1]["image_url"]["url"].startswith(
        "data:image/jpeg;base64,")
    assert seen[0][2].get("User-agent", "").startswith("DovariaAI/")
    assert seen[1][1]["model"].endswith(":free")


def test_vision_all_routes_fail_with_safe_detail(monkeypatch):
    import io
    import json
    import urllib.error
    import urllib.request
    import dovaria_ai.media as media

    monkeypatch.setenv("GROQ_API_KEY", "groq-secret-value")
    monkeypatch.delenv("OPENROUTER_API_KEY", raising=False)

    def fake_urlopen(req, timeout=0):
        body = io.BytesIO(json.dumps({"error": {
            "code": "denied",
            "message": "Bearer groq-secret-value data:image/jpeg;base64,AAAA"}}).encode())
        raise urllib.error.HTTPError(
            req.full_url, 403, "Forbidden", hdrs=None, fp=body)

    monkeypatch.setattr(urllib.request, "urlopen", fake_urlopen)
    try:
        media.describe_image(b"\xff\xd8\xffabc", "image/jpeg")
        raise AssertionError("vision should fail")
    except ValueError as exc:
        message = str(exc)
        assert "Groq HTTP 403" in message and "Pollinations HTTP 403" in message
        assert "groq-secret-value" not in message
        assert "base64,AAAA" not in message


def test_tavily_request_shape_and_parser(monkeypatch):
    import dovaria_ai.webtools as webtools
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-not-real")
    seen = {}

    def fake_post(url, payload, headers):
        seen.update(url=url, payload=payload, headers=headers)
        return {"query": "Dovaria AI", "results": [
            {"title": "Dovaria AI", "url": "https://dovaria-ai.onrender.com/",
             "content": "A live agent", "score": 0.9},
            {"title": "Bad", "url": "javascript:alert(1)", "content": "x"},
            {"title": "Dup", "url": "https://dovaria-ai.onrender.com/",
             "content": "y"}]}

    monkeypatch.setattr(webtools, "_api_post_json", fake_post)
    results = webtools._tavily_search("Dovaria AI", 6)
    assert results == [{"title": "Dovaria AI",
                        "url": "https://dovaria-ai.onrender.com/",
                        "snippet": "A live agent"}]
    assert seen["url"] == "https://api.tavily.com/search"
    assert seen["payload"]["search_depth"] == "basic"
    assert seen["payload"]["max_results"] == 6
    assert seen["payload"]["include_answer"] is False
    assert seen["payload"]["include_raw_content"] is False
    assert seen["headers"]["Authorization"] == "Bearer tvly-test-not-real"


def test_exa_request_shape_and_parser(monkeypatch):
    import dovaria_ai.webtools as webtools
    monkeypatch.setenv("EXA_API_KEY", "exa-test-not-real")
    seen = {}

    def fake_post(url, payload, headers):
        seen.update(url=url, payload=payload, headers=headers)
        return {"results": [
            {"title": "Dovaria AI", "url": "https://dovaria-ai.onrender.com/",
             "highlights": ["A live agent", "with memory"]},
            {"title": "Text only", "url": "https://example.com/",
             "text": "fallback snippet"}]}

    monkeypatch.setattr(webtools, "_api_post_json", fake_post)
    results = webtools._exa_search("Dovaria AI", 25)
    assert results[0]["snippet"] == "A live agent with memory"
    assert results[1]["snippet"] == "fallback snippet"
    assert seen["url"] == "https://api.exa.ai/search"
    assert seen["payload"]["type"] == "lite"
    assert seen["payload"]["numResults"] == 10  # capped, no extra cost
    assert seen["payload"]["contents"] == {"highlights": True}
    assert seen["headers"]["x-api-key"] == "exa-test-not-real"


def test_keyed_search_first_and_conserves_credits(monkeypatch):
    import dovaria_ai.webtools as webtools
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-not-real")
    monkeypatch.setenv("EXA_API_KEY", "exa-test-not-real")
    calls = []
    relevant = [{"title": f"Dovaria AI page {i}",
                 "url": f"https://example.com/{i}",
                 "snippet": "Dovaria AI live agent"} for i in range(3)]

    def tavily(query, limit):
        calls.append("Tavily")
        return relevant + [{"title": "Harbor Freight",
                            "url": "https://harborfreight.example/",
                            "snippet": "Tools and coupons"}]

    def never(name):
        def run(query, limit):
            calls.append(name)
            return []
        return run

    monkeypatch.setattr(webtools, "_tavily_search", tavily)
    monkeypatch.setattr(webtools, "_exa_search", never("Exa"))
    monkeypatch.setattr(webtools, "_brave_search", never("Brave"))
    monkeypatch.setattr(webtools, "_ddg_search", never("DuckDuckGo"))
    results = webtools.web_search("Dovaria AI", limit=3)
    # Tavily filled the list: Exa and keyless routes never spent a call,
    # and the relevance filter still dropped Tavily's junk result.
    assert calls == ["Tavily"]
    assert len(results) == 3
    assert all(r["source"] == "Tavily" for r in results)
    assert all("Harbor" not in r["title"] for r in results)


def test_keyed_search_short_list_uses_exa_then_html(monkeypatch):
    import dovaria_ai.webtools as webtools
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-not-real")
    monkeypatch.setenv("EXA_API_KEY", "exa-test-not-real")
    calls = []

    def engine(name, results):
        def run(query, limit):
            calls.append(name)
            return results
        return run

    monkeypatch.setattr(webtools, "_tavily_search", engine("Tavily", [
        {"title": "Dovaria AI", "url": "https://example.com/a",
         "snippet": "Dovaria AI agent"}]))
    monkeypatch.setattr(webtools, "_exa_search", engine("Exa", [
        {"title": "Dovaria AI guide", "url": "https://example.com/b",
         "snippet": "Dovaria AI guide"}]))
    monkeypatch.setattr(webtools, "_brave_search", engine("Brave", [
        {"title": "Dovaria AI news", "url": "https://example.com/c",
         "snippet": "Dovaria AI news"}]))
    monkeypatch.setattr(webtools, "_ddg_search", engine("DuckDuckGo", []))
    monkeypatch.setattr(webtools, "_bing_search", engine("Bing", []))
    monkeypatch.setattr(webtools, "_marginalia_search",
                        engine("Marginalia", []))
    results = webtools.web_search("Dovaria AI", limit=3)
    assert calls[:2] == ["Tavily", "Exa"]
    assert [r["source"] for r in results] == ["Tavily", "Exa", "Brave"]


def test_keyed_failure_falls_back_and_never_leaks_key(monkeypatch):
    import dovaria_ai.webtools as webtools
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-secret-test-value")
    monkeypatch.setenv("EXA_API_KEY", "exa-secret-test-value")

    def fail(status):
        def run(query, limit):
            raise webtools.UnsafeURLError("x", status=status)
        return run

    monkeypatch.setattr(webtools, "_tavily_search", fail(429))
    monkeypatch.setattr(webtools, "_exa_search", fail(402))
    monkeypatch.setattr(webtools, "_brave_search", lambda q, limit: [{
        "title": "Dovaria AI", "url": "https://dovaria-ai.onrender.com/",
        "snippet": "Live agent"}])
    monkeypatch.setattr(webtools, "_ddg_search", lambda q, limit: [])
    results = webtools.web_search("Dovaria AI")
    assert results[0]["source"] == "Brave"

    monkeypatch.setattr(webtools, "_brave_search", fail(503))
    monkeypatch.setattr(webtools, "_ddg_search", fail(403))
    monkeypatch.setattr(webtools, "_bing_search", fail(502))
    monkeypatch.setattr(webtools, "_marginalia_search", fail(500))
    try:
        webtools.web_search("Dovaria AI")
        raise AssertionError("search should fail after all routes")
    except webtools.UnsafeURLError as exc:
        message = str(exc)
        assert "Tavily HTTP 429" in message
        assert "Exa HTTP 402" in message
        assert "tvly-secret-test-value" not in message
        assert "exa-secret-test-value" not in message


def test_capabilities_search_detail_reflects_keys(monkeypatch):
    detail = [c["detail"] for c in capability_report()["live"]
              if c["name"] == "Web search"][0]
    assert "if their free keys are set" in detail
    monkeypatch.setenv("TAVILY_API_KEY", "tvly-test-not-real")
    detail = [c["detail"] for c in capability_report()["live"]
              if c["name"] == "Web search"][0]
    assert detail.startswith("Tavily basic first when keyed")
    assert "Exa lite first" not in detail
