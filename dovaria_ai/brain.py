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
import logging
import os
import random
import re
import sys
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
# about 45s. The critic can never push past it: every call's timeout is
# capped by the time remaining, revise runs only if real time remains,
# otherwise the draft ships as-is. The first OpenRouter attempt is capped
# at 60% of the remaining budget so an empty/transient failure (the free
# router sometimes lands on a reasoning model that returns no content)
# still leaves room for one retry on a different free model.
ANSWER_DEADLINE_S = 45
DRAFT_TIMEOUT_S = 35
# Retry route: a named non-reasoning free model (verified on OpenRouter's
# public model list Dec 22, 2026). Zero-pay lock: only openrouter/free or
# a model id ending in :free may ever run.
# Rotation verified against OpenRouter public /models Dec 22, 2026
# (14 :free ids, all $0 prompt/completion). Named instruct models first:
# the openrouter/free router sometimes lands on reasoning models that
# burn the token budget thinking and return empty content, or stall.
# Live diag Dec 22 evening: 10/12 ordinary prompts answered, failures
# took 13s and 37s. Short per-attempt caps + fall-through fix that.
# Logs Dec 22 evening (rotation45, 8/12): 18/25 failed attempts were
# HTTP 429 on glm/gemma free, 7 empty_content finish_reason=length on
# liquid/nemotron/router (reasoning eating max_tokens). Fixes below:
# reasoning effort low + exclude, bigger max_tokens, per-model 429
# cooldown across requests, success-ordered rotation, wider free list
# (particle/flint/intellect verified live on public /models Dec 22).
OPENROUTER_MODELS = (
    "particle-ai/particle-1:free",
    "recursive/flint-v1.1:free",
    "google/gemma-4-31b-it:free",
    "google/gemma-4-26b-a4b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "z-ai/glm-5.3:free",
    "liquid/lfm-3-1.7b:free",
    "prime-intellect/intellect-4:free",
    "openrouter/free",
)
RATE_LIMIT_COOLDOWN_S = 60
EMPTY_COOLDOWN_S = 30
_cooldown_until: dict[str, float] = {}
_last_success: dict[str, float] = {}


def _ordered_models(now: float | None = None) -> list[str]:
    """Skip cooled-down models; recent successes first, base order ties."""
    now = time.monotonic() if now is None else now
    live = [m for m in OPENROUTER_MODELS
            if _cooldown_until.get(m, 0) <= now]
    if not live:  # all cooling: soonest-available first, still try
        live = sorted(OPENROUTER_MODELS,
                      key=lambda m: _cooldown_until.get(m, 0))
    base = {m: i for i, m in enumerate(OPENROUTER_MODELS)}
    return sorted(live, key=lambda m: (-_last_success.get(m, 0), base[m]))
OPENROUTER_RETRY_MODEL = OPENROUTER_MODELS[1]
ATTEMPT_TIMEOUT_S = 11
SHORT_SYSTEM_BRAIN = (
    "You are Dovaria AI, a sharp, loyal live agent with your own memory "
    "and tools. Answer first in plain full sentences, expand fragments "
    "into the concrete thing yourself, separate fact, inference, and "
    "unknown where it matters, never invent facts, prices, eligibility, "
    "or dates, and never flatter or lecture. Send, submit, pay, sign, "
    "and deploy steps need the person's explicit go."
)
RETRY_SYSTEM_BRAIN = SHORT_SYSTEM_BRAIN
log = logging.getLogger("dovaria.brain")
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False
CRITIC_TIMEOUT_S = 12
REVISE_TIMEOUT_S = 20  # further capped by remaining deadline
DRAFT_MAX_TOKENS = 1200
CRITIC_MAX_TOKENS = 500
REVISE_MAX_TOKENS = 1200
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


class EmptyReplyError(RuntimeError):
    """Free route answered with no usable content. Worth one retry."""


class TransientRouteError(RuntimeError):
    """Retryable route failure (429/5xx/network/malformed payload)."""

    def __init__(self, message: str, status: int | None = None):
        super().__init__(message)
        self.status = status


def _is_free_openrouter_model(model: str) -> bool:
    return model == "openrouter/free" or model.endswith(":free")


def _content_text(content) -> str:
    if isinstance(content, str):
        text = content
    elif isinstance(content, list):  # some providers return content parts
        text = "".join(p.get("text", "") for p in content
                       if isinstance(p, dict))
    else:
        return ""
    # Reasoning models sometimes inline <think>...</think>; never ship it.
    text = re.sub(r"<think>.*?</think>", "", text, flags=re.S | re.I)
    text = re.sub(r"^.*?</think>", "", text, flags=re.S | re.I) \
        if "</think>" in text else text
    return text.strip()


