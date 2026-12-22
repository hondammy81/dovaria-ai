"""Tasks and reminders for Dovaria AI. SQLite, stdlib only, $0.

The agent takes home tasks, tracks open loops per person, and surfaces
reminders when due. Done means proof recorded, not effort claimed.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[2] / "output" / "dovaria-tasks.db"


class TaskStore:
    def __init__(self, db_path: Path | str = DEFAULT_DB):
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        self.conn.execute(
            """CREATE TABLE IF NOT EXISTS tasks (
                   id INTEGER PRIMARY KEY AUTOINCREMENT,
                   person_id TEXT NOT NULL,
                   title TEXT NOT NULL,
                   detail TEXT NOT NULL DEFAULT '',
                   due_at REAL,
                   status TEXT NOT NULL DEFAULT 'open',
                   proof TEXT NOT NULL DEFAULT '',
                   created_at REAL NOT NULL
               )"""
        )
        self.conn.commit()

    def add(self, person_id: str, title: str, detail: str = "",
            due_at: float | None = None) -> int:
        cur = self.conn.execute(
            "INSERT INTO tasks (person_id,title,detail,due_at,created_at) VALUES (?,?,?,?,?)",
            (person_id, title.strip(), detail.strip(), due_at, time.time()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def remind_in(self, person_id: str, title: str, seconds: float) -> int:
        return self.add(person_id, title, due_at=time.time() + seconds)

    def open_tasks(self, person_id: str) -> list[dict]:
        rows = self.conn.execute(
            """SELECT id,title,detail,due_at FROM tasks
               WHERE person_id=? AND status='open' ORDER BY due_at IS NULL, due_at, id""",
            (person_id,),
        ).fetchall()
        return [{"id": r[0], "title": r[1], "detail": r[2], "due_at": r[3]} for r in rows]

    def due_reminders(self, person_id: str, now: float | None = None) -> list[dict]:
        now = time.time() if now is None else now
        return [t for t in self.open_tasks(person_id)
                if t["due_at"] is not None and t["due_at"] <= now]

    def complete(self, person_id: str, task_id: int, proof: str) -> bool:
        if not proof.strip():
            raise ValueError("Done means proof. Record what proves it.")
        cur = self.conn.execute(
            "UPDATE tasks SET status='done', proof=? WHERE id=? AND person_id=? AND status='open'",
            (proof.strip(), task_id, person_id),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def kill(self, person_id: str, task_id: int, reason: str) -> bool:
        cur = self.conn.execute(
            "UPDATE tasks SET status='killed', proof=? WHERE id=? AND person_id=? AND status='open'",
            (f"Killed: {reason.strip()}", task_id, person_id),
        )
        self.conn.commit()
        return cur.rowcount == 1
