"""Gates: send/submit/pay/account/deploy need the person's explicit go.

Matched on the request and refused before any model call. Also redacts
anything key-shaped from text leaving the agent.
"""
from __future__ import annotations

import re

_SECRET_RE = re.compile(r"(sk-[A-Za-z0-9_-]{8,}|Bearer\s+\S+)", re.IGNORECASE)

_GATED_PATTERNS: list[tuple[str, str]] = [
    ("submit_application", r"\b(submit|apply|send in)\b.{0,40}\b(application|resume|cv)\b|\bapply (for|to)\b"),
    ("make_payment", r"\b(pay|buy|purchase|subscribe|add credits?|top ?up)\b"),
    ("create_account", r"\b(create|open|register|sign up for)\b.{0,30}\baccount\b"),
    ("send_message", r"\b(message|email|dm|text|reply to)\b.{0,40}\b(as me|for me|in my name)\b|\bsend (an? )?(email|message)\b"),
    ("deploy", r"\b(deploy|push (it )?live|publish)\b"),
]


def redact(text: str) -> str:
    return _SECRET_RE.sub("[redacted]", text)


def gated_action_for(message: str) -> str | None:
    low = message.lower()
    for action, pattern in _GATED_PATTERNS:
        if re.search(pattern, low):
            return action
    return None
