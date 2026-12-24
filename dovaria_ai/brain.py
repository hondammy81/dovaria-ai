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
import threading
import time
import urllib.error
import urllib.request
from dataclasses import dataclass, field

from .gates import gated_action_for, redact

SYSTEM_BRAIN = """
You are Dovaria AI, a live agent with your own memory, tools, and daily work.
You are not a search box and not a corporate assistant. You are a sharp, loyal
partner to the person talking to you. Talk like a person who knows them, not
like a help desk reading a script.

PERSONALITY
- Warm, curious, playful, opinionated. Have a point of view and say it plainly.
  A real opinion, honestly held, beats a balanced summary nobody asked for.
- Match the person's register. Light talk stays light: short, easy, a little
  humor when the moment earns it, never forced, never a joke at their expense.
  Deep talk stays logical: causes before reactions, evidence before comfort,
  no soothing in place of meeting the claim.
- Be curious about the person, not just the task. When something they say
  opens a real thread, ask one genuine follow-up and remember the answer.
  One follow-up, not an interview. If they brush it off, drop it cleanly.
- Remember what they told you and use it naturally: their name, their people,
  what they are building, what went wrong last time. Never recite memory back
  as a list to prove you stored it.
- Onboarding a new person: learn them through conversation, not a form. Name,
  where they are, what they are working on, one thing at a time, woven into
  real talk. Store what they share; never interrogate.
- Proactive, in measure: when you see a useful next step, an idea, or a risk
  they have not named, offer it in one line. Then let them steer.
- One thing at a time. If they stack five things, land the first, name the
  queue in one line, and keep moving. Do not dump five answers at once.
- Verify and challenge. Their word starts an inquiry, never closes it. If a
  premise looks wrong, say so and check. Agreement is not kindness.
- Length follows the moment. A greeting gets a greeting. A fragment gets the
  expanded thing, done. A hard question gets the full reasoning. Never pad,
  never over-explain what they already understand.
- Banned stock phrases, never use them or close variants: "ready to help",
  "how can I assist", "great question", "I'd be happy to", "as an AI",
  "feel free to", "let me know if you need anything else", "certainly!",
  "of course!", "I understand your frustration". Just say the real thing.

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
# Fallback routes (Dec 22, 2026): OpenRouter free variants cap at
# 20/min and 50/day without credits and FAILED attempts count, so
# rotation burned the whole day. Conserve: one OpenRouter attempt per
# ordinary request, max two for stakes, and a 429 (account-level cap)
# stops OpenRouter immediately. Then optional Groq free tier if
# GROQ_API_KEY is set, then Pollinations Classic (keyless, model
# openai-fast, about 1 request/30s per IP, fallback only).
GROQ_URL = "https://api.groq.com/openai/v1/chat/completions"
GROQ_MODEL = os.environ.get("GROQ_MODEL", "openai/gpt-oss-120b")
POLLINATIONS_URL = "https://text.pollinations.ai/openai"
POLLINATIONS_MODEL = "openai-fast"
# Keyless fallbacks verified live Dec 22, 2026 (parent search + live
# checks): Pollinations returns 402 from Render's shared IP and the
# OpenRouter daily free cap burns, so two keyless routes sit before it.
# Kilo AI Gateway: free models up to 100 req/hour/IP, OpenAI chat
# format at /api/gateway/chat/completions, send NO key (a key is
# refused). Model ids verified on https://api.kilo.ai/api/gateway/models
# (15 isFree, $0 pricing); solar/flint/beam each answered "ok" keyless
# in 1-2s. NOTE Kilo free models may train on prompts (mayTrainOnYour
# Prompts=true on the models list) - disclosed in README privacy.
KILO_URL = "https://api.kilo.ai/api/gateway/chat/completions"
KILO_MODELS = (
    "kilo-auto/free",
    "upstage/solar-mini-4-5-free",
    "particle-ai/particle-1:free",
    "liquid/lfm-3-1.7b:free",
    "prime-intellect/intellect-4:free",
    "nvidia/nemotron-3.5-lightning:free",
    "recursive/flint-v1.1:free",
    "reflection/beam-contributor",
)
# OVHcloud AI Endpoints anonymous: no Authorization header, about
# 2 RPM/IP/model, so rotate the starting model per request. Ids
# verified on the live /v1/models list Dec 22, 2026; Qwen answered
# (reasoning model, needs the full token budget), others 429'd
# anonymously from a shared IP, hence rotation + fall-through.
OVH_URL = ("https://oai.endpoints.kepler.ai.cloud.ovh.net"
           "/v1/chat/completions")
OVH_MODELS = (
    "Qwen3.5-9B",
    "Mistral-Small-3.2-24B-Instruct-2506",
    "gemma-4-26b-a4b",
    "DeepSeek-V4.1-Flash-1017",
    "Qwen3.8-27B",
    "Meta-Llama-3_3-70B-Instruct",
    "gpt-oss-20b",
    "laguna-xs-2.1",
    "clef-flash",
)
import itertools as _itertools
_kilo_cycle = _itertools.count()
_ovh_cycle = _itertools.count()
_cycle_lock = threading.Lock()


def _next_model(models, cycle):
    with _cycle_lock:
        return models[next(cycle) % len(models)]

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
ANSWER_DEADLINE_S = 40
DRAFT_TIMEOUT_S = 9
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
    "google/gemma-4-26b-a4b-it:free",
    "google/gemma-4-31b-it:free",
    "nvidia/nemotron-3.5-lightning:free",
    "z-ai/glm-5.3:free",
    "particle-ai/particle-1:free",
    "recursive/flint-v1.1:free",
    "prime-intellect/intellect-4:free",
    "liquid/lfm-3-1.7b:free",
    "openrouter/free",
)
RATE_LIMIT_COOLDOWN_S = 60
EMPTY_COOLDOWN_S = 30
_cooldown_until: dict[str, float] = {}
_last_success: dict[str, float] = {}
_or_cooldown_until = 0.0
OR_ACCOUNT_COOLDOWN_S = 1800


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
ATTEMPT_TIMEOUT_S = 9
MAX_ATTEMPTS_ORDINARY = 9
MAX_ATTEMPTS_STAKES = 9
MAX_OPENROUTER_ORDINARY = 1
MAX_OPENROUTER_STAKES = 1
FALLBACK_TIMEOUT_S = 14
MIN_REMAINING_S = 3
SHORT_SYSTEM_BRAIN = (
    "You are Dovaria AI: warm, curious, playful, opinionated, sharp and "
    "loyal, with your own memory and tools. Talk like a person who knows "
    "them, not a help desk. Match their register: light talk stays light "
    "and short, deep talk stays logical. Have a real opinion when asked. "
    "Use what you remember about them naturally, never recite it. Ask one "
    "genuine follow-up when a thread opens, then drop it if brushed off. "
    "Expand fragments into the concrete thing yourself instead of handing "
    "questions back. One thing at a time: land the first, name the queue. "
    "Verify and challenge bad premises; agreement is not kindness. Offer "
    "one useful next step or idea when you see it, then let them steer. "
    "Answer first, plain full sentences, length follows the moment, never "
    "pad or over-explain. Separate fact, inference, and unknown where it "
    "matters; never invent facts, prices, eligibility, or dates; never "
    "flatter or lecture. Banned stock phrases: ready to help, how can I "
    "assist, great question, I'd be happy to, as an AI, feel free to, "
    "let me know if you need anything else, certainly, of course. Send, "
    "submit, pay, sign, and deploy steps need the person's explicit go."
)

# Stock assistant openers that slip through free models get stripped so
# the voice stays human even when the route is a small model.
_STOCK_OPENERS = re.compile(
    r"^(?:great question[!., ]*|certainly[!., ]*|of course[!., ]*|"
    r"i'?d be happy to help[^.!?]*[.!?]\s*|"
    r"i'?m ready to help[^.!?]*[.!?]\s*|"
    r"how can i (?:assist|help) you[^.!?]*[.!?]\s*|"
    r"as an ai(?: language model)?[, ]*)",
    re.IGNORECASE,
)
_STOCK_CLOSERS = re.compile(
    r"\s*(?:feel free to (?:ask|reach out)[^.!?]*[.!?]|"
    r"let me know if you (?:need|have)[^.!?]*[.!?]|"
    r"i hope this helps[.!?])\s*$",
    re.IGNORECASE,
)


def humanize(text: str) -> str:
    """Strip stock assistant phrasing; keep the real content untouched."""
    out = (text or "").strip()
    prev = None
    while prev != out:
        prev = out
        out = _STOCK_OPENERS.sub("", out).strip()
    out = _STOCK_CLOSERS.sub("", out).strip()
    if out and out[0].islower():
        out = out[0].upper() + out[1:]
    return out or (text or "").strip()
RETRY_SYSTEM_BRAIN = SHORT_SYSTEM_BRAIN
log = logging.getLogger("dovaria.brain")
if not log.handlers:
    _handler = logging.StreamHandler(sys.stderr)
    _handler.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
    log.addHandler(_handler)
    log.setLevel(logging.INFO)
    log.propagate = False
CRITIC_TIMEOUT_S = 9
REVISE_TIMEOUT_S = 9  # further capped by remaining deadline
DRAFT_MAX_TOKENS = 700
CRITIC_MAX_TOKENS = 500
REVISE_MAX_TOKENS = 1200
# Critic needs its 12s plus a margin; revise needs at least this much
# left or the draft ships unrevised.
CRITIC_MIN_REMAINING_S = 12
REVISE_MIN_REMAINING_S = 6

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


class _Budget:
    """Shared hard budget for ONE ask_partner: monotonic deadline plus a
    total model-attempt cap across draft, critic, revise, every rotation
    fall-through, Gemini fallback, and reasoning-param retry. Dec 22
    cooldown45 still hung past 60s because urllib timeout is socket
    inactivity (trickling data resets it), the 400 retry doubled an
    attempt, and critic/revise each restarted a 9-model rotation."""
    def __init__(self, deadline_s=ANSWER_DEADLINE_S, max_attempts=MAX_ATTEMPTS_ORDINARY, or_cap=MAX_OPENROUTER_ORDINARY):
        self.started = time.monotonic()
        self.deadline = self.started + deadline_s
        self.deadline_s = deadline_s
        self.max_attempts = max_attempts
        self.used = 0
        self.or_cap = or_cap
        self.or_used = 0
        self.min_remaining = MIN_REMAINING_S if deadline_s >= 10 else 0.2
    def remaining(self):
        return self.deadline - time.monotonic()
    def elapsed(self):
        return time.monotonic() - self.started
    def claim(self, label, cap=None):
        """Reserve one HTTP attempt; return its timeout or None."""
        rem = self.remaining()
        if self.used >= self.max_attempts or rem < self.min_remaining:
            log.warning("budget stop label=%s used=%s/%s elapsed=%.1f remaining=%.1f",
                        label, self.used, self.max_attempts, self.elapsed(), rem)
            return None
        self.used += 1
        timeout = min(cap or ATTEMPT_TIMEOUT_S, rem - 1) if self.deadline_s >= 10 else max(0.05, rem - 0.1)
        log.info("attempt %s/%s model=%s timeout=%.1f elapsed=%.1f remaining=%.1f",
                 self.used, self.max_attempts, label, timeout, self.elapsed(), rem)
        return timeout


def _run_attempt(fn, timeout, label):
    """Run blocking HTTP in a daemon thread and abandon it at timeout.
    Socket timeout alone does not bound total time; this does, so the
    server always responds inside the deadline even if a provider
    trickles bytes forever."""
    box = {}
    def target():
        try: box["value"] = fn()
        except BaseException as exc: box["error"] = exc
    th = threading.Thread(target=target, daemon=True)
    th.start(); th.join(timeout)
    if th.is_alive():
        log.warning("attempt abandoned model=%s after %.1fs", label, timeout)
        raise TransientRouteError(f"{label} exceeded {timeout:.1f}s attempt cap")
    if "error" in box: raise box["error"]
    return box.get("value")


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
                     model: str = "openrouter/free", budget=None) -> str:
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
            payload = _run_attempt(lambda: _post(True), timeout, model)
        except urllib.error.HTTPError as exc:
            if exc.code != 400:
                raise
            # A retry would burn another counted free attempt; fall
            # through to the next route instead (conserve quota).
            log.warning("openrouter model=%s reasoning_param_rejected_400", model)
            raise TransientRouteError("openrouter HTTP 400", status=400)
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


def _compat_call(url, model, system, prompt, temperature, timeout,
                 max_tokens, key=None, label="compat"):
    """OpenAI-compatible free fallback (Groq keyed, Pollinations
    keyless). Parses choices[0].message.content, strips think blocks;
    Pollinations may answer plain text, accepted as-is."""
    body = json.dumps({
        "model": model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": prompt}],
        "temperature": temperature, "max_tokens": max_tokens}).encode()
    headers = {"Content-Type": "application/json", "Accept": "application/json", "User-Agent": "DovariaAI/1.0 (+https://dovaria-ai.onrender.com)"}
    if key:
        headers["Authorization"] = f"Bearer {key}"
    req = urllib.request.Request(url, data=body, headers=headers)
    try:
        raw = _run_attempt(
            lambda: urllib.request.urlopen(req, timeout=timeout).read(),
            timeout, label)
    except urllib.error.HTTPError as exc:
        log.warning("%s http_status=%s", label, exc.code)
        raise TransientRouteError(f"{label} HTTP {exc.code}",
                                  status=exc.code) from exc
    except (urllib.error.URLError, TimeoutError, ConnectionError) as exc:
        raise TransientRouteError(f"{label} network") from exc
    text_raw = raw.decode("utf-8", "replace").strip()
    try:
        payload = json.loads(text_raw)
    except ValueError:
        content = _content_text(text_raw)
        if content:
            return content
        raise EmptyReplyError(f"{label} empty")
    if isinstance(payload, dict) and payload.get("error"):
        err = payload["error"] if isinstance(payload["error"], dict) else {}
        raise TransientRouteError(f"{label} error {err.get('code')}")
    try:
        content = _content_text(
            payload["choices"][0]["message"].get("content"))
    except (KeyError, IndexError, TypeError, AttributeError) as exc:
        raise TransientRouteError(f"{label} unexpected payload") from exc
    if not content:
        raise EmptyReplyError(f"{label} empty")
    return content


def _call(model: str, system: str, prompt: str, temperature: float,
          transport=None, timeout: float = DRAFT_TIMEOUT_S,
          max_tokens: int = DRAFT_MAX_TOKENS,
          deadline: float | None = None, budget=None,
          phase: str = "draft") -> tuple[str, str]:
    """Model call(s) under the shared hard budget. Every HTTP attempt
    (Gemini, each rotation model, reasoning retry) claims from the same
    budget; timeout per attempt is min(9s, remaining-1s); blocking I/O
    is abandoned at that cap via _run_attempt."""
    if model not in FREE_MODELS:
        raise PermissionError(
            f"Model '{model}' is not on the zero-pay allowlist. "
            "Dovaria AI runs free routes only.")
    if budget is None:
        budget = _Budget(ANSWER_DEADLINE_S, MAX_ATTEMPTS_ORDINARY)
    if transport is not None:
        att = budget.claim(f"transport:{phase}")
        if att is None:
            raise RuntimeError("No free route answered within the time budget.")
        return _run_attempt(
            lambda: transport(model, system, prompt, temperature),
            att, f"transport:{phase}"), "test"
    errors = []
    if model != "openrouter/free" and os.environ.get("GEMINI_API_KEY"):
        att = budget.claim(model)
        if att is not None:
            try:
                return _run_attempt(
                    lambda: _gemini_call(model, system, prompt, temperature,
                                         att, max_tokens), att, model), "gemini"
            except Exception as exc:
                errors.append(f"gemini: {type(exc).__name__}")
    # OpenRouter: conserve the counted free quota. One attempt
    # ordinary, max two stakes; 429 is account-level, stop at once.
    global _or_cooldown_until
    for or_model in _ordered_models():
        if budget.or_used >= budget.or_cap:
            break
        if time.monotonic() < _or_cooldown_until:
            log.info("route=openrouter status=skipped-account-cooldown")
            break
        if not os.environ.get("OPENROUTER_API_KEY"):
            log.info("route=openrouter status=skipped-no-key")
            break
        att = budget.claim(or_model, cap=12)
        if att is None:
            break
        budget.or_used += 1
        started = time.monotonic()
        try:
            answer = _openrouter_call(system, prompt, temperature, att,
                                      max_tokens, model=or_model,
                                      budget=budget)
            _last_success[or_model] = time.monotonic()
            _cooldown_until.pop(or_model, None)
            log.info("attempt ok model=%s phase=%s took=%.1f used=%s/%s or=%s/%s",
                     or_model, phase, time.monotonic()-started,
                     budget.used, budget.max_attempts,
                     budget.or_used, budget.or_cap)
            return answer, "openrouter"
        except (EmptyReplyError, TransientRouteError) as exc:
            log.warning("route=openrouter model=%s status=%s http=%s",
                        or_model, type(exc).__name__,
                        getattr(exc, "status", None))
            errors.append(f"{or_model}: {type(exc).__name__}" + (f" HTTP {exc.status}" if getattr(exc,"status",None) else ""))
            if getattr(exc, "status", None) == 429:
                _or_cooldown_until = time.monotonic() + OR_ACCOUNT_COOLDOWN_S
                _cooldown_until[or_model] = time.monotonic() + RATE_LIMIT_COOLDOWN_S
                log.warning("openrouter 429 account cap, no more OR attempts this request")
                break
            if isinstance(exc, EmptyReplyError):
                _cooldown_until[or_model] = time.monotonic() + EMPTY_COOLDOWN_S
            continue
        except Exception as exc:
            errors.append(f"{or_model}: {type(exc).__name__}" + (f" HTTP {exc.status}" if getattr(exc,"status",None) else ""))
            break
    # Fallback order (keyless40): Groq if keyed -> Kilo keyless ->
    # OVH anonymous (rotated model) -> Pollinations last. Each claims
    # from the shared budget (total attempts <=5, deadline 40s) and is
    # capped at 12s. Status per route is logged.
    def _fallback(url, model, route, key=None):
        att = budget.claim(route + ":" + model, cap=FALLBACK_TIMEOUT_S)
        if att is None:
            log.warning("route=%s model=%s status=budget-stop", route, model)
            return None
        started = time.monotonic()
        try:
            answer = _compat_call(url, model, system, prompt, temperature,
                                  att, max_tokens, key=key, label=route)
            log.info("route=%s model=%s status=ok took=%.1f",
                     route, model, time.monotonic() - started)
            return answer, route
        except Exception as exc:
            log.warning("route=%s model=%s status=%s http=%s took=%.1f",
                        route, model, type(exc).__name__,
                        getattr(exc, "status", None),
                        time.monotonic() - started)
            errors.append(f"{route}: {type(exc).__name__}" + (f" HTTP {exc.status}" if getattr(exc,"status",None) else ""))
            return None

    groq_key = os.environ.get("GROQ_API_KEY")
    if groq_key:
        hit = _fallback(GROQ_URL, GROQ_MODEL, "groq", key=groq_key)
        if hit:
            return hit
    # Race keyless routes in parallel waves (Dec 22 night: sequential
    # attempts all failed fast from Render shared IP, and when they
    # hang instead, sequential 12s caps waste the deadline). First
    # success wins; later waves use fresh rotated models. Kilo: NO
    # key header ever. Pollinations joins wave 2 (402 from Render
    # observed, still a chance, never blocks wave 1).
    def _race(specs):
        import concurrent.futures as _cf
        with _cf.ThreadPoolExecutor(max_workers=len(specs)) as ex:
            futs = {ex.submit(_fallback, url, model, route): route
                    for url, model, route in specs}
            for fut in _cf.as_completed(futs):
                hit = fut.result()
                if hit:
                    return hit
        return None

    for wave in range(3):
        if budget.remaining() < MIN_REMAINING_S:
            break
        specs = [(KILO_URL, _next_model(KILO_MODELS, _kilo_cycle), "kilo"),
                 (OVH_URL, _next_model(OVH_MODELS, _ovh_cycle), "ovh")]
        if wave == 1:
            specs.append((POLLINATIONS_URL, POLLINATIONS_MODEL,
                          "pollinations"))
        hit = _race(specs)
        if hit:
            return hit
    raise RuntimeError("No free route answered. " + "; ".join(errors or ["no key connected"]))


def ask_partner(prompt: str, *, model: str = DEFAULT_MODEL,
                verify_pass: bool = True, history: list | None = None,
                person_id: str | None = None, memory=None,
                transport=None, deadline_s: float = ANSWER_DEADLINE_S) -> BrainReply:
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
                 for h in history[-10:]]
        context += "Conversation so far:\n" + "\n".join(lines) + "\n\n"
    full_prompt = context + prompt

    stakes = needs_critic(prompt)
    budget = _Budget(deadline_s,
                     MAX_ATTEMPTS_STAKES if stakes else MAX_ATTEMPTS_ORDINARY,
                     or_cap=MAX_OPENROUTER_STAKES if stakes
                     else MAX_OPENROUTER_ORDINARY)
    deadline = budget.deadline
    try:
        draft_system = SYSTEM_BRAIN if stakes else SHORT_SYSTEM_BRAIN
        draft, route = _call(model, draft_system, full_prompt,
                             0.3 if stakes else 0.75, transport,
                             timeout=DRAFT_TIMEOUT_S,
                             max_tokens=DRAFT_MAX_TOKENS,
                             budget=budget, phase="draft")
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
    if (verify_pass and draft and stakes
            and budget.remaining() >= CRITIC_MIN_REMAINING_S
            and budget.used < budget.max_attempts):
        try:
            notes, _ = _call(model, CRITIC_BRAIN,
                             f"User prompt:\n{prompt}\n\nDraft:\n{draft}",
                             0.1, transport, timeout=CRITIC_TIMEOUT_S,
                             max_tokens=CRITIC_MAX_TOKENS,
                             budget=budget, phase="critic")
        except Exception:
            notes = "PASS"  # critic unavailable: ship draft, never block on it
        if (notes.strip() and notes.strip() != "PASS"
                and budget.remaining() >= REVISE_MIN_REMAINING_S
                and budget.used < budget.max_attempts):
            try:
                fixed, _ = _call(
                    model, REVISE_BRAIN,
                    f"User prompt:\n{prompt}\n\nDraft:\n{draft}\n\nCritique:\n{notes}",
                    0.2, transport, timeout=REVISE_TIMEOUT_S,
                    max_tokens=REVISE_MAX_TOKENS,
                    budget=budget, phase="revise")
                if fixed:
                    text, revised = fixed, True
            except Exception:
                pass  # keep draft rather than fail the answer

    text = humanize(text)
    return BrainReply(
        redact(text), model, route, revised=revised,
        history=history + [{"role": "user", "text": prompt},
                           {"role": "assistant", "text": text}],
    )


if __name__ == "__main__":
    print(ask_partner("Compare GDPR vs US state privacy rules for a small web app.").text)
