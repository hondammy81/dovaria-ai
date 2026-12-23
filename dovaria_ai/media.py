"""Image generation and vision for Dovaria AI, free routes only.

Generation: Pollinations image endpoint (keyless, verified live
Dec 22, 2026 returning a real JPEG). The prompt goes to Pollinations;
that is disclosed in the reply and README.
Vision: Groq qwen/qwen3.8-27b first when GROQ_API_KEY is configured,
then one verified OpenRouter :free vision model when its key is set,
then Pollinations Classic keyless vision. The image is sent to the
provider that answers; that is disclosed in README and capabilities.
"""
from __future__ import annotations

import base64
import json
import logging
import re
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from .webtools import UnsafeURLError, fetch_public

IMAGE_URL = "https://image.pollinations.ai/prompt/{prompt}"
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
VISION_MODEL = os.environ.get("GROQ_VISION_MODEL", "qwen/qwen3.8-27b")
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
# Verified in OpenRouter's catalogue Dec 22, 2026 as :free with image
# input. One attempt only: failed OpenRouter free calls still count
# against the shared daily free cap.
OPENROUTER_VISION_MODEL = os.environ.get(
    "OPENROUTER_VISION_MODEL", "google/gemma-4-31b-it:free")
POLLINATIONS_URL = "https://text.pollinations.ai/openai"
POLLINATIONS_VISION_MODEL = "openai"
log = logging.getLogger("dovaria_ai.media")
MAX_IMAGE_BYTES = 4_000_000
_MAGIC = {b"\xff\xd8\xff": "image/jpeg", b"\x89PNG": "image/png",
          b"GIF8": "image/gif", b"RIFF": "image/webp"}


def sniff_image(body: bytes) -> str | None:
    for magic, ctype in _MAGIC.items():
        if body.startswith(magic):
            return ctype
    return None


# Pollinations Classic free tier: one image per 45s per IP, area cap
# 768x768, small logo on free images (official docs, checked Dec 22,
# 2026). Pace server-side so users queue instead of hitting 402.
_IMAGE_LOCK = threading.Lock()
_last_image_at = 0.0
IMAGE_GAP_S = 46


def generate_image(prompt: str, width: int = 768, height: int = 768,
                   seed: int | None = None) -> tuple[bytes, str]:
    prompt = prompt.strip()[:500]
    if not prompt:
        raise ValueError("Image generation needs a description.")
    width = max(256, min(768, int(width)))
    height = max(256, min(768, int(height)))
    params = {"width": width, "height": height}
    if seed is not None:
        params["seed"] = int(seed)
    url = (IMAGE_URL.format(prompt=urllib.parse.quote(prompt))
           + "?" + urllib.parse.urlencode(params))
    global _last_image_at
    with _IMAGE_LOCK:
        for attempt in range(3):
            wait = IMAGE_GAP_S - (time.monotonic() - _last_image_at)
            if _last_image_at and wait > 0:
                time.sleep(min(wait, IMAGE_GAP_S))
            try:
                _, body, _ = fetch_public(url, max_bytes=MAX_IMAGE_BYTES,
                                          timeout=90)
                break
            except UnsafeURLError as exc:
                _last_image_at = time.monotonic()
                if attempt < 2 and (exc.status in (402, 429)
                                    or exc.status is None):
                    time.sleep(min(exc.retry_after or IMAGE_GAP_S, 60))
                    continue
                if exc.status in (402, 429):
                    raise ValueError(
                        "Free image route is pacing: one image every "
                        "45 seconds per network. Try again in a minute."
                    ) from exc
                raise
        _last_image_at = time.monotonic()
    ctype = sniff_image(body)
    if not ctype:
        raise ValueError("The image route answered, but not with an image. "
                         "Try again in a moment.")
    return body, ctype


def vision_available() -> bool:
    # Pollinations Classic vision is keyless, so a route always exists;
    # Groq/OpenRouter keys only make it more reliable.
    return True


class _VisionRouteError(ValueError):
    def __init__(self, provider, detail, status=None):
        super().__init__(detail)
        self.provider = provider
        self.detail = detail
        self.status = status


