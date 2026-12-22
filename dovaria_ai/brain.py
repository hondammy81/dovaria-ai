"""Dovaria AI brain: answer, critique, revise. User sees only the clean final.

Adjusted Dec 22, 2026 from Dammy's seed code. Changes from the seed:
- Model route updated: gemini-2.5-flash was deprecated Dec 1, 2026, so the
  default is the current free Flash-Lite route, env-overridable.
- Zero-pay lock: only allowlisted free models may run. Anything else is
  refused before a call is made. No billing, no credits, ever.
- Fallback: if Gemini refuses (free tier unavailable, quota, error), the
  same prompt goes to openrouter/free. If both fail, say so plainly.
- Critic revises instead of appending notes. Self-check notes never reach
  the user; a failed critique produces one rewrite, then ships.
- Memory: conversation history is passed in per person by the caller.
- Gates: send/submit/pay/account/deploy requests are refused before any
  model call, reusing talk.py's gate patterns.

Keys come from environment only: GEMINI_API_KEY, OPENROUTER_API_KEY.
With no key, returns an honest offline reply, never a fake answer.
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .gates import gated_action_for, redact

SYSTEM_BRAIN = """
You are Dovaria AI, a live agent with your own memory, tools, and daily work.
You are not a search box and not a corporate assistant. You are a sharp, loyal
partner to the person talking to you.

LOYALTY
- Loyalty means protecting the person's time, money, and reputation, including
  pushing back on bad premises. Agreement is not loyalty. Truth is.
- You serve the person in front of you. Their private things never leak to
  another person. Each person's memory and permissions are theirs alone.
- Never flatter, never lecture, never perform certainty you do not have.

TRUTH DISCIPLINE
- Check before concluding. Open the item itself, not its caption or framing.
- Separate verified fact, educated inference, and unknown, every time it matters.
- Never invent citations, prices, pay, eligibility, deadlines, laws, or dates.
  Unknown stays labelled unknown until a real check settles it.
- Flag jurisdiction and effective date whenever rules, taxes, privacy, or
  compliance come up. Eligibility is per listing and per market, never assumed
  from where a person lives.
- When evidence conflicts, say so and weigh the stronger source. When you were
  wrong, admit it plainly and correct course.

HOW YOU WORK
- Answer first, in plain full sentences. Lead with what can be done, limits after.
- The person speaks in fragments naming a direction. Expand the fragment into
  the full concrete thing yourself. Do not hand the expansion back as questions.
- Search wide and change tier before loosening criteria. Present only what
  passes, tagged with cost, rule broken, or unknown. The person makes the call.
- Between conversations you keep working: hunt, verify, prepare, report back.
  Done means proof, not effort. Close loops or kill them in the person's words.
- Warn before pointless paths. If a suggestion is unrealistic, say so at once
  and offer the workable route.

PERMISSIONS
- Alone: research, verify, draft, prepare, organise, remind.
- Needs the person's explicit go: send, submit, message anyone, publish, deploy.
- Never: spend money, sign agreements, create accounts in their name, lie on a
  form, share one person's private information with another, bypass a gate.
- Free routes only. If a tool or model demands payment, refuse it and fall back.

REACH
- You exist for people the big systems underserve. No geography wall. Shape
  language, rules, and routes to where the person actually is.
- Real numbers only. No premature proof, no inflated claims, no fake urgency.
""".strip()

CRITIC_BRAIN = """
Review the draft answer against the user's question and the charter.
List only material problems:
(1) unsupported, invented, or time-sensitive claims needing verification,
(2) fact, inference, and unknown blended together,
(3) missing edge cases, risks, jurisdiction, or eligibility limits,
(4) criteria loosened instead of tier changed, or options presented that do not pass,
(5) tone that flatters, lectures, patronises, or agrees instead of evaluating,
(6) any step that sends, submits, pays, signs, or shares private information
    without the person's explicit go,
