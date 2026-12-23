"""Document creation and short-lived artifact downloads for Dovaria AI.

Creates real downloadable files: text, markdown, CSV, HTML (escaped),
and a simple multi-page PDF written by hand (stdlib only). Artifacts
live in memory under an unguessable token and expire; on the free
host they also vanish on restart, which the reply says plainly.
"""
from __future__ import annotations

import csv
import html
import io
import re
import secrets
import threading
import time

MAX_ARTIFACT_BYTES = 4_000_000
ARTIFACT_TTL_S = 3600
_lock = threading.Lock()
_artifacts: dict[str, dict] = {}


def store_artifact(person_id: str, filename: str, body: bytes,
                   content_type: str) -> str:
    if len(body) > MAX_ARTIFACT_BYTES:
        raise ValueError("That file is too large to hand back (4 MB max).")
    token = secrets.token_urlsafe(24)
    with _lock:
        _prune()
        _artifacts[token] = {"person_id": person_id, "filename": filename,
                             "body": body, "content_type": content_type,
                             "expires": time.time() + ARTIFACT_TTL_S}
    return token


def get_artifact(token: str) -> dict | None:
    with _lock:
        _prune()
        return _artifacts.get(token)


def _prune() -> None:
    now = time.time()
    for token in [t for t, a in _artifacts.items() if a["expires"] < now]:
        del _artifacts[token]


def safe_filename(name: str, ext: str) -> str:
    base = re.sub(r"[^A-Za-z0-9 _-]", "", name).strip().replace(" ", "-")
    return f"{base[:60] or 'dovaria'}.{ext}"


def make_document(fmt: str, title: str, content: str) -> tuple[str, bytes, str]:
    """Returns (filename, body, content_type). fmt: txt|md|csv|html|pdf."""
    fmt = fmt.lower().lstrip(".")
    if fmt in ("txt", "text"):
        return (safe_filename(title, "txt"),
                f"{title}\n\n{content}\n".encode(), "text/plain; charset=utf-8")
    if fmt in ("md", "markdown"):
        return (safe_filename(title, "md"),
                f"# {title}\n\n{content}\n".encode(),
                "text/markdown; charset=utf-8")
    if fmt == "csv":
        rows = [line.split(",") for line in content.strip().splitlines() if line.strip()]
        buf = io.StringIO()
        csv.writer(buf).writerows(rows)
        return (safe_filename(title, "csv"), buf.getvalue().encode(),
                "text/csv; charset=utf-8")
    if fmt == "html":
        paras = "".join(f"<p>{html.escape(p)}</p>"
                        for p in content.split("\n\n") if p.strip())
        page = ("<!doctype html><html lang=\"en\"><head><meta charset=\"utf-8\">"
                f"<title>{html.escape(title)}</title>"
                "<style>body{font-family:system-ui,sans-serif;max-width:720px;"
                "margin:40px auto;padding:0 18px;line-height:1.55;color:#17202a}"
                "</style></head><body>"
                f"<h1>{html.escape(title)}</h1>{paras}</body></html>")
        return (safe_filename(title, "html"), page.encode(),
                "text/html; charset=utf-8")
    if fmt == "pdf":
        return (safe_filename(title, "pdf"), make_pdf(title, content),
                "application/pdf")
    raise ValueError(f"Format '{fmt}' is not supported. Use txt, md, csv, "
                     "html, or pdf.")


def _pdf_escape(text: str) -> str:
    return (text.replace("\\", "\\\\").replace("(", "\\(")
            .replace(")", "\\)"))


def make_pdf(title: str, content: str) -> bytes:
    """Minimal valid PDF: Helvetica, wrapped lines, paginated."""
    lines: list[tuple[int, str]] = [(16, title), (11, "")]
    for para in content.split("\n"):
        words, line = para.split(), ""
        for word in words:
            if len(line) + len(word) + 1 > 92:
                lines.append((11, line))
                line = word
            else:
                line = f"{line} {word}".strip()
        lines.append((11, line))
    pages = [lines[i:i + 46] for i in range(0, len(lines), 46)] or [[(11, "")]]

    objects: list[bytes] = []
    page_ids = []
    # 1 catalog, 2 pages, 3 font, then per page: page obj + content obj
    next_id = 4
    for page in pages:
        stream = ["BT 56 756 Td"]
        first = True
        for size, text in page:
            safe = _pdf_escape(text.encode("latin-1", "replace").decode("latin-1"))
            if not first:
                stream.append(f"0 -{size + 6} Td")
            stream.append(f"/F1 {size} Tf ({safe}) Tj")
            first = False
        stream.append("ET")
        data = "\n".join(stream).encode("latin-1")
        content_id, page_id = next_id, next_id + 1
        next_id += 2
        page_ids.append(page_id)
        objects.append((content_id,
                        b"<< /Length %d >>\nstream\n%s\nendstream"
                        % (len(data), data)))
        objects.append((page_id,
                        ("<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] "
                         f"/Contents {content_id} 0 R /Resources "
                         "<< /Font << /F1 3 0 R >> >> >>").encode()))
    kids = " ".join(f"{i} 0 R" for i in page_ids)
    all_objects = [(1, b"<< /Type /Catalog /Pages 2 0 R >>"),
                   (2, f"<< /Type /Pages /Kids [{kids}] /Count {len(pages)} >>".encode()),
                   (3, b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>")]
    all_objects += sorted(objects)

    out = bytearray(b"%PDF-1.4\n")
    offsets = {}
    for oid, body in all_objects:
        offsets[oid] = len(out)
        out += f"{oid} 0 obj\n".encode() + body + b"\nendobj\n"
    xref = len(out)
    count = max(offsets) + 1
    out += f"xref\n0 {count}\n".encode()
    out += b"0000000000 65535 f \n"
    for oid in range(1, count):
        out += f"{offsets[oid]:010d} 00000 n \n".encode()
    out += (f"trailer\n<< /Size {count} /Root 1 0 R >>\n"
            f"startxref\n{xref}\n%%EOF\n").encode()
    return bytes(out)