def _safe_provider_detail(raw: bytes) -> str:
    """Extract provider error code/message without leaking secrets,
    image data, or unbounded response bodies into logs or replies."""
    text = raw[:4000].decode("utf-8", "replace")
    code = message = ""
    try:
        payload = json.loads(text)
        error = payload.get("error") if isinstance(payload, dict) else None
        if isinstance(error, dict):
            code = str(error.get("code") or error.get("type") or "")
            message = str(error.get("message") or "")
        elif isinstance(error, str):
            message = error
    except ValueError:
        message = re.sub(r"<[^>]+>", " ", text)
    detail = " ".join(part for part in (code, message) if part)
    detail = re.sub(r"data:image/[^;\s]+;base64,[A-Za-z0-9+/=]+",
                    "[image omitted]", detail)
    detail = re.sub(r"(?i)bearer\s+\S+", "Bearer [redacted]", detail)
    detail = re.sub(r"\b(?:sk|gsk)-[A-Za-z0-9_-]{8,}\b", "[redacted]", detail)
    return re.sub(r"\s+", " ", detail).strip()[:240]


def _vision_call(provider, url, model, key, data_uri, question,
                 extra=None):
    payload = {
        "model": model,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": question[:1000]},
            {"type": "image_url", "image_url": {"url": data_uri}},
        ]}],
    }
    payload.update(extra or {})
    headers = {
        "Content-Type": "application/json",
        "Accept": "application/json",
        "User-Agent": "DovariaAI/1.0 (+https://dovaria-ai.onrender.com)",
    }
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(
        url, data=json.dumps(payload).encode(), headers=headers)
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            body = resp.read()
    except urllib.error.HTTPError as exc:
        try:
            detail = _safe_provider_detail(exc.read())
        except Exception:
            detail = ""
        log.warning("vision provider=%s model=%s http_status=%s detail=%s",
                    provider, model, exc.code, detail or "none")
        raise _VisionRouteError(
            provider,
            f"{provider} HTTP {exc.code}" + (f": {detail}" if detail else ""),
            status=exc.code) from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        log.warning("vision provider=%s model=%s network_error=%s",
                    provider, model, type(exc).__name__)
        raise _VisionRouteError(provider, f"{provider} unreachable") from exc
    try:
        payload_out = json.loads(body.decode("utf-8", "replace"))
        content = payload_out["choices"][0]["message"]["content"]
        if isinstance(content, list):
            content = "".join(
                part.get("text", "") for part in content
                if isinstance(part, dict))
        text = str(content).strip()
    except (ValueError, KeyError, IndexError, TypeError, AttributeError) as exc:
        # Pollinations Classic can answer plain text.
        text = body.decode("utf-8", "replace").strip()
        if not text or text.startswith(("{", "[")):
            log.warning("vision provider=%s model=%s empty_or_bad_payload",
                        provider, model)
            raise _VisionRouteError(
                provider, f"{provider} returned no description") from exc
    if not text:
        raise _VisionRouteError(provider, f"{provider} returned no description")
    # Strip reasoning blocks if a provider leaks them into content.
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S).strip()
    if not text:
        raise _VisionRouteError(provider, f"{provider} returned no description")
    return text


def describe_image(image_bytes: bytes, content_type: str,
                   question: str = "Describe this image in detail.") -> str:
    if len(image_bytes) > 3_500_000:
        raise ValueError("That image is too large for the vision route "
                         "(about 3.5 MB max).")
    if content_type not in ("image/jpeg", "image/png", "image/gif",
                            "image/webp"):
        raise ValueError("That image type is not supported for vision.")
    data_uri = (f"data:{content_type};base64,"
                + base64.b64encode(image_bytes).decode())
    routes = []
    groq_key = os.environ.get("GROQ_API_KEY")
    if groq_key:
        # Current Groq vision docs: text + image_url content parts and
        # a base64 data URI are correct; the documented token field is
        # max_completion_tokens (not max_tokens), and Qwen supports
        # reasoning_format="hidden" so thinking stays out of content.
        # A 403 is provider access/permission, not image format/size.
        routes.append(("Groq", GROQ_URL, VISION_MODEL, groq_key, {
            "temperature": 1,
            "max_completion_tokens": 1024,
            "reasoning_format": "hidden",
            "stream": False,
        }))
    openrouter_key = os.environ.get("OPENROUTER_API_KEY")
    if openrouter_key:
        model = OPENROUTER_VISION_MODEL
        if model == "openrouter/free" or model.endswith(":free"):
            routes.append(("OpenRouter", OPENROUTER_URL, model,
                           openrouter_key, {"max_tokens": 700}))
        else:
            log.warning("vision provider=OpenRouter skipped_non_free_model")
    routes.append(("Pollinations", POLLINATIONS_URL,
                   POLLINATIONS_VISION_MODEL, None, {"max_tokens": 700}))
    failures = []
    for provider, url, model, key, extra in routes:
        try:
            return _vision_call(provider, url, model, key, data_uri,
                                question, extra)
        except _VisionRouteError as exc:
            failures.append(exc.detail)
    raise ValueError(
        "Vision failed on every free route (" + "; ".join(failures) +
        "). Try again in a few minutes.")
