"""Tests for dovaria_ai.services; all network is mocked via opener."""
import base64
import io
import json
import sys
import urllib.error
import urllib.parse
import wave
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dovaria_ai import services


class FakeResponse:
    def __init__(self, body, ctype="application/json"):
        self._body = body if isinstance(body, bytes) else body.encode()
        self.headers = {"Content-Type": ctype}

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def read(self, n=-1):
        return self._body if n is None or n < 0 else self._body[:n]


class FakeOpener:
    """Routes by URL substring; records every request."""

    def __init__(self, routes):
        self.routes = routes  # list of (substring, body-or-callable, ctype)
        self.requests = []

    def __call__(self, request, timeout=None):
        self.requests.append(request)
        for needle, body, ctype in self.routes:
            if needle in request.full_url:
                if callable(body):
                    body = body(request)
                if isinstance(body, Exception):
                    raise body
                return FakeResponse(body, ctype)
        raise AssertionError(f"unexpected URL {request.full_url}")


def json_body(payload):
    return json.dumps(payload)


GEOCODE_OK = json_body({"results": [{
    "name": "Southfield", "latitude": 42.4734, "longitude": -83.2219,
    "country": "United States", "admin1": "Michigan",
    "timezone": "America/Detroit"}]})


@pytest.fixture(autouse=True)
def _clean_env(monkeypatch):
    for name in ("GROQ_API_KEY", "GROQ_TTS_VOICE", "GROQ_WHISPER_MODEL",
                 "POLLINATIONS_API_KEY", "POLLINATIONS_VIDEO_MODEL",
                 "POLLINATIONS_IMAGE_EDIT_MODEL",
                 "WANDBOX_PYTHON_COMPILER", "WANDBOX_JS_COMPILER"):
        monkeypatch.delenv(name, raising=False)


# ---------------------------------------------------------------- weather

def test_geocode_and_weather():
    opener = FakeOpener([
        ("geocoding-api.open-meteo.com", GEOCODE_OK, "application/json"),
        ("api.open-meteo.com/v1/forecast", json_body({
            "timezone": "America/Detroit",
            "current": {"time": "2026-12-23T06:00", "temperature_2m": 31.5,
                        "weather_code": 71, "wind_speed_10m": 8.0},
            "current_units": {"temperature_2m": "°F"},
            "daily": {"time": ["2026-12-23", "2026-12-24"],
                      "weather_code": [71, 0],
                      "temperature_2m_max": [34.0, 40.0],
                      "temperature_2m_min": [25.0, 28.0],
                      "precipitation_probability_max": [80, 5]},
            "daily_units": {"temperature_2m_max": "°F"},
        }), "application/json"),
    ])
    spot = services.geocode("Southfield", opener=opener)
    assert spot["latitude"] == 42.4734 and spot["admin1"] == "Michigan"
    geo_url = opener.requests[0].full_url
    assert "name=Southfield" in geo_url and "count=1" in geo_url

    report = services.weather("Southfield", opener=opener)
    assert report["current"]["conditions"] == "slight snow"
    assert report["daily"][1]["conditions"] == "clear sky"
    assert report["daily"][0]["temperature_max"] == 34.0
    forecast_url = opener.requests[-1].full_url
    assert "temperature_unit=fahrenheit" in forecast_url
    assert "timezone=auto" in forecast_url


def test_geocode_not_found_and_blank():
    opener = FakeOpener([("geocoding", json_body({"results": []}),
                          "application/json")])
    with pytest.raises(ValueError, match="No place matching"):
        services.geocode("Nowheresville", opener=opener)
    with pytest.raises(ValueError):
        services.geocode(" ", opener=opener)


# ----------------------------------------------------------------- places

def test_places_near_nominatim_shape():
    opener = FakeOpener([
        ("geocoding-api.open-meteo.com", GEOCODE_OK, "application/json"),
        ("nominatim.openstreetmap.org/search", json_body([{
            "name": "Bean Coffee", "display_name": "Bean Coffee, Southfield",
            "lat": "42.47", "lon": "-83.22", "type": "cafe",
            "category": "amenity", "osm_type": "node", "osm_id": 123,
            "address": {"city": "Southfield"}}]), "application/json"),
    ])
    places = services.places_near("Southfield", "coffee", limit=5,
                                  opener=opener)
    assert places[0]["name"] == "Bean Coffee"
    assert places[0]["latitude"] == 42.47
    request = opener.requests[-1]
    query = urllib.parse.parse_qs(
        urllib.parse.urlparse(request.full_url).query)
    assert query["format"] == ["jsonv2"]
    assert query["limit"] == ["5"]
    assert query["bounded"] == ["0"]
    assert "coffee" in query["q"][0] and "viewbox" in query
    assert request.get_header("User-agent").startswith("DovariaAI/")


# ----------------------------------------------------------------- speech

def test_transcribe_requires_key_and_never_calls(monkeypatch):
    opener = FakeOpener([])
    with pytest.raises(ValueError, match="GROQ_API_KEY is not set"):
        services.transcribe_audio(b"audio", "a.wav", "audio/wav",
                                  opener=opener)
    assert opener.requests == []


