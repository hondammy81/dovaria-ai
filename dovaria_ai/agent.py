"""Dovaria AI, the protege: brain + memory + tasks + tools, one agent.

Quality bar set by Dammy Dec 22, 2026: as much of Ember's technical fire
as can be given. Method and architecture yes. Dammy's access, accounts,
credentials, and private memory never. Each person grants their own.
"""
from __future__ import annotations

import re
import time

from .brain import ask_partner
from .memory_store import MemoryStore
from .tasks import TaskStore

_REMIND_RE = re.compile(r"\bremind me (?:in (\d+) (minute|hour|day)s? )?to (.+)", re.I)
_REMEMBER_RE = re.compile(r"\bremember (?:that )?(.+)", re.I)
_TASKS_RE = re.compile(r"\b(what('s| is) (open|due)|my tasks|open loops)\b", re.I)
_GREET_RE = re.compile(r"^(hi|hello|hey|yo|good (morning|afternoon|evening))[!. ]*$", re.I)
_NAME_RE = re.compile(r"^(?:i'?m|i am|my name is) ([A-Za-z][A-Za-z' -]{0,30})[!. ]*$", re.I)


class DovariaAI:
    def __init__(self, memory: MemoryStore | None = None,
                 tasks: TaskStore | None = None, transport=None):
        self.memory = memory or MemoryStore()
        self.tasks = tasks or TaskStore()
        self.transport = transport
        self.histories: dict[str, list] = {}

    def talk(self, person_id: str, message: str) -> dict:
        msg = message.strip()

        # Local basics never depend on a model route (Dec 22 night:
        # "hello" answered, then "I'm dammy" went offline when every
        # free route failed). Greeting and name intro are handled
        # here, and the name is remembered for this person only.
        if _GREET_RE.match(msg):
            return self._reply(person_id, msg,
                               "Hello. Dovaria AI here. What are we working on?")
        m = _NAME_RE.match(msg)
        if m:
            name = m.group(1).strip().title()
            self.memory.remember(person_id, "fact", f"Name is {name}")
            return self._reply(person_id, msg,
                               f"Good to meet you, {name}. I have that saved "
                               "for you only. What are we working on?")

        m = _REMIND_RE.search(msg)
        if m:
            amount = int(m.group(1) or 0)
            unit = (m.group(2) or "hour").lower()
            seconds = amount * {"minute": 60, "hour": 3600, "day": 86400}[unit] or 3600
            title = m.group(3).strip().rstrip(".")
            tid = self.tasks.remind_in(person_id, title, seconds)
            when = time.strftime("%a %I:%M %p", time.localtime(time.time() + seconds))
            return self._reply(person_id, msg,
                               f"Set. I will remind you to {title} at {when}. Task {tid} is open until proof closes it.")

        m = _REMEMBER_RE.search(msg)
        if m and len(msg) < 300:
            fact = m.group(1).strip().rstrip(".")
            self.memory.remember(person_id, "fact", fact)
            return self._reply(person_id, msg, f"Remembered, for you only: {fact}.")

        if _TASKS_RE.search(msg):
            due = self.tasks.due_reminders(person_id)
            open_t = self.tasks.open_tasks(person_id)
            if not open_t:
                return self._reply(person_id, msg, "Nothing open. Every loop is closed.")
            lines = []
            for t in open_t:
                tag = "DUE NOW" if t in due else "open"
                lines.append(f"- [{tag}] {t['title']}")
            return self._reply(person_id, msg, "Open loops:\n" + "\n".join(lines))

        reply = ask_partner(msg, history=self.histories.get(person_id, []),
                            person_id=person_id, memory=self.memory,
                            transport=self.transport)
        self.histories[person_id] = reply.history
        return {"reply": reply.text, "route": reply.route,
                "revised": reply.revised, "refused_action": reply.refused_action}

    def _reply(self, person_id: str, msg: str, text: str) -> dict:
        hist = self.histories.get(person_id, [])
        hist += [{"role": "user", "text": msg}, {"role": "assistant", "text": text}]
        self.histories[person_id] = hist
        return {"reply": text, "route": "tool", "revised": False, "refused_action": None}