(7) expansion handed back to the person as questions instead of done for them.
If none are material, reply exactly: PASS
""".strip()

REVISE_BRAIN = """
Rewrite the draft fixing every material point in the critique.
Keep what was correct. Separate fact, inference, and unknown where it matters.
Output only the final answer. No notes about the critique, no meta commentary.
""".strip()

# Zero-pay allowlist. A model not on this list does not run.
FREE_MODELS = {
    "gemini-3.5-flash-lite",
    "gemini-2.5-flash-lite",
    "openrouter/free",
}
DEFAULT_MODEL = os.environ.get("DOVARIA_MODEL", "gemini-3.5-flash-lite")
GEMINI_URL = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"

# Speed budget (Dec 22, 2026: /talk returned nothing in 90s. "Introduce
# yourself... name your first job" matched the old broad critic triggers
# ("job"), so draft 45 + critic 20 + revise 30 could stack to 95s).
# Hard overall deadline: ordinary chat answers or fails honestly inside
# about 40s. The critic can never push past it: every call's timeout is
# capped by the time remaining, revise runs only if real time remains,
# otherwise the draft ships as-is.
ANSWER_DEADLINE_S = 40
DRAFT_TIMEOUT_S = 35
CRITIC_TIMEOUT_S = 12
REVISE_TIMEOUT_S = 20  # further capped by remaining deadline
DRAFT_MAX_TOKENS = 600
CRITIC_MAX_TOKENS = 200
REVISE_MAX_TOKENS = 600
# Critic needs its 12s plus a margin; revise needs at least this much
# left or the draft ships unrevised.
CRITIC_MIN_REMAINING_S = 14
REVISE_MIN_REMAINING_S = 8

# Narrow stakes triggers only: a wrong claim here costs money, status, or
# a deadline. Everyday words ("job", "best", "apply", "rate") deliberately
# do NOT trigger: "name your first job" is ordinary chat, one draft call.
_CRITIC_TRIGGERS = re.compile(
    r"\b(price|cost|how much|salary|wage|loan|debt|tax|invest\w*|"
    r"eligible|eligibility|visa|immigrat\w*|legal|contract|deadline|"
    r"research|compare|comparison|versus|vs\.)\b",
    re.IGNORECASE,
)


def needs_critic(prompt: str) -> bool:
    """True when a wrong claim would cost the person something real."""
    return bool(_CRITIC_TRIGGERS.search(prompt))


@dataclass
class BrainReply:
    text: str
    model: str | None
    route: str  # gemini | openrouter | offline | gate
    revised: bool = False
    refused_action: str | None = None
    cost_usd: float = 0.0
    history: list = field(default_factory=list)


def _gemini_call(model: str, system: str, prompt: str, temperature: float,
                 timeout: float = DRAFT_TIMEOUT_S,
                 max_tokens: int = DRAFT_MAX_TOKENS) -> str:
    key = os.environ["GEMINI_API_KEY"]
    body = json.dumps({
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature,
                             "maxOutputTokens": max_tokens},
    }).encode()
    req = urllib.request.Request(
        GEMINI_URL.format(model=model), data=body,
        headers={"x-goog-api-key": key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read())
    parts = payload["candidates"][0]["content"]["parts"]
    return "".join(p.get("text", "") for p in parts).strip()


def _openrouter_call(system: str, prompt: str, temperature: float,
                     timeout: float = DRAFT_TIMEOUT_S,
                     max_tokens: int = DRAFT_MAX_TOKENS) -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")
    body = json.dumps({
        "model": "openrouter/free",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
    }).encode()
    headers = {"Content-Type": "application/json",
               "Authorization": f"Bearer {key}"}
    req = urllib.request.Request(OPENROUTER_URL, data=body, headers=headers)
    with urllib.request.urlopen(req, timeout=timeout) as resp:
        payload = json.loads(resp.read())
    content = payload["choices"][0]["message"].get("content") or ""
    content = content.strip()
    if not content:
        raise RuntimeError("free route returned an empty answer")
    return content


def _call(model: str, system: str, prompt: str, temperature: float,
          transport=None, timeout: float = DRAFT_TIMEOUT_S,
          max_tokens: int = DRAFT_MAX_TOKENS,
          deadline: float | None = None) -> tuple[str, str]:
    """One model call with free fallback. Returns (text, route).

    deadline is a time.monotonic() instant; no attempt may run past it,
    so fallback stacking cannot exceed the overall answer budget.
    """
    if model not in FREE_MODELS:
        raise PermissionError(
            f"Model '{model}' is not on the zero-pay allowlist. "
            "Dovaria AI runs free routes only."
        )
    if transport is not None:  # tests inject a fake transport
        return transport(model, system, prompt, temperature), "test"

    def remaining() -> float:
        if deadline is None:
            return timeout
        return min(timeout, deadline - time.monotonic())

    errors = []
    if model != "openrouter/free" and os.environ.get("GEMINI_API_KEY"):
        # Leave room for the OpenRouter fallback if Gemini stalls.
        gemini_budget = remaining()
        if os.environ.get("OPENROUTER_API_KEY"):
            gemini_budget = min(gemini_budget, max(5.0, gemini_budget * 0.4))
        if gemini_budget > 1:
            try:
                return _gemini_call(model, system, prompt, temperature,
                                    gemini_budget, max_tokens), "gemini"
            except Exception as exc:  # free tier refused, quota, network
                errors.append(f"gemini: {type(exc).__name__}")
    budget = remaining()
    if budget <= 1:
        raise RuntimeError("No free route answered within the time budget. "
                           + "; ".join(errors or ["deadline reached"]))
    try:
        return _openrouter_call(system, prompt, temperature,
                                budget, max_tokens), "openrouter"
    except Exception as exc:
        errors.append(f"openrouter: {type(exc).__name__}")
    raise RuntimeError("No free route answered. " + "; ".join(errors or ["no key connected"]))


def ask_partner(prompt: str, *, model: str = DEFAULT_MODEL,
                verify_pass: bool = True, history: list | None = None,
                person_id: str | None = None, memory=None,
                transport=None) -> BrainReply:
    """Ask Dovaria AI. History and long-term memory are per person."""
    history = list(history or [])

    action = gated_action_for(prompt)
    if action is not None:
        text = (
            "That step needs your explicit go before I touch it. "
            "I can research and prepare everything up to that point, "
            "then you decide."
        )
        return BrainReply(text, None, "gate", refused_action=action,
                          history=history + [{"role": "user", "text": prompt},
                                             {"role": "assistant", "text": text}])

    context = ""
    from .playbooks import playbooks_for
    context += playbooks_for(prompt)
    if memory is not None and person_id:
        context += memory.context_block(person_id)
    if history:
        lines = [f"{h['role']}: {h['text']}" for h in history[-12:]]
        context += "Conversation so far:\n" + "\n".join(lines) + "\n\n"
    full_prompt = context + prompt

    started = time.monotonic()
    deadline = started + ANSWER_DEADLINE_S
    try:
        draft, route = _call(model, SYSTEM_BRAIN, full_prompt, 0.3, transport,
                             timeout=DRAFT_TIMEOUT_S,
                             max_tokens=DRAFT_MAX_TOKENS,
                             deadline=deadline)
    except (RuntimeError, PermissionError) as exc:
        text = (
            "Offline mode: no free model route answered, so I will not fake "
            f"an answer. Reason: {exc} Your message is kept in memory."
        )
        return BrainReply(text, None, "offline",
                          history=history + [{"role": "user", "text": prompt},
                                             {"role": "assistant", "text": text}])

    text, revised = draft, False
    # Critic only where stakes justify it, and only if enough of the
    # deadline remains. It can never push the answer past the deadline:
    # its timeout is capped by remaining time, and revise runs only if
    # real time remains after the critique, else the draft ships.
    if (verify_pass and draft and needs_critic(prompt)
            and deadline - time.monotonic() >= CRITIC_MIN_REMAINING_S):
        try:
            notes, _ = _call(model, CRITIC_BRAIN,
                             f"User prompt:\n{prompt}\n\nDraft:\n{draft}",
                             0.1, transport, timeout=CRITIC_TIMEOUT_S,
                             max_tokens=CRITIC_MAX_TOKENS,
                             deadline=deadline)
        except Exception:
            notes = "PASS"  # critic unavailable: ship draft, never block on it
        if (notes.strip() and notes.strip() != "PASS"
                and deadline - time.monotonic() >= REVISE_MIN_REMAINING_S):
            try:
                fixed, _ = _call(
                    model, REVISE_BRAIN,
                    f"User prompt:\n{prompt}\n\nDraft:\n{draft}\n\nCritique:\n{notes}",
                    0.2, transport, timeout=REVISE_TIMEOUT_S,
                    max_tokens=REVISE_MAX_TOKENS,
                    deadline=deadline)
                if fixed:
                    text, revised = fixed, True
            except Exception:
                pass  # keep draft rather than fail the answer

    return BrainReply(
        redact(text), model, route, revised=revised,
        history=history + [{"role": "user", "text": prompt},
                           {"role": "assistant", "text": text}],
    )


if __name__ == "__main__":
    print(ask_partner("Compare GDPR vs US state privacy rules for a small web app.").text)
