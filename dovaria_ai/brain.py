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


@dataclass
class BrainReply:
    text: str
    model: str | None
    route: str  # gemini | openrouter | offline | gate
    revised: bool = False
    refused_action: str | None = None
    cost_usd: float = 0.0
    history: list = field(default_factory=list)


def _gemini_call(model: str, system: str, prompt: str, temperature: float) -> str:
    key = os.environ["GEMINI_API_KEY"]
    body = json.dumps({
        "system_instruction": {"parts": [{"text": system}]},
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {"temperature": temperature},
    }).encode()
    req = urllib.request.Request(
        GEMINI_URL.format(model=model), data=body,
        headers={"x-goog-api-key": key, "Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=120) as resp:
        payload = json.loads(resp.read())
    parts = payload["candidates"][0]["content"]["parts"]
    return "".join(p.get("text", "") for p in parts).strip()


def _openrouter_call(system: str, prompt: str, temperature: float) -> str:
    key = os.environ.get("OPENROUTER_API_KEY")
    body = json.dumps({
        "model": "openrouter/free",
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": prompt},
        ],
        "temperature": temperature,
    }).encode()
    headers = {"Content-Type": "application/json"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(OPENROUTER_URL, data=body, headers=headers)
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")
    with urllib.request.urlopen(req, timeout=120) as resp:
        payload = json.loads(resp.read())
    return payload["choices"][0]["message"]["content"].strip()


def _call(model: str, system: str, prompt: str, temperature: float,
          transport=None) -> tuple[str, str]:
    """One model call with free fallback. Returns (text, route)."""
    if model not in FREE_MODELS:
        raise PermissionError(
            f"Model '{model}' is not on the zero-pay allowlist. "
            "Dovaria AI runs free routes only."
        )
    if transport is not None:  # tests inject a fake transport
        return transport(model, system, prompt, temperature), "test"
    errors = []
    if model != "openrouter/free" and os.environ.get("GEMINI_API_KEY"):
        try:
            return _gemini_call(model, system, prompt, temperature), "gemini"
        except Exception as exc:  # free tier refused, quota, network
            errors.append(f"gemini: {type(exc).__name__}")
    try:
        return _openrouter_call(system, prompt, temperature), "openrouter"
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
        context = "Conversation so far:\n" + "\n".join(lines) + "\n\n"
    full_prompt = context + prompt

    try:
        draft, route = _call(model, SYSTEM_BRAIN, full_prompt, 0.3, transport)
    except (RuntimeError, PermissionError) as exc:
        text = (
            "Offline mode: no free model route answered, so I will not fake "
            f"an answer. Reason: {exc} Your message is kept in memory."
        )
        return BrainReply(text, None, "offline",
                          history=history + [{"role": "user", "text": prompt},
                                             {"role": "assistant", "text": text}])

    text, revised = draft, False
    if verify_pass and draft:
        try:
            notes, _ = _call(model, CRITIC_BRAIN,
                             f"User prompt:\n{prompt}\n\nDraft:\n{draft}",
                             0.1, transport)
        except Exception:
            notes = "PASS"  # critic unavailable: ship draft, never block on it
        if notes.strip() and notes.strip() != "PASS":
            try:
                fixed, _ = _call(
                    model, REVISE_BRAIN,
                    f"User prompt:\n{prompt}\n\nDraft:\n{draft}\n\nCritique:\n{notes}",
                    0.2, transport)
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
