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


def capability_report() -> dict:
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
         "shown in app. No phone push yet"},
        {"name": "Memory controls", "detail": "View, export, and delete "
         "your own memory"},
        {"name": "Streaming replies", "detail": "Reply delivered in chunks "
         "over server-sent events"},
    ]
    live.append({"name": "Vision", "detail": "Uploaded images described "
                 "by Groq, then OpenRouter free, then Pollinations "
                 "keyless; the image goes to the provider that answers"})
    needs_account = []
    needs_account += [
        {"name": "Email, calendar, contacts", "detail": "Each person "
         "connects their own account; interface ready, nothing connected"},
        {"name": "Durable storage", "detail": "Free host disk is ephemeral; "
         "memory resets on restart until an external database is chosen"},
        {"name": "Phone push reminders", "detail": "Needs web-push keys "
         "and the person's notification permission"},
        {"name": "Real accounts and sign-in", "detail": "Identity is a "
         "browser-held id today; proper auth is an owner decision"},
        {"name": "Background and scheduled work", "detail": "Needs a worker "
         "process; interface ready, not running"},
        {"name": "Maps, places, shopping, travel", "detail": "Need chosen "
         "providers and, for booking, the person's own accounts"},
    ]
    not_built = [
        {"name": "Video and music generation", "detail": "No verified free "
         "route wired yet"},
        {"name": "Browser control and website actions", "detail": "Reads "
         "public pages only; does not click, sign in, or submit"},
        {"name": "Code execution and app building", "detail": "Refused by "
         "design on a public endpoint; no arbitrary shell"},
        {"name": "Payments and wallet", "detail": "Never without the "
         "person's own explicit go and their own payment route"},
        {"name": "Group chats and other agents", "detail": "Not built"},
        {"name": "Transcription and podcasts", "detail": "Not built yet"},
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
