import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] ))

from dovaria_ai import brain
from dovaria_ai.brain import ask_partner, needs_critic


def fake_transport_factory(critique="PASS"):
    calls = []

    def transport(model, system, prompt, temperature):
        calls.append(system[:20])
        if "Review the draft" in system:
            return critique
        if "Rewrite the draft" in system:
            return "Revised clean answer."
        return "Draft answer."

    transport.calls = calls
    return transport


def test_pass_ships_draft():
    r = ask_partner("What is 2+2?", transport=fake_transport_factory("PASS"))
    assert r.text == "Draft answer."
    assert r.revised is False


def test_critic_revises_not_appends():
    t = fake_transport_factory("1) Unsupported claim about pricing.")
    r = ask_partner("Best price?", transport=t)
    assert r.text == "Revised clean answer."
    assert "Self-check" not in r.text
    assert r.revised is True


def test_gate_refuses_before_model():
    t = fake_transport_factory()
    r = ask_partner("Submit my application for me", transport=t)
    assert r.route == "gate"
    assert r.refused_action is not None
    assert t.calls == []


def test_paid_model_refused():
    r = ask_partner("Hello", model="gpt-5-paid", transport=fake_transport_factory())
    # transport bypasses network but allowlist check runs first in _call;
    # ask_partner catches PermissionError and answers offline, never paid.
    assert r.route == "offline"
    assert "allowlist" in r.text


def test_ordinary_chat_single_call():
    # Speed fix Dec 22, 2026: no critic stack on ordinary chat.
    t = fake_transport_factory("1) Unsupported claim.")
    r = ask_partner("Introduce yourself in one sentence.", transport=t)
    assert r.text == "Draft answer."
    assert len(t.calls) == 1


def test_introduce_first_job_is_ordinary_chat():
    # Dec 22, 2026 hang: "job" triggered critic and calls stacked past 90s.
    prompt = "Introduce yourself in one sentence and name your first job."
    assert needs_critic(prompt) is False
    t = fake_transport_factory("1) Unsupported claim.")
    r = ask_partner(prompt, transport=t)
    assert r.text == "Draft answer."
    assert len(t.calls) == 1


def test_critic_triggers_narrow():
    assert needs_critic("Am I eligible for this visa?") is True
    assert needs_critic("How much does it cost?") is True
    assert needs_critic("What is the best job for me?") is False
    assert needs_critic("Hello, who are you?") is False


def test_slow_draft_ships_without_critic():
    # Draft eats the deadline: critic must not stack on top.
    import dovaria_ai.brain as brain
    real_monotonic = brain.time.monotonic
    clock = {"t": 1000.0}
    brain.time.monotonic = lambda: clock["t"]
    try:
        def transport(model, system, prompt, temperature):
            clock["t"] += 35  # draft consumed 35s of the 40s deadline
            return "Draft answer."
        r = ask_partner("Am I eligible for this visa?", transport=transport)
        assert r.text == "Draft answer."
        assert r.revised is False
    finally:
        brain.time.monotonic = real_monotonic


def test_stakes_prompt_gets_critic():
    t = fake_transport_factory("PASS")
    r = ask_partner("Am I eligible for this visa and what does it cost?",
                    transport=t)
    assert r.text == "Draft answer."
    assert len(t.calls) == 2  # draft + critic, PASS so no revise