def _openrouter_call(system: str, prompt: str, temperature: float,
                     timeout: float = DRAFT_TIMEOUT_S,
                     max_tokens: int = DRAFT_MAX_TOKENS,
                     model: str = "openrouter/free") -> str:
    if not _is_free_openrouter_model(model):
        raise PermissionError(
            f"Model '{model}' is not a free route. "
            "Dovaria AI runs free routes only."
        )
    key = os.environ.get("OPENROUTER_API_KEY")
    if not key:
        raise RuntimeError("OPENROUTER_API_KEY is not set")
    # Reasoning control (OpenRouter unified param, verified in docs
    # Dec 22, 2026): effort low stops reasoning eating max_tokens and
    # returning empty content finish_reason=length; exclude keeps any
    # reasoning out of the reply. Some providers reject the param with
    # 400: retry once without it rather than losing the model.
    def _post(with_reasoning: bool):
        payload_body = {
            "model": model,
            "messages": [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ],
            "temperature": temperature,
            "max_tokens": max_tokens,
        }
        if with_reasoning:
            payload_body["reasoning"] = {"effort": "low", "exclude": True}
        req = urllib.request.Request(
            OPENROUTER_URL, data=json.dumps(payload_body).encode(),
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {key}"})
        with urllib.request.urlopen(req, timeout=timeout) as resp:
            return json.loads(resp.read())

    try:
        try:
            payload = _post(True)
        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                raise
            log.warning("openrouter model=%s reasoning_param_rejected_400; "
                        "retrying without", model)
            payload = _post(False)
    except urllib.error.HTTPError as exc:
        # Detail goes to logs only; the user sees the honest offline line.
        log.warning("openrouter model=%s http_status=%s", model, exc.code)
        if exc.code in (408, 429) or exc.code >= 500:
            raise TransientRouteError(f"openrouter HTTP {exc.code}",
                                      status=exc.code) from exc
        raise
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        log.warning("openrouter model=%s network_error=%s",
                    model, type(exc).__name__)
        raise TransientRouteError(
            f"openrouter network {type(exc).__name__}") from exc
    except (ValueError, UnicodeDecodeError) as exc:
        log.warning("openrouter model=%s malformed_json", model)
        raise TransientRouteError("openrouter malformed payload") from exc
    if isinstance(payload, dict) and payload.get("error"):
        err = payload["error"] if isinstance(payload["error"], dict) else {}
        code = err.get("code")
        log.warning("openrouter model=%s payload_error_code=%s", model, code)
        if code in (408, 429) or (isinstance(code, int) and code >= 500):
            raise TransientRouteError(f"openrouter error {code}", status=code if isinstance(code,int) else None)
        raise RuntimeError(f"openrouter error {code}")
    try:
        choice = payload["choices"][0]
        content = _content_text(choice["message"].get("content"))
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        log.warning("openrouter model=%s unexpected_payload_shape", model)
        raise TransientRouteError("openrouter unexpected payload") from exc
    if not content:
        # Reasoning models on the free router can burn the token budget
        # thinking and return empty content. Log the shape, retry elsewhere.
        log.warning(
            "openrouter model=%s empty_content served_model=%s "
            "finish_reason=%s",
            model, payload.get("model"), choice.get("finish_reason"))
        raise EmptyReplyError("free route returned an empty answer")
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
    # Fall through the free rotation: each attempt gets a short cap so
    # an empty/stalling model cannot eat the deadline. Only exhausting
    # every model (or the deadline) produces offline. Auth/config
    # errors stop immediately: rotating cannot fix a bad key.
    draft_system = system
    rotation = _ordered_models()
    for idx, or_model in enumerate(rotation):
        budget = remaining()
        if budget <= 2:
            break
        attempts_left = len(rotation) - idx
        attempt_budget = min(ATTEMPT_TIMEOUT_S, timeout, budget)
        if attempts_left > 1:
            # Keep at least ~6s for each later attempt.
            attempt_budget = min(attempt_budget,
                                 max(6.0, budget - 6.0 * (attempts_left - 1)))
        try:
            answer = _openrouter_call(draft_system, prompt, temperature,
                                      attempt_budget, max_tokens,
                                      model=or_model)
            _last_success[or_model] = time.monotonic()
            _cooldown_until.pop(or_model, None)
            return answer, "openrouter"
        except (EmptyReplyError, TransientRouteError) as exc:
            errors.append(f"{or_model}: {type(exc).__name__}")
            # Cooldown across requests: do not hammer a 429 model again
            # on the next message; empty-length models rest briefly too.
            if getattr(exc, "status", None) == 429:
                _cooldown_until[or_model] = (time.monotonic()
                                             + RATE_LIMIT_COOLDOWN_S)
                pause = random.uniform(0.2, 0.6)
                if remaining() > pause + 4:
                    time.sleep(pause)
            elif isinstance(exc, EmptyReplyError):
                _cooldown_until[or_model] = (time.monotonic()
                                             + EMPTY_COOLDOWN_S)
            log.warning("openrouter %s failed (%s); falling through",
                        or_model, type(exc).__name__)
            continue
        except Exception as exc:  # auth/config: rotation cannot help
            errors.append(f"{or_model}: {type(exc).__name__}")
            raise RuntimeError("No free route answered. "
                               + "; ".join(errors)) from exc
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

    # Trim prompt size: reasoning + long context ate max_tokens.
    context = ""
    from .playbooks import playbooks_for
    context += playbooks_for(prompt)[:1500]
    if memory is not None and person_id:
        context += memory.context_block(person_id)[:2000]
    if history:
        lines = [f"{h['role']}: {str(h['text'])[:500]}"
                 for h in history[-6:]]
        context += "Conversation so far:\n" + "\n".join(lines) + "\n\n"
    full_prompt = context + prompt

    started = time.monotonic()
    deadline = started + ANSWER_DEADLINE_S
    try:
        draft_system = SYSTEM_BRAIN if needs_critic(prompt) else SHORT_SYSTEM_BRAIN
        draft, route = _call(model, draft_system, full_prompt, 0.3, transport,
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
