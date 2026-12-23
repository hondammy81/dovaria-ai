"""External services for Dovaria AI: weather, places, speech, code, media.

Stdlib only. Every function accepts an injectable ``opener`` with the
``urllib.request.urlopen`` shape -- ``opener(request, timeout=...)``
returning a context manager whose ``read(n)`` yields bytes and whose
``headers`` carry the content type -- so tests mock the network.

Endpoints verified against provider docs on 2026-12-23:

- Open-Meteo geocoding ``GET https://geocoding-api.open-meteo.com/v1/search``
  and forecast ``GET https://api.open-meteo.com/v1/forecast`` (keyless).
- Nominatim ``GET https://nominatim.openstreetmap.org/search``
  (``format=jsonv2``, identifying User-Agent, usage policy asks for at
  most 1 request/second; real calls are paced here).
- Groq Whisper ``POST https://api.groq.com/openai/v1/audio/transcriptions``
  (multipart ``file`` + ``model``, default ``whisper-large-v3-turbo``,
  25 MB free-tier cap).
- Groq Orpheus ``POST https://api.groq.com/openai/v1/audio/speech``
  (model ``canopylabs/orpheus-v1-english``, input max 200 characters,
  ``response_format`` wav only for Orpheus; documented English voices:
  autumn, diana, hannah, austin, daniel, troy -- there is no "aura").
- Code sandboxes, tried in order: Paiza.IO guest runners
  (``POST https://api.paiza.io/runners/create`` api_key=guest, then
  poll get_details; verified live 2026-12-23 for python3/javascript),
  Judge0 CE public (``POST https://ce.judge0.com/submissions`` then
  poll by token; no key), then Wandbox
  (``POST https://wandbox.org/api/compile.json``; returns HTTP 403
  from some shared hosting IPs, so it is last). Piston public API is
  whitelist-only since 2026-02-15 and is not used.
- Pollinations (key required, ``POLLINATIONS_API_KEY``):
  video ``GET https://gen.pollinations.ai/video/{prompt}?model=veo&duration=4``
  returning MP4; music ``POST https://gen.pollinations.ai/v1/audio/speech``
  with ``model=elevenmusic``; image edit
  ``POST https://gen.pollinations.ai/v1/images/edits`` multipart with
  ``image`` file + ``prompt`` + ``model=kontext``, returning JSON
  ``data[0].b64_json`` or ``data[0].url``. Aliases veo / elevenmusic /
  kontext verified in the live model catalogs 2026-12-23. BUT every
  video and music model is paid_only and kontext costs 0.03 pollen,
  so at 0 pollen balance these return a credit error; they are not
  free and must not be claimed live without pollen.

Keys travel in Authorization headers only, never in URLs, and are
never logged or included in error messages. Provider error bodies are
not echoed back either; only the HTTP status is reported.
"""
from __future__ import annotations

import base64
import http.client
import io
import json
import os
import re
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
import wave

USER_AGENT = "DovariaAI/1.0 (+https://dovaria-ai.onrender.com)"

GEOCODING_URL = "https://geocoding-api.open-meteo.com/v1/search"
FORECAST_URL = "https://api.open-meteo.com/v1/forecast"
NOMINATIM_URL = "https://nominatim.openstreetmap.org/search"
GROQ_TRANSCRIPTIONS_URL = "https://api.groq.com/openai/v1/audio/transcriptions"
GROQ_SPEECH_URL = "https://api.groq.com/openai/v1/audio/speech"
WANDBOX_LIST_URL = "https://wandbox.org/api/list.json"
WANDBOX_COMPILE_URL = "https://wandbox.org/api/compile.json"
POLLINATIONS_BASE = "https://gen.pollinations.ai"
PAIZA_CREATE_URL = "https://api.paiza.io/runners/create"
PAIZA_DETAILS_URL = "https://api.paiza.io/runners/get_details"
JUDGE0_URL = "https://ce.judge0.com/submissions"

DEFAULT_WHISPER_MODEL = "whisper-large-v3-turbo"
TTS_MODEL = "canopylabs/orpheus-v1-english"
# Documented Orpheus English voice IDs (Groq Orpheus docs).
TTS_VOICES = ("autumn", "diana", "hannah", "austin", "daniel", "troy")
DEFAULT_TTS_VOICE = "autumn"
TTS_CHUNK_CHARS = 200          # documented per-request input limit
MAX_TTS_CHARS = 2_000
MAX_AUDIO_BYTES = 25_000_000   # Groq free-tier transcription cap
MAX_CODE_CHARS = 20_000
MAX_STDIN_CHARS = 4_000
MAX_MEDIA_BYTES = 50_000_000
MAX_JSON_BYTES = 2_000_000

