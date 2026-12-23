"""Capability registry and extension interfaces for Dovaria AI.

Three honest buckets: live now, needs the person's own account or a
decision, and not built. Extension interfaces (connectors, background
jobs, push) exist so those can be added per person later; nothing
here pretends they are connected. Dammy's or Ember's private access
is never duplicated into Dovaria AI.
"""
from __future__ import annotations

import os
from typing import Protocol, runtime_checkable


def capability_report(platform_status: dict | None = None) -> dict:
    groq = bool(os.environ.get("GROQ_API_KEY"))
    tavily = bool(os.environ.get("TAVILY_API_KEY", "").strip())
    exa = bool(os.environ.get("EXA_API_KEY", "").strip())
    keyed = [n for n, on in (("Tavily basic", tavily),
                              ("Exa lite", exa)) if on]
    search_detail = (
        (", then ".join(keyed) + " first when keyed; " if keyed else
         "Tavily basic then Exa lite first if their free keys are set; ")
        + "Brave and DuckDuckGo merged, Bing and Marginalia fill gaps; "
          "results relevance-filtered, exact-phrase retry on keyless "
          "routes only, junk refused")
    openrouter = bool(os.environ.get("OPENROUTER_API_KEY"))
    live = [
        {"name": "Chat with memory", "detail": "Free model routes: "
         + ", ".join([n for n, on in (("Groq", groq), ("OpenRouter", openrouter))
                      if on] + ["Kilo keyless", "OVH keyless",
                                "Pollinations keyless"])},
        {"name": "Voice in and out", "detail": "Browser speech recognition "
         "and synthesis, no key"},
        {"name": "Image generation", "detail": "Pollinations free route; "
         "prompt is sent to Pollinations"},
        {"name": "Web search", "detail": search_detail},
        {"name": "Read public pages", "detail": "SSRF-guarded fetch, "
         "text extraction, source link kept"},
        {"name": "File upload", "detail": "Text, markdown, CSV, JSON read "
         "locally; CSV summarized"},
        {"name": "Documents", "detail": "Downloadable txt, md, CSV, HTML, PDF"},
        {"name": "Calculator and data tools", "detail": "Safe arithmetic, "
         "statistics, word count, JSON check"},
        {"name": "Tasks, goals, reminders", "detail": "Stored per person; "
         "shown in app; Web Push once notifications are enabled "
         "in Account"},
        {"name": "Memory controls", "detail": "View, export, and delete "
         "your own memory"},
        {"name": "Streaming replies", "detail": "Reply delivered in chunks "
         "over server-sent events"},
    ]
    live.append({"name": "Vision", "detail": "Uploaded images described "
                 "by Groq, then OpenRouter free, then Pollinations "
                 "keyless; the image goes to the provider that answers"})
    status = platform_status or {}
    durable = bool(status.get("durable",
                              os.environ.get("DATABASE_URL")))
    storage_error = status.get("storage_error")
    # Push self-configures: VAPID keys are generated and persisted in
    # the database when the env vars are absent.
    push = bool(status.get("push_configured", True))
    pollinations = bool(os.environ.get("POLLINATIONS_API_KEY"))
    live += [
        {"name": "Accounts and sign-in", "detail": "Email and password "
         "(hashed), session cookie, guest data merges into the account"},
        {"name": "Feed, ideas, tracking", "detail": "Per-person panels and "
         "chat commands"},
        {"name": "Group rooms", "detail": "Create a room, invite code, "
         "members post and read"},
        {"name": "Background jobs", "detail": "Scheduled checks and "
         "reminders run in-process while the server is awake; results in "
         "notifications and feed"},
        {"name": "Parallel workers", "detail": "Say: parallel: <topic> for "
         "three model workers (facts, risks, moves)"},
        {"name": "Memory consolidation", "detail": "Say: consolidate memory"},
        {"name": "Weather, places, maps", "detail": "Open-Meteo and "
         "OpenStreetMap, free, no key"},
        {"name": "Shopping, travel, food, tickets search", "detail":
         "Search with links only; never books, buys, or pays"},
        {"name": "Office files", "detail": "Create and read xlsx, docx, "
         "pptx; read PDF text; OCR via vision on page images; "
         "downloadable HTML app/page generator"},
        {"name": "Code execution", "detail": "Python/JavaScript in a "
         "free external sandbox (Paiza.IO, then Judge0, then Wandbox); "
         "code is sent there; no local shell"},
        {"name": "Avatar", "detail": "Via the free image route"},
        {"name": "Vault and approvals", "detail": "Per-person encrypted "
         "vault (your passphrase) and an approvals queue"},
        {"name": "Transcription and voice notes", "detail":
         "Groq Whisper and Orpheus when GROQ_API_KEY is set"
         if groq else "Needs GROQ_API_KEY on the server"},
        {"name": "Podcast", "detail": "Script plus Groq TTS audio when "
         "the key is set" if groq else "Script only until GROQ_API_KEY is set"},
    ]
    needs_account = [
        {"name": "Durable storage", "detail":
         "Postgres connected; memory, accounts, and rooms survive "
         "restarts" if durable else
         ("DATABASE_URL is set but Postgres is unreachable ("
          + str(storage_error) + "); running on ephemeral SQLite "
          "until it connects" if storage_error else
          "Set DATABASE_URL (free Postgres) so memory, accounts, and "
          "rooms survive restarts; until then disk is ephemeral")},
        {"name": "Phone push reminders", "detail":
         "VAPID keys configured on the server (generated and stored "
         "in its database when not set in env); enable notifications "
         "in Account" if push else
         "VAPID keys could not be configured on the server yet"},
        {"name": "Email, calendar, contacts", "detail": "Per-user OAuth "
         "connect flow is built (Google/Microsoft) and the connector "
         "encryption key self-configures in the server database; "
         "still needs the owner's OAuth client id/secret on the "
         "server, then each person connects only their own account"},
        {"name": "Video, music, image editing", "detail":
         "Pollinations key configured, but video/music models are "
         "paid-only and image editing costs pollen; at 0 pollen "
         "balance these do not generate" if pollinations else
         "Needs a POLLINATIONS_API_KEY plus pollen credit; video/"
         "music are paid-only, no verified free route"},
    ]
    not_built = [
        {"name": "Browser control and website actions", "detail": "Reads "
         "public pages only; does not click, sign in, or submit as you"},
        {"name": "Its own computer and terminal", "detail": "No shell; "
         "code runs only in an external sandbox (Paiza/Judge0/Wandbox)"},
        {"name": "Payments and wallet", "detail": "Never without the "
         "person's own explicit go and their own payment route"},
        {"name": "Calls and texts", "detail": "Needs a telephony provider "
         "and number; not free, not built"},
        {"name": "Health, home devices, photo library", "detail": "Need "
         "device integrations each person grants; not built"},
    ]
    return {"live": live, "needs_account_or_decision": needs_account,
            "not_built": not_built,
            "hard_lines": ["Free routes only, no cards",
                           "No Grok or xAI",
                           "Nobody's private access is duplicated",
                           "Send, submit, pay, sign, deploy need explicit go"]}


