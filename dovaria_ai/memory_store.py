"""Per-person long-term memory for Dovaria AI. SQLite, stdlib only, $0.

Each person gets isolated rows: facts, preferences, decisions, open loops.
One person's memory is never read into another person's conversation.
"""
from __future__ import annotations

import os
import sqlite3
import time
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[2] / "output" / "dovaria-memory.db"
KINDS = {"fact", "preference", "decision", "open_loop", "permission"}


class MemoryStore:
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
            f"""CREATE TABLE IF NOT EXISTS memories (
                   id {pk},
                   person_id TEXT NOT NULL,
                   kind TEXT NOT NULL,
                   text TEXT NOT NULL,
                   created_at REAL NOT NULL,
                   closed INTEGER NOT NULL DEFAULT 0
               )"""
        )
        self.conn.commit()

    def remember(self, person_id: str, kind: str, text: str) -> int:
        if kind not in KINDS:
            raise ValueError(f"Unknown kind '{kind}'. Known: {sorted(KINDS)}")
        cur = self.conn.execute(
            "INSERT INTO memories (person_id, kind, text, created_at) VALUES (?,?,?,?)",
            (person_id, kind, text.strip(), time.time()),
        )
        self.conn.commit()
        return int(cur.lastrowid)

    def recall(self, person_id: str, limit: int = 40) -> list[dict]:
        rows = self.conn.execute(
            """SELECT id, kind, text FROM memories
               WHERE person_id=? AND closed=0 ORDER BY id DESC LIMIT ?""",
            (person_id, limit),
        ).fetchall()
        return [{"id": r[0], "kind": r[1], "text": r[2]} for r in reversed(rows)]

    def close_loop(self, person_id: str, memory_id: int) -> bool:
        cur = self.conn.execute(
            "UPDATE memories SET closed=1 WHERE id=? AND person_id=?",
            (memory_id, person_id),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def delete(self, person_id: str, memory_id: int) -> bool:
        cur = self.conn.execute(
            "DELETE FROM memories WHERE id=? AND person_id=?",
            (memory_id, person_id),
        )
        self.conn.commit()
        return cur.rowcount == 1

    def delete_all(self, person_id: str) -> int:
        cur = self.conn.execute(
            "DELETE FROM memories WHERE person_id=?", (person_id,))
        self.conn.commit()
        return cur.rowcount

    def export(self, person_id: str) -> list[dict]:
        rows = self.conn.execute(
            """SELECT id, kind, text, created_at, closed FROM memories
               WHERE person_id=? ORDER BY id""",
            (person_id,),
        ).fetchall()
        return [{"id": r[0], "kind": r[1], "text": r[2],
                 "created_at": r[3], "closed": bool(r[4])} for r in rows]

    def context_block(self, person_id: str) -> str:
        items = self.recall(person_id)
        if not items:
            return ""
        lines = [f"- [{i['kind']}] {i['text']}" for i in items]
        return "What you remember about this person:\n" + "\n".join(lines) + "\n\n"