# WMO weather codes as documented by Open-Meteo.
_WEATHER_CODES = {
    0: "clear sky", 1: "mainly clear", 2: "partly cloudy", 3: "overcast",
    45: "fog", 48: "depositing rime fog",
    51: "light drizzle", 53: "moderate drizzle", 55: "dense drizzle",
    56: "light freezing drizzle", 57: "dense freezing drizzle",
    61: "slight rain", 63: "moderate rain", 65: "heavy rain",
    66: "light freezing rain", 67: "heavy freezing rain",
    71: "slight snow", 73: "moderate snow", 75: "heavy snow",
    77: "snow grains",
    80: "slight rain showers", 81: "moderate rain showers",
    82: "violent rain showers",
    85: "slight snow showers", 86: "heavy snow showers",
    95: "thunderstorm", 96: "thunderstorm with slight hail",
    99: "thunderstorm with heavy hail",
}


class ServiceError(ValueError):
    """A provider call failed; message carries no secrets or bodies."""


def _open(request, opener, timeout, provider, max_bytes):
    """Run one request; return (body, content_type)."""
    open_fn = opener if opener is not None else urllib.request.urlopen
    try:
        with open_fn(request, timeout=timeout) as resp:
            try:
                body = resp.read(max_bytes + 1)
            except http.client.IncompleteRead as exc:
                body = exc.partial or b""
            headers = getattr(resp, "headers", None)
            ctype = ""
            if headers is not None:
                get_ct = getattr(headers, "get_content_type", None)
                ctype = (get_ct() if callable(get_ct)
                         else (headers.get("Content-Type") or "")
                         .split(";")[0].strip())
    except urllib.error.HTTPError as exc:
        raise ServiceError(
            f"{provider} answered HTTP {exc.code}.") from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError,
            OSError, http.client.HTTPException) as exc:
        raise ServiceError(f"{provider} could not be reached.") from exc
    if len(body) > max_bytes:
        raise ServiceError(f"{provider} returned more data than allowed.")
    return body, ctype


def _request(url, *, method="GET", data=None, headers=None):
    merged = {"User-Agent": USER_AGENT, "Accept": "application/json"}
    merged.update(headers or {})
    return urllib.request.Request(url, data=data, headers=merged,
                                  method=method)


def _get_json(url, opener, timeout, provider, max_bytes=MAX_JSON_BYTES):
    body, _ = _open(_request(url), opener, timeout, provider,
                    max_bytes)
    try:
        return json.loads(body.decode("utf-8", "replace"))
    except ValueError as exc:
        raise ServiceError(f"{provider} returned unreadable data.") from exc


