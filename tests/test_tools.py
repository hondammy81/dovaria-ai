import sys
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
    assert any("Video" in n for n in names)
    assert EXTENSIONS.status()["connectors"] == []
