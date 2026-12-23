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
        self.pg = False
        if str(db_path) == str(DEFAULT_DB) and os.environ.get("DATABASE_URL"):
            from .platform import Database, _ConnAdapter
            self._database = Database()
            if self._database.kind == "postgres":
                self.conn = _ConnAdapter(self._database)
                self.pg = True
            else:
                self.db_path.parent.mkdir(parents=True, exist_ok=True)
                self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        else:
            self.db_path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(self.db_path, check_same_thread=False)
        pk = "BIGSERIAL PRIMARY KEY" if self.pg else "INTEGER PRIMARY KEY AUTOINCREMENT"
        self.conn.execute(
            f"""CREATE TABLE IF NOT EXISTS tasks (
                   id {pk},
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
        # kind separates tasks from goals; added after first release.
        cols = set() if self.pg else {r[1] for r in self.conn.execute("PRAGMA table_info(tasks)")}
        if "kind" not in cols:
            self.conn.execute(
                ("ALTER TABLE tasks ADD COLUMN IF NOT EXISTS kind TEXT NOT NULL DEFAULT 'task'" if self.pg else "ALTER TABLE tasks ADD COLUMN kind TEXT NOT NULL DEFAULT 'task'"))
            self.conn.commit()

    def add(self, person_id: str, title: str, detail: str = "",
            due_at: float | None = None, kind: str = "task") -> int:
        if kind not in ("task", "goal"):
            raise ValueError("kind must be task or goal")
        cur = self.conn.execute(
            "INSERT INTO tasks (person_id,title,detail,due_at,created_at,kind) VALUES (?,?,?,?,?,?)",
            (person_id, title.strip(), detail.strip(), due_at, time.time(), kind),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def list_all(self, person_id: str, kind: str | None = None) -> list[dict]:
        sql = ("SELECT id,title,detail,due_at,status,proof,kind,created_at "
               "FROM tasks WHERE person_id=?")
        args: list = [person_id]
        if kind:
            sql += " AND kind=?"
            args.append(kind)
        sql += " ORDER BY status='open' DESC, due_at IS NULL, due_at, id"
        rows = self.conn.execute(sql, args).fetchall()
        return [{"id": r[0], "title": r[1], "detail": r[2], "due_at": r[3],
                 "status": r[4], "proof": r[5], "kind": r[6],
                 "created_at": r[7]} for r in rows]

    def delete(self, person_id: str, task_id: int) -> bool:
        cur = self.conn.execute(
            "DELETE FROM tasks WHERE id=? AND person_id=?",
            (task_id, person_id))
        self.conn.commit()
        return cur.rowcount == 1

    def remind_in(self, person_id: str, title: str, seconds: float) -> int:
        return self.add(person_id, title, due_at=time.time() + seconds)

    def open_tasks(self, person_id: str) -> list[dict]:
        rows = self.conn.execute(
            """SELECT id,title,detail,due_at,kind FROM tasks
               WHERE person_id=? AND status='open' ORDER BY due_at IS NULL, due_at, id""",
            (person_id,),
        ).fetchall()
        return [{"id": r[0], "title": r[1], "detail": r[2], "due_at": r[3],
                 "kind": r[4]} for r in rows]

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