def _post_json(url, payload, opener, timeout, provider, headers=None,
               max_bytes=MAX_JSON_BYTES):
    request = _request(
        url, method="POST", data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json", **(headers or {})})
    return _open(request, opener, timeout, provider, max_bytes)


def _clean_place(place) -> str:
    place = " ".join(str(place or "").split())
    if len(place) < 2:
        raise ValueError("A place name of at least two characters is needed.")
    return place[:120]


# ---------------------------------------------------------------- weather

def geocode(place, *, opener=None, timeout=15) -> dict:
    """Resolve a place name via Open-Meteo geocoding (keyless)."""
    place = _clean_place(place)
    url = GEOCODING_URL + "?" + urllib.parse.urlencode(
        {"name": place, "count": 1, "language": "en", "format": "json"})
    data = _get_json(url, opener, timeout, "Open-Meteo geocoding")
    results = data.get("results") if isinstance(data, dict) else None
    if not results:
        raise ValueError(f"No place matching {place!r} was found.")
    hit = results[0]
    return {
        "name": hit.get("name") or place,
        "latitude": hit.get("latitude"),
        "longitude": hit.get("longitude"),
        "country": hit.get("country") or "",
        "admin1": hit.get("admin1") or "",
        "timezone": hit.get("timezone") or "",
    }


def weather(place, *, opener=None, timeout=15) -> dict:
    """Current conditions plus a 3-day outlook for a place name.

    Open-Meteo geocoding + forecast, keyless. Temperatures in
    Fahrenheit and wind in mph; the units block from the provider is
    passed through so callers never guess.
    """
    spot = geocode(place, opener=opener, timeout=timeout)
    params = {
        "latitude": spot["latitude"],
        "longitude": spot["longitude"],
        "current": ("temperature_2m,relative_humidity_2m,"
                    "apparent_temperature,is_day,precipitation,"
                    "weather_code,wind_speed_10m"),
        "daily": ("weather_code,temperature_2m_max,temperature_2m_min,"
                  "precipitation_probability_max"),
        "timezone": "auto",
        "forecast_days": 3,
        "temperature_unit": "fahrenheit",
        "wind_speed_unit": "mph",
    }
    url = FORECAST_URL + "?" + urllib.parse.urlencode(params)
    data = _get_json(url, opener, timeout, "Open-Meteo forecast")
    if not isinstance(data, dict) or "current" not in data:
        raise ServiceError("Open-Meteo forecast returned no current data.")
    current = dict(data["current"])
    current["conditions"] = _WEATHER_CODES.get(
        current.get("weather_code"), "unknown conditions")
    daily = data.get("daily") or {}
    days = []
    for i, date in enumerate(daily.get("time") or []):
        def pick(key, i=i):
            values = daily.get(key) or []
            return values[i] if i < len(values) else None
        days.append({
            "date": date,
            "conditions": _WEATHER_CODES.get(pick("weather_code"),
                                             "unknown conditions"),
            "temperature_max": pick("temperature_2m_max"),
            "temperature_min": pick("temperature_2m_min"),
            "precipitation_probability_max":
                pick("precipitation_probability_max"),
        })
    return {
        "place": spot,
        "timezone": data.get("timezone") or spot["timezone"],
        "current": current,
        "current_units": data.get("current_units") or {},
        "daily": days,
        "daily_units": data.get("daily_units") or {},
        "source": "Open-Meteo",
    }


# ----------------------------------------------------------------- places

_NOMINATIM_LOCK = threading.Lock()
_nominatim_last_at = 0.0


def places_near(place, query, *, limit=8, opener=None, timeout=15) -> list:
    """Search OpenStreetMap (Nominatim) for `query` near `place`.

    The place is geocoded first and passed as a viewbox bias
    (bounded=0, so results just outside still show). Real calls are
    paced to Nominatim's 1 request/second usage policy and carry an
    identifying User-Agent. Credit OpenStreetMap contributors when
    showing results.
    """
    query = " ".join(str(query or "").split())[:120]
    if not query:
        raise ValueError("A search query is needed, e.g. 'coffee'.")
    limit = max(1, min(20, int(limit)))
    spot = geocode(place, opener=opener, timeout=timeout)
    lat, lon = float(spot["latitude"]), float(spot["longitude"])
    span = 0.15  # ~16 km bias box; bounded=0 keeps it a bias, not a wall
    params = {
        "q": f"{query}, {spot['name']}",
        "format": "jsonv2",
        "limit": limit,
        "addressdetails": 1,
        "viewbox": f"{lon - span},{lat + span},{lon + span},{lat - span}",
        "bounded": 0,
    }
    url = NOMINATIM_URL + "?" + urllib.parse.urlencode(params)
    if opener is None:  # pace real traffic only; tests stay instant
        global _nominatim_last_at
        with _NOMINATIM_LOCK:
            wait = 1.1 - (time.monotonic() - _nominatim_last_at)
            if _nominatim_last_at and wait > 0:
                time.sleep(wait)
            _nominatim_last_at = time.monotonic()
    data = _get_json(url, opener, timeout, "Nominatim")
    if not isinstance(data, list):
        raise ServiceError("Nominatim returned unreadable data.")
    out = []
    for row in data[:limit]:
        if not isinstance(row, dict):
            continue
        try:
            row_lat, row_lon = float(row["lat"]), float(row["lon"])
        except (KeyError, TypeError, ValueError):
            continue
        out.append({
            "name": row.get("name") or "",
            "display_name": row.get("display_name") or "",
            "latitude": row_lat,
            "longitude": row_lon,
            "type": row.get("type") or "",
            "category": row.get("category") or row.get("class") or "",
            "address": row.get("address") or {},
            "osm_type": row.get("osm_type") or "",
            "osm_id": row.get("osm_id"),
        })
    return out


# ----------------------------------------------------------------- speech

def _groq_key() -> str:
    return os.environ.get("GROQ_API_KEY", "").strip()


def _multipart(fields, file_field, filename, body, ctype):
    boundary = "dovaria-" + uuid.uuid4().hex
    chunks = []
    for name, value in fields:
        chunks.append(
            f"--{boundary}\r\nContent-Disposition: form-data; "
            f'name="{name}"\r\n\r\n{value}\r\n'.encode())
    safe_name = re.sub(r'["\r\n]', "_",
                       os.path.basename(str(filename or "audio.wav")))
    chunks.append(
        f"--{boundary}\r\nContent-Disposition: form-data; "
        f'name="{file_field}"; filename="{safe_name}"\r\n'
        f"Content-Type: {ctype or 'application/octet-stream'}\r\n\r\n"
        .encode())
    chunks.append(body)
    chunks.append(f"\r\n--{boundary}--\r\n".encode())
    return b"".join(chunks), f"multipart/form-data; boundary={boundary}"


def transcribe_audio(body, filename, ctype, *, opener=None,
                     timeout=60) -> str:
    """Transcribe audio with Groq Whisper. Returns the transcript text.

    Requires GROQ_API_KEY; without it this raises ValueError saying so
    rather than pretending a transcript exists. The audio is sent to
    Groq. Supported uploads per Groq docs: flac, mp3, mp4, mpeg, mpga,
    m4a, ogg, wav, webm, up to 25 MB on the free tier.
    """
    key = _groq_key()
    if not key:
        raise ValueError(
            "Transcription is not configured: GROQ_API_KEY is not set, "
            "so Groq Whisper cannot be called.")
    if not body:
        raise ValueError("No audio was provided to transcribe.")
    if len(body) > MAX_AUDIO_BYTES:
        raise ValueError("That audio is over Groq's 25 MB upload limit.")
    model = (os.environ.get("GROQ_WHISPER_MODEL", "").strip()
             or DEFAULT_WHISPER_MODEL)
    payload, content_type = _multipart(
        [("model", model), ("response_format", "json"),
         ("temperature", "0")],
        "file", filename, body, ctype)
    request = _request(
        GROQ_TRANSCRIPTIONS_URL, method="POST", data=payload,
        headers={"Content-Type": content_type,
                 "Authorization": f"Bearer {key}"})
    raw, _ = _open(request, opener, timeout, "Groq Whisper",
                   MAX_JSON_BYTES)
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
        text = str(data["text"]).strip()
    except (ValueError, KeyError, TypeError) as exc:
        raise ServiceError("Groq Whisper returned no transcript.") from exc
    if not text:
        raise ServiceError("Groq Whisper returned an empty transcript.")
    return text


def _tts_chunks(text: str) -> list:
    """Split into <=200-char chunks on sentence, then word, boundaries."""
    chunks, rest = [], text.strip()
    while len(rest) > TTS_CHUNK_CHARS:
        window = rest[:TTS_CHUNK_CHARS + 1]
        cut = max(window.rfind(". "), window.rfind("! "),
                  window.rfind("? "), window.rfind("\n"))
        if cut < TTS_CHUNK_CHARS // 2:
            cut = window.rfind(" ")
        if cut <= 0:
            cut = TTS_CHUNK_CHARS
        else:
            cut += 1  # keep the punctuation with its sentence
        chunks.append(rest[:cut].strip())
        rest = rest[cut:].strip()
    if rest:
        chunks.append(rest)
    return [c for c in chunks if c]


def _merge_wavs(parts) -> bytes:
    """Concatenate same-format WAV chunks into one valid WAV."""
    if len(parts) == 1:
        return parts[0]
    params, frames = None, []
    for part in parts:
        try:
            with wave.open(io.BytesIO(part), "rb") as wav:
                current = wav.getparams()
                frames.append(wav.readframes(wav.getnframes()))
        except (wave.Error, EOFError) as exc:
            raise ServiceError(
                "Groq Orpheus returned audio that could not be "
                "joined into one file.") from exc
        if params is None:
            params = current
        elif current[:3] != params[:3]:  # channels, width, rate
            raise ServiceError(
                "Groq Orpheus returned mismatched audio chunks.")
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setparams(params)
        for frame in frames:
            wav.writeframes(frame)
    return out.getvalue()


def text_to_speech(text, voice=None, *, opener=None, timeout=60):
    """Speak text with Groq Orpheus. Returns (wav_bytes, content_type).

    Voice defaults to GROQ_TTS_VOICE, else the documented default
    "autumn". Documented English voices: autumn, diana, hannah,
    austin, daniel, troy. Input is chunked at the documented
    200-character per-request limit and the WAV chunks are joined.
    Requires GROQ_API_KEY.
    """
    key = _groq_key()
    if not key:
        raise ValueError(
            "Text-to-speech is not configured: GROQ_API_KEY is not "
            "set, so Groq Orpheus cannot be called.")
    text = " ".join(str(text or "").split())
    if not text:
        raise ValueError("Text-to-speech needs some text.")
    if len(text) > MAX_TTS_CHARS:
        raise ValueError(
            f"Text-to-speech is capped at {MAX_TTS_CHARS} characters "
            "per call.")
    voice = (voice or os.environ.get("GROQ_TTS_VOICE", "").strip()
             or DEFAULT_TTS_VOICE).strip().lower()
    if voice not in TTS_VOICES:
        raise ValueError(
            f"Unknown Orpheus voice {voice!r}. Documented voices: "
            + ", ".join(TTS_VOICES) + ".")
    parts, ctype = [], "audio/wav"
    for chunk in _tts_chunks(text):
        body, got = _post_json(
            GROQ_SPEECH_URL,
            {"model": TTS_MODEL, "input": chunk, "voice": voice,
             "response_format": "wav"},
            opener, timeout, "Groq Orpheus",
            headers={"Authorization": f"Bearer {key}",
                     "Accept": "audio/wav"},
            max_bytes=MAX_MEDIA_BYTES)
        if not body:
            raise ServiceError("Groq Orpheus returned no audio.")
        parts.append(body)
        if got:
            ctype = got
    return _merge_wavs(parts), ctype


# ------------------------------------------------------------------- code

_WANDBOX_LANGUAGES = {
    "python": ("Python", "cpython-", "WANDBOX_PYTHON_COMPILER"),
    "py": ("Python", "cpython-", "WANDBOX_PYTHON_COMPILER"),
    "javascript": ("JavaScript", "nodejs-", "WANDBOX_JS_COMPILER"),
    "js": ("JavaScript", "nodejs-", "WANDBOX_JS_COMPILER"),
    "node": ("JavaScript", "nodejs-", "WANDBOX_JS_COMPILER"),
}
_compiler_cache: dict = {}


def _version_key(name: str):
    return tuple(int(n) for n in re.findall(r"\d+", name))


def _wandbox_compiler(language, opener, timeout) -> str:
    label, prefix, env_name = _WANDBOX_LANGUAGES[language]
    override = os.environ.get(env_name, "").strip()
    if override:
        return override
    if opener is None and label in _compiler_cache:
        return _compiler_cache[label]
    try:
        data = _get_json(WANDBOX_LIST_URL, opener, timeout, "Wandbox",
                         max_bytes=2_000_000)
    except ServiceError:
        # List endpoint drops connections on shared networks; fall back
        # to last verified compiler names (env override still wins).
        fallback = {"Python": "cpython-3.13.18",
                    "JavaScript": "nodejs-20.17.0"}.get(label)
        if fallback:
            return fallback
        raise
    names = [row["name"] for row in data
             if isinstance(row, dict) and row.get("name")
             and str(row.get("language", "")).lower() == label.lower()]
    preferred = [n for n in names if n.startswith(prefix)] or names
    if not preferred:
        raise ServiceError(f"Wandbox lists no {label} compiler right now.")
    chosen = max(preferred, key=_version_key)
    if opener is None:
        _compiler_cache[label] = chosen
    return chosen


def _run_wandbox(language, code, stdin, opener, timeout) -> dict:
    """Run on Wandbox (last fallback).

    The code is sent to Wandbox (wandbox.org), a third-party service,
    to compile and run -- never include secrets in it. Compiler names
    are resolved from Wandbox's live list because they carry exact
    versions; WANDBOX_PYTHON_COMPILER / WANDBOX_JS_COMPILER override.
    Result: stdout, stderr, status (exit code when numeric), signal,
    compiler, language, and a note naming where the code ran.
    """
    language = str(language or "").strip().lower()
    if language not in _WANDBOX_LANGUAGES:
        raise ValueError(
            "Only python and javascript can be run here, not "
            f"{language or 'an unnamed language'!r}.")
    code = str(code or "")
    if not code.strip():
        raise ValueError("No code was provided to run.")
    if len(code) > MAX_CODE_CHARS:
        raise ValueError(
            f"Code is capped at {MAX_CODE_CHARS} characters per run.")
    stdin = str(stdin or "")
    if len(stdin) > MAX_STDIN_CHARS:
        raise ValueError(f"Stdin is capped at {MAX_STDIN_CHARS} characters.")
    compiler = _wandbox_compiler(language, opener, timeout)
    raw, _ = _post_json(
        WANDBOX_COMPILE_URL,
        {"compiler": compiler, "code": code, "stdin": stdin,
         "save": False},
        opener, timeout, "Wandbox")
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
    except ValueError as exc:
        raise ServiceError("Wandbox returned unreadable data.") from exc
    if not isinstance(data, dict):
        raise ServiceError("Wandbox returned unreadable data.")
    status = data.get("status")
    try:
        status = int(status)
    except (TypeError, ValueError):
        status = status if status not in (None, "") else None
    stderr = (data.get("program_error") or data.get("compiler_error")
              or data.get("compiler_message") or "")
    return {
        "stdout": data.get("program_output") or "",
        "stderr": stderr,
        "status": status,
        "signal": data.get("signal") or "",
        "compiler": compiler,
        "language": _WANDBOX_LANGUAGES[language][0],
        "provider": "Wandbox",
        "note": ("This code was sent to Wandbox (wandbox.org), a "
                 "third-party service, to run. Do not put secrets "
                 "in code sent there."),
    }


_PAIZA_LANGUAGES = {"python": "python3", "py": "python3",
                    "javascript": "javascript", "js": "javascript",
                    "node": "javascript"}
_JUDGE0_LANGUAGES = {"python": (109, "Python (3.13.2)"),
                     "py": (109, "Python (3.13.2)"),
                     "javascript": (102, "JavaScript (Node.js 22.08.0)"),
                     "js": (102, "JavaScript (Node.js 22.08.0)"),
                     "node": (102, "JavaScript (Node.js 22.08.0)")}


def _run_paiza(language, code, stdin, opener, timeout) -> dict:
    form = urllib.parse.urlencode({
        "language": _PAIZA_LANGUAGES[language], "source_code": code,
        "input": stdin, "api_key": "guest"}).encode()
    request = _request(PAIZA_CREATE_URL, method="POST", data=form,
                       headers={"Content-Type":
                                "application/x-www-form-urlencoded"})
    raw, _ = _open(request, opener, timeout, "Paiza.IO sandbox",
                   MAX_JSON_BYTES)
    try:
        run_id = json.loads(raw.decode("utf-8", "replace"))["id"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ServiceError("Paiza.IO sandbox returned no run id.") from exc
    deadline = time.monotonic() + max(timeout, 30)
    while True:
        url = PAIZA_DETAILS_URL + "?" + urllib.parse.urlencode(
            {"id": run_id, "api_key": "guest"})
        data = _get_json(url, opener, timeout, "Paiza.IO sandbox")
        if isinstance(data, dict) and data.get("status") == "completed":
            break
        if time.monotonic() > deadline:
            raise ServiceError("Paiza.IO sandbox run timed out.")
        if opener is None:
            time.sleep(1)
    try:
        status = int(data.get("exit_code"))
    except (TypeError, ValueError):
        status = None
    stderr = "\n".join(x for x in (data.get("build_stderr"),
                                    data.get("stderr")) if x)
    return {"stdout": data.get("stdout") or "", "stderr": stderr,
            "status": status, "signal": "",
            "compiler": _PAIZA_LANGUAGES[language],
            "language": _WANDBOX_LANGUAGES[language][0],
            "provider": "Paiza.IO",
            "note": ("This code was sent to Paiza.IO (api.paiza.io), "
                     "a third-party sandbox, to run. Do not put "
                     "secrets in code sent there.")}


def _run_judge0(language, code, stdin, opener, timeout) -> dict:
    lang_id, label = _JUDGE0_LANGUAGES[language]
    raw, _ = _post_json(JUDGE0_URL + "?base64_encoded=false",
                        {"source_code": code, "language_id": lang_id,
                         "stdin": stdin},
                        opener, timeout, "Judge0 sandbox")
    try:
        token = json.loads(raw.decode("utf-8", "replace"))["token"]
    except (ValueError, KeyError, TypeError) as exc:
        raise ServiceError("Judge0 sandbox returned no token.") from exc
    deadline = time.monotonic() + max(timeout, 30)
    while True:
        data = _get_json(
            f"{JUDGE0_URL}/{urllib.parse.quote(str(token), safe='')}"
            "?base64_encoded=false", opener, timeout, "Judge0 sandbox")
        status_id = ((data.get("status") or {}).get("id")
                     if isinstance(data, dict) else None)
        if status_id not in (1, 2):  # 1 queued, 2 processing
            break
        if time.monotonic() > deadline:
            raise ServiceError("Judge0 sandbox run timed out.")
        if opener is None:
            time.sleep(1)
    stderr = "\n".join(x for x in (data.get("compile_output"),
                                    data.get("stderr"),
                                    data.get("message")) if x)
    return {"stdout": data.get("stdout") or "", "stderr": stderr,
            "status": data.get("exit_code"), "signal": "",
            "compiler": label,
            "language": _WANDBOX_LANGUAGES[language][0],
            "provider": "Judge0",
            "note": ("This code was sent to Judge0 (ce.judge0.com), "
                     "a third-party sandbox, to run. Do not put "
                     "secrets in code sent there.")}


def run_code(language, code, *, stdin="", opener=None, timeout=30) -> dict:
    """Run Python/JavaScript in a free external sandbox.

    Order: Paiza.IO guest (verified live), Judge0 CE public, Wandbox
    (403s from some shared hosting IPs). Code is sent to whichever
    sandbox answers; never include secrets. No local shell, ever.
    """
    language = str(language or "").strip().lower()
    if language not in _WANDBOX_LANGUAGES:
        raise ValueError(
            "Only python and javascript can be run here, not "
            f"{language or 'an unnamed language'!r}.")
    code = str(code or "")
    if not code.strip():
        raise ValueError("No code was provided to run.")
    if len(code) > MAX_CODE_CHARS:
        raise ValueError(
            f"Code is capped at {MAX_CODE_CHARS} characters per run.")
    stdin = str(stdin or "")
    if len(stdin) > MAX_STDIN_CHARS:
        raise ValueError(f"Stdin is capped at {MAX_STDIN_CHARS} characters.")
    errors = []
    for runner in (_run_paiza, _run_judge0, _run_wandbox):
        try:
            return runner(language, code, stdin, opener, timeout)
        except ServiceError as exc:
            errors.append(str(exc))
    raise ServiceError("All code sandboxes failed: " + "; ".join(errors))


# ------------------------------------------------------------------ media

def _sniff_image(body: bytes) -> str:
    for magic, ctype in ((b"\xff\xd8\xff", "image/jpeg"),
                         (b"\x89PNG", "image/png"),
                         (b"GIF8", "image/gif"),
                         (b"RIFF", "image/webp")):
        if body.startswith(magic):
            return ctype
    return "image/png"


def pollinations_media(kind, prompt, *, opener=None, timeout=180,
                       image_bytes=None, filename=None, ctype=None,
                       model=None, duration=None, instrumental=None):
    """Generate video, music, or an edited image via Pollinations.

    Returns (bytes, content_type). Requires POLLINATIONS_API_KEY
    (from enter.pollinations.ai); without it this raises ValueError
    and makes no request -- these routes are not keyless. The prompt
    (and source image, for edits) is sent to gen.pollinations.ai.

    - kind="video": GET /video/{prompt}?model=veo&duration=4 -> MP4.
      Model via `model` or POLLINATIONS_VIDEO_MODEL; duration seconds.
    - kind="music": POST /v1/audio/speech with model=elevenmusic;
      optional duration (3-300s) and instrumental flag -> MP3.
    - kind="image-edit": POST /v1/images/edits multipart; needs
      image_bytes + filename of the source image, model defaults to
      kontext (POLLINATIONS_IMAGE_EDIT_MODEL overrides).
    """
    kind = str(kind or "").strip().lower().replace("_", "-")
    if kind in ("edit", "imageedit"):
        kind = "image-edit"
    if kind not in ("video", "music", "image-edit"):
        raise ValueError(
            "Pollinations media kind must be video, music, or "
            f"image-edit, not {kind or 'empty'!r}.")
    key = os.environ.get("POLLINATIONS_API_KEY", "").strip()
    if not key:
        raise ValueError(
            f"Pollinations {kind} is not configured: "
            "POLLINATIONS_API_KEY is not set. These gen.pollinations.ai "
            "routes require an API key from enter.pollinations.ai, so "
            "nothing was generated.")
    prompt = " ".join(str(prompt or "").split())
    if not prompt:
        raise ValueError(f"Pollinations {kind} needs a prompt.")
    auth = {"Authorization": f"Bearer {key}"}
    try:
        return _pollinations_media(kind, prompt, opener, timeout,
                                   image_bytes, filename, ctype, model,
                                   duration, instrumental, auth)
    except ServiceError as exc:
        if "HTTP 402" in str(exc) or "HTTP 403" in str(exc):
            raise ServiceError(
                f"Pollinations {kind} needs pollen credit: the key "
                "is configured but the balance cannot cover this "
                "model (video and music models are paid-only; "
                "image editing costs pollen). Nothing was "
                "generated.") from exc
        raise


def _pollinations_media(kind, prompt, opener, timeout, image_bytes,
                        filename, ctype, model, duration,
                        instrumental, auth):

    if kind == "video":
        if len(prompt) > 2_000:
            raise ValueError("Video prompts are capped at 2000 characters.")
        chosen = (model or os.environ.get("POLLINATIONS_VIDEO_MODEL", "")
                  .strip() or "veo")
        params = {"model": chosen, "duration": int(duration or 4)}
        url = (f"{POLLINATIONS_BASE}/video/"
               + urllib.parse.quote(prompt, safe="")
               + "?" + urllib.parse.urlencode(params))
        body, got = _open(_request(url, headers={**auth,
                                                 "Accept": "video/mp4"}),
                          opener, timeout, "Pollinations video",
                          MAX_MEDIA_BYTES)
        if not body:
            raise ServiceError("Pollinations returned no video.")
        return body, got or "video/mp4"

    if kind == "music":
        if len(prompt) > 4_096:  # documented /v1/audio/speech input cap
            raise ValueError("Music prompts are capped at 4096 characters.")
        payload = {"model": model or "elevenmusic", "input": prompt,
                   "response_format": "mp3"}
        if duration is not None:
            duration = float(duration)
            if not 3 <= duration <= 300:
                raise ValueError("Music duration must be 3-300 seconds.")
            payload["duration"] = duration
        if instrumental is not None:
            payload["instrumental"] = bool(instrumental)
        body, got = _post_json(
            f"{POLLINATIONS_BASE}/v1/audio/speech", payload, opener,
            timeout, "Pollinations music",
            headers={**auth, "Accept": "audio/mpeg"},
            max_bytes=MAX_MEDIA_BYTES)
        if not body:
            raise ServiceError("Pollinations returned no music.")
        return body, got or "audio/mpeg"

    # image-edit: only the documented multipart shape is implemented.
    if not image_bytes:
        raise ValueError(
            "Image editing needs the source image bytes: the "
            "documented Pollinations shape is a multipart upload of "
            "the image plus the edit prompt, so a prompt alone "
            "cannot be edited.")
    if len(image_bytes) > MAX_MEDIA_BYTES:
        raise ValueError("That source image is too large to edit.")
    chosen = (model or os.environ.get("POLLINATIONS_IMAGE_EDIT_MODEL", "")
              .strip() or "kontext")
    payload, content_type = _multipart(
        [("prompt", prompt[:2_000]), ("model", chosen)],
        "image", filename or "image.png", image_bytes,
        ctype or "image/png")
    request = _request(
        f"{POLLINATIONS_BASE}/v1/images/edits", method="POST",
        data=payload, headers={**auth, "Content-Type": content_type})
    raw, _ = _open(request, opener, timeout, "Pollinations image edit",
                   MAX_MEDIA_BYTES)
    try:
        data = json.loads(raw.decode("utf-8", "replace"))
        item = data["data"][0]
    except (ValueError, KeyError, IndexError, TypeError) as exc:
        raise ServiceError(
            "Pollinations image edit returned no image.") from exc
    if isinstance(item, dict) and item.get("b64_json"):
        try:
            body = base64.b64decode(item["b64_json"], validate=True)
        except ValueError as exc:
            raise ServiceError(
                "Pollinations image edit returned unreadable image "
                "data.") from exc
        return body, _sniff_image(body)
    url = item.get("url") if isinstance(item, dict) else None
    host = urllib.parse.urlparse(url or "").hostname or ""
    if url and (host == "pollinations.ai"
                or host.endswith(".pollinations.ai")):
        body, got = _open(_request(url, headers={"Accept": "image/*"}),
                          opener, timeout, "Pollinations image edit",
                          MAX_MEDIA_BYTES)
        if body:
            return body, got or _sniff_image(body)
    raise ServiceError("Pollinations image edit returned no usable image.")
