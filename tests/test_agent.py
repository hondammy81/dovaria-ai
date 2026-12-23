import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from dovaria_ai.agent import DovariaAI
from dovaria_ai.memory_store import MemoryStore
from dovaria_ai.tasks import TaskStore


def make_agent():
    tmp = tempfile.mkdtemp()
    return DovariaAI(memory=MemoryStore(f"{tmp}/m.db"),
                     tasks=TaskStore(f"{tmp}/t.db"))


def test_remember_is_per_person():
    a = make_agent()
    r = a.talk("dammy", "remember that I like quiet mornings")
    assert "Remembered" in r["reply"]
    assert a.memory.recall("dammy")[0]["text"] == "I like quiet mornings"
    assert a.memory.recall("someone-else") == []


def test_gate_refuses_before_model():
    a = make_agent()
    r = a.talk("dammy", "please buy this for me")
    assert r["route"] == "gate"
    assert r["refused_action"] == "make_payment"


def test_reminder_and_open():
    a = make_agent()
    a.talk("dammy", "remind me in 2 hours to call the bank")
    r = a.talk("dammy", "what's open?")
    assert "call the bank" in r["reply"]


def test_places_command_parses_place_and_query(monkeypatch):
    import dovaria_ai.services as services
    seen = {}
    def fake_places(place, query):
        seen.update(place=place, query=query)
        return [{"name": "Bean", "display_name": "Bean, Southfield",
                 "latitude": 42.47, "longitude": -83.29}]
    monkeypatch.setattr(services, "places_near", fake_places)
    a = make_agent()
    r = a.talk("dammy", "places near Southfield, MI: coffee")
    assert seen == {"place": "Southfield, MI", "query": "coffee"}
    assert "Bean" in r["reply"]