def _patch_openrouter(monkeypatch, outcomes):
    import dovaria_ai.brain as brain
    calls = []

    def fake(system, prompt, temperature, timeout, max_tokens,
             model="openrouter/free", budget=None):
        calls.append({"system": system, "model": model, "timeout": timeout})
        outcome = outcomes[sum(1 for c in calls
                                if not c["model"].startswith(
                                    ("pollinations:", "groq:", "kilo:", "ovh:"))) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    brain._cooldown_until.clear(); brain._last_success.clear(); brain._or_cooldown_until = 0.0
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.delenv("GROQ_API_KEY", raising=False)
    monkeypatch.setattr(brain, "_openrouter_call", fake)
    # Fallback off by default in OR tests: no real network.
    def fake_compat(url, model, system, prompt, temperature, timeout,
                    max_tokens, key=None, label="compat"):
        calls.append({"system": system, "model": label + ":" + model,
                      "timeout": timeout})
        raise brain.TransientRouteError(label + " down")
    monkeypatch.setattr(brain, "_compat_call", fake_compat)
    return calls


def test_empty_reply_retries_once_on_free_model(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(
        monkeypatch,
        [brain.EmptyReplyError("empty"), "I am Dovaria AI."])
    r = ask_partner(
        "Introduce yourself in one sentence and name your first job.")
    # Conserve quota: ONE OpenRouter attempt ordinary, then fallback.
    assert r.route == "offline"
    assert len([c for c in calls if c["model"] in brain.OPENROUTER_MODELS]) == 1
    assert any(c["model"].startswith("pollinations:") for c in calls)
    # Ordinary chat uses the short system prompt, not the full charter.
    assert calls[0]["system"] == brain.SHORT_SYSTEM_BRAIN
    assert calls[1]["system"] == brain.SHORT_SYSTEM_BRAIN
    # First attempt is capped so the retry fits the overall deadline.
    assert calls[0]["timeout"] < brain.ANSWER_DEADLINE_S


def test_429_stops_openrouter_no_rotation(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(
        monkeypatch,
        [brain.TransientRouteError("HTTP 429", status=429), "Hello."])
    r = ask_partner("Say hello.")
    # 429 is account cap: never try another OR model.
    assert len([c for c in calls if c["model"] in brain.OPENROUTER_MODELS]) == 1
    assert r.route == "offline"


def test_auth_error_does_not_retry(monkeypatch):
    import urllib.error
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(
        monkeypatch,
        [urllib.error.HTTPError("url", 401, "unauthorized", None, None)])
    r = ask_partner("Say hello.")
    assert r.route == "offline"
    assert len([c for c in calls if c["model"] in brain.OPENROUTER_MODELS]) == 1


def test_paid_openrouter_model_refused():
    import dovaria_ai.brain as brain
    import pytest
    with pytest.raises(PermissionError):
        brain._openrouter_call("s", "p", 0.3, model="openai/gpt-5")


def test_history_carried():
    t = fake_transport_factory()
    r1 = ask_partner("My name is Tboy", transport=t)
    r2 = ask_partner("What is my name?", history=r1.history, transport=t)
    assert len(r2.history) == 4
    assert r2.history[0]["text"] == "My name is Tboy"


def test_stakes_max_one_openrouter_attempt(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(monkeypatch, [
        brain.EmptyReplyError("empty"), "Draft answer.", "PASS"])
    r = ask_partner("Am I eligible for this visa and what does it cost?")
    # keyless40: ONE OpenRouter attempt even for stakes; fallbacks
    # fail in this patch, so offline, never a second OR burn.
    assert r.route == "offline"
    assert len([c for c in calls if c["model"] in brain.OPENROUTER_MODELS]) == 1


def test_offline_only_after_rotation_exhausted(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(
        monkeypatch,
        [brain.EmptyReplyError("empty")] * len(brain.OPENROUTER_MODELS))
    r = ask_partner("Say hello.")
    assert r.route == "offline"
    assert len([c for c in calls if c["model"] in brain.OPENROUTER_MODELS]) == 1
    assert len(calls) <= brain.MAX_ATTEMPTS_ORDINARY == 9


def test_think_blocks_stripped():
    import dovaria_ai.brain as brain
    assert brain._content_text("<think>secret plan</think>Hello.") == "Hello."
    assert brain._content_text("plain") == "plain"


def test_429_model_cooled_down_next_request(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(monkeypatch, [
        brain.TransientRouteError("429", status=429), "Second."])
    assert ask_partner("Say hello.").route == "offline"
    # Account-level 429: OpenRouter skipped on the next request too
    # (30 min cooldown), keyless fallbacks carry it or it stays
    # offline honestly. No second counted OR burn.
    assert ask_partner("Say hello again.").route == "offline"
    or_calls = [c for c in calls if c["model"] in brain.OPENROUTER_MODELS]
    assert len(or_calls) == 1
    brain._cooldown_until.clear(); brain._last_success.clear()
    brain._or_cooldown_until = 0.0; brain._or_cooldown_until = 0.0


def test_reasoning_param_sent_400_no_retry(monkeypatch):
    import io, json, urllib.error
    import dovaria_ai.brain as brain
    bodies = []
    def fake_urlopen(req, timeout=None):
        bodies.append(json.loads(req.data))
        raise urllib.error.HTTPError("u", 400, "bad param", None, None)
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setattr(brain.urllib.request, "urlopen", fake_urlopen)
    try:
        brain._openrouter_call("s", "p", 0.3, model="particle-ai/particle-1:free")
        assert False
    except brain.TransientRouteError:
        pass
    assert len(bodies) == 1  # no counted retry burned
    assert bodies[0]["reasoning"] == {"effort": "low", "exclude": True}


def test_pollinations_fallback_after_or_429(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(monkeypatch, [
        brain.TransientRouteError("429", status=429)])
    def fake_compat(url, model, system, prompt, temperature, timeout,
                    max_tokens, key=None, label="compat"):
        assert url == brain.POLLINATIONS_URL and model == "openai-fast"
        assert key is None
        return "<think>plan</think>Hello from fallback."
    def fake2(url, model, system, prompt, temperature, timeout,
              max_tokens, key=None, label="compat"):
        if label != "pollinations":
            raise brain.TransientRouteError(label + " down")
        return "Hello from fallback."
    monkeypatch.setattr(brain, "_compat_call", fake2)
    r = ask_partner("Say hello.")
    assert r.text == "Hello from fallback."
    assert r.route == "pollinations"


def test_groq_before_pollinations_when_keyed(monkeypatch):
    import dovaria_ai.brain as brain
    _patch_openrouter(monkeypatch, [
        brain.TransientRouteError("429", status=429)])
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real")
    seen = []
    def fake_compat(url, model, system, prompt, temperature, timeout,
                    max_tokens, key=None, label="compat"):
        seen.append(label)
        return "Groq answer."
    monkeypatch.setattr(brain, "_compat_call", fake_compat)
    r = ask_partner("Say hello.")
    assert r.route == "groq" and seen == ["groq"]


def test_compat_parse_and_think_strip(monkeypatch):
    import io, json
    import dovaria_ai.brain as brain
    payload = {"choices": [{"message": {
        "content": "<think>x</think>Clean."}}]}
    monkeypatch.setattr(brain.urllib.request, "urlopen",
                        lambda req, timeout=None: io.BytesIO(
                            json.dumps(payload).encode()))
    out = brain._compat_call(brain.POLLINATIONS_URL, "openai-fast",
                             "s", "p", 0.3, 5, 100, label="pollinations")
    assert out == "Clean."


def test_slow_transport_abandoned_at_deadline():
    # Blocking call that ignores socket timeout: thread abandonment must
    # still return honest offline inside the overall deadline.
    import time as _time
    def transport(model, system, prompt, temperature):
        _time.sleep(3)
        return "Too late."
    started = _time.monotonic()
    r = ask_partner("Say hello.", transport=transport, deadline_s=1.0)
    elapsed = _time.monotonic() - started
    assert r.route == "offline"
    assert elapsed < 2.0


def test_attempt_cap_across_draft_critic_revise(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(monkeypatch, [
        brain.EmptyReplyError("e"), "Draft answer."])
    r = ask_partner("Am I eligible for this visa and what does it cost?")
    assert r.route == "offline"
    assert len(calls) <= brain.MAX_ATTEMPTS_STAKES == 9
    assert len([c for c in calls if c["model"] in brain.OPENROUTER_MODELS]) <= 1


def test_budget_claim_math():
    import dovaria_ai.brain as brain
    b = brain._Budget(40, 4)
    assert b.claim("m1") == 9
    assert b.claim("m2", cap=20) == 20
    b.used = 4
    assert b.claim("m5") is None
    b2 = brain._Budget(40, 4)
    b2.deadline = b2.started + 2  # remaining < 3: stop
    assert b2.claim("late") is None


def test_kilo_keyless_before_ovh_and_pollinations(monkeypatch):
    import dovaria_ai.brain as brain
    _patch_openrouter(monkeypatch, [
        brain.TransientRouteError("429", status=429)])
    seen = []
    def fake_compat(url, model, system, prompt, temperature, timeout,
                    max_tokens, key=None, label="compat"):
        seen.append((label, url, model, key, timeout))
        if label == "kilo":
            return "Kilo answer."
        raise brain.TransientRouteError(label + " down")
    monkeypatch.setattr(brain, "_compat_call", fake_compat)
    r = ask_partner("Say hello.")
    assert r.route == "kilo" and r.text == "Kilo answer."
    assert seen[0][0] == "kilo" and seen[0][1] == brain.KILO_URL
    assert seen[0][2] in brain.KILO_MODELS
    assert seen[0][3] is None  # NO key sent to Kilo
    assert seen[0][4] <= 14


def test_fallback_order_groq_kilo_ovh_pollinations(monkeypatch):
    import dovaria_ai.brain as brain
    _patch_openrouter(monkeypatch, [
        brain.TransientRouteError("429", status=429)])
    monkeypatch.setenv("GROQ_API_KEY", "test-key-not-real")
    seen = []
    def fake_compat(url, model, system, prompt, temperature, timeout,
                    max_tokens, key=None, label="compat"):
        seen.append(label)
        assert timeout <= 14
        if label == "pollinations":
            return "Last resort."
        raise brain.TransientRouteError(label + " down")
    monkeypatch.setattr(brain, "_compat_call", fake_compat)
    r = ask_partner("Say hello.")
    # Race waves: groq first (keyed), then kilo+ovh waves with
    # pollinations joining wave 2; order inside a wave is parallel.
    assert seen[0] == "groq"
    assert "kilo" in seen and "ovh" in seen and "pollinations" in seen
    assert r.route == "pollinations"


def test_ovh_anonymous_rotates_model(monkeypatch):
    import dovaria_ai.brain as brain
    _patch_openrouter(monkeypatch, [
        brain.TransientRouteError("429", status=429)] * 2)
    seen = []
    def fake_compat(url, model, system, prompt, temperature, timeout,
                    max_tokens, key=None, label="compat"):
        if label == "ovh":
            seen.append((url, model, key))
            return "OVH answer."
        raise brain.TransientRouteError(label + " down")
    monkeypatch.setattr(brain, "_compat_call", fake_compat)
    assert ask_partner("Say hello.").route == "ovh"
    assert ask_partner("Say hello again.").route == "ovh"
    assert seen[0][0] == brain.OVH_URL and seen[0][2] is None
    assert seen[0][1] in brain.OVH_MODELS
    assert seen[1][1] != seen[0][1]  # rotated per request


def test_local_greeting_and_name_no_model():
    from dovaria_ai.agent import DovariaAI
    from dovaria_ai.memory_store import MemoryStore
    from dovaria_ai.tasks import TaskStore
    import tempfile, os
    d = tempfile.mkdtemp()
    a = DovariaAI(memory=MemoryStore(os.path.join(d, "m.db")),
                  tasks=TaskStore(os.path.join(d, "t.db")))
    greet = a.talk("p1", "hello")["reply"]
    assert "Hey" in greet and "ready to help" not in greet.lower()
    r = a.talk("p1", "I'm dammy")
    assert "Dammy" in r["reply"] and r["route"] == "tool"


def test_humanize_strips_stock_assistant_phrases():
    assert brain.humanize(
        "Great question! I'm ready to help you with whatever you need "
        "today. The tower is quiet. Let me know if you need anything else."
    ) == "The tower is quiet."
    assert brain.humanize("Certainly! Lagos traffic is a sport.") == \
        "Lagos traffic is a sport."
    assert brain.humanize("Honest answer stays.") == "Honest answer stays."


def test_personality_in_prompts():
    for prompt in (brain.SYSTEM_BRAIN, brain.SHORT_SYSTEM_BRAIN):
        low = prompt.lower()
        for marker in ("curious", "playful", "opinion", "light talk",
                       "follow-up", "one thing at a time", "ready to help"):
            assert marker in low, marker
