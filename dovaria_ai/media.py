"""Image generation and vision for Dovaria AI, free routes only.

Generation: Pollinations image endpoint (keyless, verified live
Dec 22, 2026 returning a real JPEG). The prompt goes to Pollinations;
that is disclosed in the reply and README.
Vision: Groq free preview model qwen/qwen3.8-27b when GROQ_API_KEY is
configured (env GROQ_VISION_MODEL overrides). No key means an honest
"vision needs the Groq key" answer, never a fake description.
"""
from __future__ import annotations

import base64
import json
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
    return bool(os.environ.get("GROQ_API_KEY"))


def describe_image(image_bytes: bytes, content_type: str,
                   question: str = "Describe this image in detail.") -> str:
    key = os.environ.get("GROQ_API_KEY")
    if not key:
        raise ValueError("Vision needs the free Groq key configured on the "
                         "server. It is not set, so I cannot see images yet.")
    if len(image_bytes) > 3_500_000:
        raise ValueError("That image is too large for the vision route "
                         "(about 3.5 MB max).")
    data_uri = (f"data:{content_type};base64,"
                + base64.b64encode(image_bytes).decode())
    body = json.dumps({
        "model": VISION_MODEL,
        "messages": [{"role": "user", "content": [
            {"type": "text", "text": question[:1000]},
            {"type": "image_url", "image_url": {"url": data_uri}},
        ]}],
        "max_tokens": 700,
    }).encode()
    req = urllib.request.Request(
        GROQ_URL, data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"})
    try:
        with urllib.request.urlopen(req, timeout=45) as resp:
            payload = json.loads(resp.read())
    except urllib.error.HTTPError as exc:
        raise ValueError(f"The vision route answered HTTP {exc.code}. "
                         "The model may be rate limited or unavailable "
                         "on the free tier right now.") from exc
    except (urllib.error.URLError, TimeoutError) as exc:
        raise ValueError("The vision route could not be reached.") from exc
    try:
        text = payload["choices"][0]["message"]["content"].strip()
    except (KeyError, IndexError, TypeError) as exc:
        raise ValueError("The vision route returned no description.") from exc
    if not text:
        raise ValueError("The vision route returned no description.")
    return text
