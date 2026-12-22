import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] ))

from dovaria_ai.brain import ask_partner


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


def test_history_carried():
    t = fake_transport_factory()
    r1 = ask_partner("My name is Tboy", transport=t)
    r2 = ask_partner("What is my name?", history=r1.history, transport=t)
    assert len(r2.history) == 4
    assert r2.history[0]["text"] == "My name is Tboy"