@runtime_checkable
class Connector(Protocol):
    """A per-person account connector (email, calendar, ...).

    Implementations must hold only that person's own credentials,
    granted by them, and report honestly when not connected.
    """
    name: str

    def status(self, person_id: str) -> dict: ...
    def connect_url(self, person_id: str) -> str | None: ...


@runtime_checkable
class BackgroundJob(Protocol):
    """Work between conversations. Needs a worker process to run."""
    name: str

    def schedule(self, person_id: str, spec: dict) -> str: ...
    def cancel(self, job_id: str) -> bool: ...


@runtime_checkable
class PushChannel(Protocol):
    """Reminder delivery to a person's device. Needs their permission."""
    name: str

    def subscribed(self, person_id: str) -> bool: ...
    def send(self, person_id: str, title: str, body: str) -> bool: ...


class ExtensionRegistry:
    """Holds extension implementations; empty means honestly not live."""

    def __init__(self):
        self.connectors: dict[str, Connector] = {}
        self.jobs: dict[str, BackgroundJob] = {}
        self.push: dict[str, PushChannel] = {}

    def status(self) -> dict:
        return {"connectors": sorted(self.connectors),
                "background_jobs": sorted(self.jobs),
                "push_channels": sorted(self.push),
                "note": "Empty lists mean not connected. Nothing is faked."}


EXTENSIONS = ExtensionRegistry()
