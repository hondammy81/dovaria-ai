import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] ))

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
        outcome = outcomes[len(calls) - 1]
        if isinstance(outcome, Exception):
            raise outcome
        return outcome

    brain._cooldown_until.clear(); brain._last_success.clear()
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(brain, "_openrouter_call", fake)
    return calls


def test_empty_reply_retries_once_on_free_model(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(
        monkeypatch,
        [brain.EmptyReplyError("empty"), "I am Dovaria AI."])
    r = ask_partner(
        "Introduce yourself in one sentence and name your first job.")
    assert r.text == "I am Dovaria AI."
    assert r.route == "openrouter"
    assert len(calls) == 2
    assert calls[0]["model"].endswith(":free")
    assert calls[1]["model"].endswith(":free")
    assert calls[1]["model"] != calls[0]["model"]
    # Ordinary chat uses the short system prompt, not the full charter.
    assert calls[0]["system"] == brain.SHORT_SYSTEM_BRAIN
    assert calls[1]["system"] == brain.SHORT_SYSTEM_BRAIN
    # First attempt is capped so the retry fits the overall deadline.
    assert calls[0]["timeout"] < brain.ANSWER_DEADLINE_S


def test_transient_error_retries_once(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(
        monkeypatch,
        [brain.TransientRouteError("HTTP 429"), "Hello."])
    r = ask_partner("Say hello.")
    assert r.text == "Hello."
    assert len(calls) == 2


def test_auth_error_does_not_retry(monkeypatch):
    import urllib.error
    calls = _patch_openrouter(
        monkeypatch,
        [urllib.error.HTTPError("url", 401, "unauthorized", None, None)])
    r = ask_partner("Say hello.")
    assert r.route == "offline"
    assert len(calls) == 1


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


def test_rotation_falls_through_several_models(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(monkeypatch, [
        brain.EmptyReplyError("empty"),
        brain.TransientRouteError("429"),
        brain.EmptyReplyError("empty"),
        "Finally answered."])
    r = ask_partner("Say hello.")
    assert r.text == "Finally answered."
    assert len(calls) == 4
    assert len({c["model"] for c in calls}) == 4
    assert all(c["model"].endswith(":free") or c["model"] == "openrouter/free"
               for c in calls)
    assert all(c["timeout"] <= brain.ATTEMPT_TIMEOUT_S for c in calls)


def test_offline_only_after_rotation_exhausted(monkeypatch):
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(
        monkeypatch,
        [brain.EmptyReplyError("empty")] * len(brain.OPENROUTER_MODELS))
    r = ask_partner("Say hello.")
    assert r.route == "offline"
    assert len(calls) == brain.MAX_ATTEMPTS_ORDINARY == 4
    assert all(c["timeout"] <= 9 for c in calls)


def test_think_blocks_stripped():
    import dovaria_ai.brain as brain
    assert brain._content_text("<think>secret plan</think>Hello.") == "Hello."
    assert brain._content_text("plain") == "plain"


def test_429_model_cooled_down_next_request(monkeypatch):
    import dovaria_ai.brain as brain
    brain._cooldown_until.clear(); brain._last_success.clear()
    calls = _patch_openrouter(monkeypatch, [
        brain.TransientRouteError("429", status=429), "First.",
        "Second."])
    assert ask_partner("Say hello.").text == "First."
    assert ask_partner("Say hello again.").text == "Second."
    # Cooled model skipped on second request; success model leads.
    assert calls[2]["model"] == calls[1]["model"]
    assert calls[2]["model"] != calls[0]["model"]
    brain._cooldown_until.clear(); brain._last_success.clear()


def test_reasoning_param_sent_and_400_fallback(monkeypatch):
    import io, json, urllib.error
    import dovaria_ai.brain as brain
    bodies = []
    def fake_urlopen(req, timeout=None):
        bodies.append(json.loads(req.data))
        if len(bodies) == 1:
            raise urllib.error.HTTPError("u", 400, "bad param", None, None)
        payload = {"choices": [{"message": {"content": "Hi."},
                                "finish_reason": "stop"}],
                   "model": "x:free"}
        return io.BytesIO(json.dumps(payload).encode())
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key-not-real")
    monkeypatch.setattr(brain.urllib.request, "urlopen", fake_urlopen)
    out = brain._openrouter_call("s", "p", 0.3, model="particle-ai/particle-1:free")
    assert out == "Hi."
    assert bodies[0]["reasoning"] == {"effort": "low", "exclude": True}
    assert "reasoning" not in bodies[1]
    assert bodies[0]["max_tokens"] >= 600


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
    # Stakes: total attempts across all phases capped at 5, never a
    # fresh rotation per phase.
    import dovaria_ai.brain as brain
    calls = _patch_openrouter(monkeypatch, [
        brain.EmptyReplyError("e"), brain.EmptyReplyError("e"),
        "Draft answer.", "1) Unsupported claim.",
        brain.EmptyReplyError("e"), "Should never be reached."])
    r = ask_partner("Am I eligible for this visa and what does it cost?")
    assert r.text == "Draft answer."  # revise failed, draft ships
    assert len(calls) == brain.MAX_ATTEMPTS_STAKES == 5
    assert all(c["timeout"] <= 9 for c in calls)


def test_budget_claim_math():
    import dovaria_ai.brain as brain
    b = brain._Budget(40, 4)
    assert b.claim("m1") == 9
    b.used = 4
    assert b.claim("m5") is None
    b2 = brain._Budget(40, 4)
    b2.deadline = b2.started + 2  # remaining < 3: stop
    assert b2.claim("late") is None