def test_transcribe_multipart_shape(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-not-real")
    opener = FakeOpener([("api.groq.com/openai/v1/audio/transcriptions",
                          json_body({"text": "hello dovaria"}),
                          "application/json")])
    text = services.transcribe_audio(b"RIFFfake", "note.wav", "audio/wav",
                                     opener=opener)
    assert text == "hello dovaria"
    request = opener.requests[0]
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Bearer gsk-test-not-real"
    assert request.get_header("Content-type").startswith(
        "multipart/form-data; boundary=")
    assert b'name="model"' in request.data
    assert b"whisper-large-v3-turbo" in request.data
    assert b'filename="note.wav"' in request.data
    assert b"RIFFfake" in request.data


def test_transcribe_http_error_leaks_nothing(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk-secret-value")
    error = urllib.error.HTTPError(
        services.GROQ_TRANSCRIPTIONS_URL, 401, "Unauthorized", hdrs=None,
        fp=io.BytesIO(b'{"error":"gsk-secret-value"}'))
    opener = FakeOpener([("transcriptions", error, "application/json")])
    with pytest.raises(ValueError) as caught:
        services.transcribe_audio(b"x", "a.wav", "audio/wav", opener=opener)
    assert "HTTP 401" in str(caught.value)
    assert "gsk-secret-value" not in str(caught.value)


def _wav(frames=800, rate=24000):
    out = io.BytesIO()
    with wave.open(out, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(rate)
        wav.writeframes(b"\x01\x00" * frames)
    return out.getvalue()


def test_tts_chunks_at_200_and_merges_wav(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-not-real")
    opener = FakeOpener([("api.groq.com/openai/v1/audio/speech",
                          _wav(), "audio/wav")])
    text = ("This is a sentence that keeps going. " * 12).strip()
    assert len(text) > 400
    body, ctype = services.text_to_speech(text, opener=opener)
    assert ctype == "audio/wav"
    assert len(opener.requests) >= 3
    for request in opener.requests:
        payload = json.loads(request.data.decode())
        assert payload["model"] == "canopylabs/orpheus-v1-english"
        assert payload["voice"] == "autumn"  # documented default
        assert payload["response_format"] == "wav"
        assert len(payload["input"]) <= 200
    with wave.open(io.BytesIO(body), "rb") as wav:
        assert wav.getnframes() == 800 * len(opener.requests)


def test_tts_voice_env_and_unknown_voice(monkeypatch):
    monkeypatch.setenv("GROQ_API_KEY", "gsk-test-not-real")
    monkeypatch.setenv("GROQ_TTS_VOICE", "hannah")
    opener = FakeOpener([("audio/speech", _wav(), "audio/wav")])
    services.text_to_speech("Hi there.", opener=opener)
    payload = json.loads(opener.requests[0].data.decode())
    assert payload["voice"] == "hannah"
    # "aura" is not a documented Orpheus voice; it must not be sent.
    with pytest.raises(ValueError, match="Unknown Orpheus voice"):
        services.text_to_speech("Hi.", voice="aura", opener=opener)
    assert len(opener.requests) == 1


def test_tts_requires_key():
    with pytest.raises(ValueError, match="GROQ_API_KEY is not set"):
        services.text_to_speech("Hi.", opener=FakeOpener([]))


# ------------------------------------------------------------------- code

WANDBOX_LIST = json_body([
    {"name": "cpython-3.12.1", "language": "Python"},
    {"name": "cpython-3.13.18", "language": "Python"},
    {"name": "pypy-3.10", "language": "Python"},
    {"name": "nodejs-20.11.0", "language": "JavaScript"},
    {"name": "nodejs-22.2.0", "language": "JavaScript"},
    {"name": "gcc-head", "language": "C++"},
])


def _http_error(code):
    return urllib.error.HTTPError("https://x", code, "err", {}, None)


def test_run_code_paiza_first():
    opener = FakeOpener([
        ("api.paiza.io/runners/create", json_body({"id": "r1"}),
         "application/json"),
        ("api.paiza.io/runners/get_details", json_body({
            "status": "completed", "stdout": "42\n", "stderr": "",
            "exit_code": "0"}), "application/json"),
    ])
    result = services.run_code("python", "print(6*7)", opener=opener)
    assert result["stdout"] == "42\n" and result["status"] == 0
    assert result["provider"] == "Paiza.IO"
    form = urllib.parse.parse_qs(opener.requests[0].data.decode())
    assert form["language"] == ["python3"]
    assert form["api_key"] == ["guest"]


def test_run_code_falls_back_to_judge0_then_wandbox():
    opener = FakeOpener([
        ("api.paiza.io", _http_error(403), "application/json"),
        ("ce.judge0.com/submissions/", json_body({
            "status": {"id": 3}, "stdout": "42\n", "stderr": None,
            "exit_code": 0}), "application/json"),
        ("ce.judge0.com/submissions", json_body({"token": "t1"}),
         "application/json"),
    ])
    result = services.run_code("js", "console.log(6*7)", opener=opener)
    assert result["provider"] == "Judge0" and result["stdout"] == "42\n"

    opener = FakeOpener([
        ("api.paiza.io", _http_error(403), "application/json"),
        ("ce.judge0.com", _http_error(502), "application/json"),
        ("wandbox.org/api/list.json", WANDBOX_LIST, "application/json"),
        ("wandbox.org/api/compile.json", json_body({
            "status": "1", "program_output": "",
            "program_error": "ReferenceError: x is not defined"}),
         "application/json"),
    ])
    result = services.run_code("js", "x", opener=opener)
    assert result["provider"] == "Wandbox"
    assert result["compiler"] == "nodejs-22.2.0"
    assert result["status"] == 1
    assert "ReferenceError" in result["stderr"]


def test_run_code_all_sandboxes_fail_honestly():
    opener = FakeOpener([
        ("api.paiza.io", _http_error(403), "application/json"),
        ("ce.judge0.com", _http_error(502), "application/json"),
        ("wandbox.org", _http_error(403), "application/json"),
    ])
    with pytest.raises(ValueError, match="All code sandboxes failed"):
        services.run_code("python", "print(1)", opener=opener)


def test_run_code_guards():
    opener = FakeOpener([])
    with pytest.raises(ValueError, match="Only python and javascript"):
        services.run_code("rust", "fn main(){}", opener=opener)
    with pytest.raises(ValueError, match="capped"):
        services.run_code("python", "x" * 20_001, opener=opener)
    assert opener.requests == []


# ------------------------------------------------------------------ media

def test_pollinations_no_key_is_honest_and_calls_nothing():
    opener = FakeOpener([])
    for kind in ("video", "music", "image-edit"):
        with pytest.raises(ValueError, match="POLLINATIONS_API_KEY"):
            services.pollinations_media(kind, "a sunset", opener=opener,
                                        image_bytes=b"png",
                                        filename="a.png")
    assert opener.requests == []


def test_pollinations_video_and_music(monkeypatch):
    monkeypatch.setenv("POLLINATIONS_API_KEY", "sk-test-not-real")
    opener = FakeOpener([
        ("gen.pollinations.ai/video/", b"\x00\x00\x00\x18ftypmp42",
         "video/mp4"),
        ("gen.pollinations.ai/v1/audio/speech", b"ID3music", "audio/mpeg"),
    ])
    body, ctype = services.pollinations_media(
        "video", "a sunset timelapse", opener=opener)
    assert ctype == "video/mp4" and body.endswith(b"ftypmp42")
    video_url = opener.requests[0].full_url
    assert "/video/a%20sunset%20timelapse" in video_url
    assert "model=veo" in video_url and "duration=4" in video_url
    assert "sk-test-not-real" not in video_url  # header only, never URL
    assert (opener.requests[0].get_header("Authorization")
            == "Bearer sk-test-not-real")

    body, ctype = services.pollinations_media(
        "music", "lofi piano loop", opener=opener, duration=30,
        instrumental=True)
    assert (body, ctype) == (b"ID3music", "audio/mpeg")
    payload = json.loads(opener.requests[1].data.decode())
    assert payload["model"] == "elevenmusic"
    assert payload["input"] == "lofi piano loop"
    assert payload["duration"] == 30 and payload["instrumental"] is True


def test_pollinations_image_edit_multipart_and_b64(monkeypatch):
    monkeypatch.setenv("POLLINATIONS_API_KEY", "sk-test-not-real")
    png = b"\x89PNG\r\n\x1a\nedited"
    opener = FakeOpener([(
        "gen.pollinations.ai/v1/images/edits",
        json_body({"data": [{"b64_json":
                             base64.b64encode(png).decode()}]}),
        "application/json")])
    body, ctype = services.pollinations_media(
        "image-edit", "make the sky a sunset", opener=opener,
        image_bytes=b"\x89PNGsource", filename="photo.png",
        ctype="image/png")
    assert (body, ctype) == (png, "image/png")
    request = opener.requests[0]
    assert b'name="image"; filename="photo.png"' in request.data
    assert b"make the sky a sunset" in request.data
    assert b"kontext" in request.data


def test_pollinations_image_edit_needs_source_and_kind_guard(monkeypatch):
    monkeypatch.setenv("POLLINATIONS_API_KEY", "sk-test-not-real")
    opener = FakeOpener([])
    with pytest.raises(ValueError, match="source image"):
        services.pollinations_media("image-edit", "sunset", opener=opener)
    with pytest.raises(ValueError, match="video, music, or image-edit"):
        services.pollinations_media("hologram", "x", opener=opener)
    assert opener.requests == []

def test_pollinations_credit_error_is_honest(monkeypatch):
    monkeypatch.setenv("POLLINATIONS_API_KEY", "sk-test-not-real")
    opener = FakeOpener([("gen.pollinations.ai/video/",
                          _http_error(402), "application/json")])
    with pytest.raises(ValueError, match="pollen credit"):
        services.pollinations_media("video", "sunset", opener=opener)
