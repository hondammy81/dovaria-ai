"""Platform layer for Dovaria AI (build all5): accounts, durable
storage adapter, push subscriptions, background jobs, feed/ideas/
tracking, group rooms, per-user vault, approvals, connector OAuth
scaffolding, notifications, memory consolidation records.

Storage: SQLite by default. When DATABASE_URL is set and the psycopg
driver is installed (requirements.txt), the same tables live in
Postgres, which survives free-host restarts. Without DATABASE_URL the
host disk is ephemeral and the app says so plainly.

Hard lines: free only, no card, no Grok/xAI, nobody's private access
duplicated. Connector tokens belong to the person who connected them
and are stored only encrypted with a server key the owner sets.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import os
import re
import secrets
import sqlite3
import threading
import time
import urllib.parse
import urllib.request
from pathlib import Path

DEFAULT_DB = Path(__file__).resolve().parents[2] / "output" / "dovaria-platform.db"
_EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class Database:
    """Tiny DB adapter: sqlite3 locally, Postgres when DATABASE_URL set.

    SQL is written with ? placeholders and translated for Postgres.
    DDL branches on self.kind. Rows come back as tuples.
    """

    def __init__(self, db_path: Path | str | None = None):
        self.lock = threading.RLock()
        url = os.environ.get("DATABASE_URL", "").strip()
        self.kind = "sqlite"
        self.conn = None
        if url and db_path is None:
            try:
                import psycopg  # type: ignore
                self.conn = psycopg.connect(url, autocommit=True)
                self.kind = "postgres"
            except Exception:
                self.conn = None
        if self.conn is None:
            path = Path(db_path) if db_path else DEFAULT_DB
            path.parent.mkdir(parents=True, exist_ok=True)
            self.conn = sqlite3.connect(path, check_same_thread=False)
            self.kind = "sqlite"

    @property
    def durable(self) -> bool:
        return self.kind == "postgres"

    def _sql(self, sql: str) -> str:
        return sql.replace("?", "%s") if self.kind == "postgres" else sql

    def execute(self, sql: str, args: tuple = ()):
        with self.lock:
            cur = self.conn.cursor()
            cur.execute(self._sql(sql), args)
            if self.kind == "sqlite":
                self.conn.commit()
            return cur

    def query(self, sql: str, args: tuple = ()) -> list[tuple]:
        with self.lock:
            cur = self.conn.cursor()
            cur.execute(self._sql(sql), args)
            return cur.fetchall()

    def query_one(self, sql: str, args: tuple = ()):
        rows = self.query(sql, args)
        return rows[0] if rows else None

    def insert(self, sql: str, args: tuple = ()) -> int:
        """INSERT ... ; returns new id. SQL must not include RETURNING."""
        with self.lock:
            cur = self.conn.cursor()
            if self.kind == "postgres":
                cur.execute(self._sql(sql) + " RETURNING id", args)
                return int(cur.fetchone()[0])
            cur.execute(sql, args)
            self.conn.commit()
            return int(cur.lastrowid)

    def pk(self) -> str:
        return ("BIGSERIAL PRIMARY KEY" if self.kind == "postgres"
                else "INTEGER PRIMARY KEY AUTOINCREMENT")


class _ConnAdapter:
    """sqlite3-like shim over Database for MemoryStore/TaskStore."""
    def __init__(self, db): self.db=db
    def execute(self, sql, args=()):
        if sql.strip().upper().startswith("PRAGMA"):
            class C:
                def __iter__(self_inner): return iter([])
                rowcount=0
            return C()
        if self.db.kind=="postgres" and sql.strip().upper().startswith("INSERT"):
            cur=self.db.conn.cursor(); cur.execute(self.db._sql(sql)+" RETURNING id",args)
            class C:
                lastrowid=cur.fetchone()[0]; rowcount=1
                def fetchall(self_inner): return []
            return C()
        return self.db.execute(sql,args)
    def commit(self): pass


def _hash_password(password: str, salt: bytes | None = None) -> str:
    salt = salt or secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode(), salt, 240_000)
    return base64.b64encode(salt).decode() + "$" + base64.b64encode(digest).decode()


def _check_password(password: str, stored: str) -> bool:
    try:
        salt_b64, _ = stored.split("$", 1)
        return hmac.compare_digest(
            _hash_password(password, base64.b64decode(salt_b64)), stored)
    except Exception:
        return False


# --- vault crypto: PBKDF2 key, HMAC-CTR stream, encrypt-then-MAC ---
def _vault_key(passphrase: str, salt: bytes) -> bytes:
    return hashlib.pbkdf2_hmac("sha256", passphrase.encode(), salt, 240_000)


def _stream(key: bytes, nonce: bytes, length: int) -> bytes:
    out, counter = bytearray(), 0
    while len(out) < length:
        out += hmac.new(key, nonce + counter.to_bytes(4, "big"),
                        hashlib.sha256).digest()
        counter += 1
    return bytes(out[:length])


def encrypt_with_passphrase(passphrase: str, plaintext: str) -> str:
    salt, nonce = secrets.token_bytes(16), secrets.token_bytes(16)
    key = _vault_key(passphrase, salt)
    data = plaintext.encode()
    cipher = bytes(a ^ b for a, b in zip(data, _stream(key, nonce, len(data))))
    mac = hmac.new(key, b"mac" + salt + nonce + cipher, hashlib.sha256).digest()
    blob = salt + nonce + mac + cipher
    return base64.b64encode(blob).decode()


def decrypt_with_passphrase(passphrase: str, encoded: str) -> str:
    blob = base64.b64decode(encoded)
    salt, nonce, mac, cipher = blob[:16], blob[16:32], blob[32:64], blob[64:]
    key = _vault_key(passphrase, salt)
    expected = hmac.new(key, b"mac" + salt + nonce + cipher,
                        hashlib.sha256).digest()
    if not hmac.compare_digest(mac, expected):
        raise ValueError("Wrong passphrase or corrupted vault entry.")
    data = bytes(a ^ b for a, b in zip(cipher, _stream(key, nonce, len(cipher))))
    return data.decode()


def _server_encrypt(plaintext: str) -> str:
    key_material = os.environ.get("CONNECTOR_ENCRYPTION_KEY", "")
    if not key_material:
        raise ValueError(
            "CONNECTOR_ENCRYPTION_KEY is not set on the server, so "
            "connector tokens cannot be stored safely yet.")
    return encrypt_with_passphrase(key_material, plaintext)


def _server_decrypt(encoded: str) -> str:
    return decrypt_with_passphrase(
        os.environ.get("CONNECTOR_ENCRYPTION_KEY", ""), encoded)


class Platform:
    def __init__(self, db: Database | None = None):
        self.db = db or Database()
        self._migrate()

    def _migrate(self):
        pk = self.db.pk()
        stmts = [
            f"""CREATE TABLE IF NOT EXISTS users (
                id {pk}, email TEXT UNIQUE NOT NULL, name TEXT NOT NULL DEFAULT '',
                password_hash TEXT NOT NULL, created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS sessions (
                id {pk}, user_id INTEGER NOT NULL, token_hash TEXT UNIQUE NOT NULL,
                expires_at REAL NOT NULL, created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS push_subs (
                id {pk}, person_id TEXT NOT NULL, endpoint TEXT UNIQUE NOT NULL,
                subscription TEXT NOT NULL, created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS jobs (
                id {pk}, person_id TEXT NOT NULL, kind TEXT NOT NULL,
                spec TEXT NOT NULL DEFAULT '{{}}', run_at REAL NOT NULL,
                repeat_s REAL, status TEXT NOT NULL DEFAULT 'pending',
                result TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS feed_items (
                id {pk}, person_id TEXT NOT NULL, title TEXT NOT NULL,
                body TEXT NOT NULL DEFAULT '', source TEXT NOT NULL DEFAULT '',
                created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS ideas (
                id {pk}, person_id TEXT NOT NULL, title TEXT NOT NULL,
                body TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open',
                created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS tracking (
                id {pk}, person_id TEXT NOT NULL, title TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'open',
                due_at REAL, created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS rooms (
                id {pk}, name TEXT NOT NULL, owner TEXT NOT NULL,
                invite_code TEXT UNIQUE NOT NULL, created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS room_members (
                id {pk}, room_id INTEGER NOT NULL, person_id TEXT NOT NULL,
                display TEXT NOT NULL DEFAULT '', joined_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS room_messages (
                id {pk}, room_id INTEGER NOT NULL, person_id TEXT NOT NULL,
                display TEXT NOT NULL DEFAULT '', text TEXT NOT NULL,
                created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS vault_entries (
                id {pk}, person_id TEXT NOT NULL, label TEXT NOT NULL,
                ciphertext TEXT NOT NULL, created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS approvals (
                id {pk}, person_id TEXT NOT NULL, action TEXT NOT NULL,
                detail TEXT NOT NULL DEFAULT '', status TEXT NOT NULL DEFAULT 'pending',
                created_at REAL NOT NULL, decided_at REAL)""",
            f"""CREATE TABLE IF NOT EXISTS connectors (
                id {pk}, person_id TEXT NOT NULL, provider TEXT NOT NULL,
                account TEXT NOT NULL DEFAULT '', token_cipher TEXT NOT NULL DEFAULT '',
                scopes TEXT NOT NULL DEFAULT '', created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS oauth_states (
                id {pk}, person_id TEXT NOT NULL, provider TEXT NOT NULL,
                state TEXT UNIQUE NOT NULL, created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS notifications (
                id {pk}, person_id TEXT NOT NULL, title TEXT NOT NULL,
                body TEXT NOT NULL DEFAULT '', seen INTEGER NOT NULL DEFAULT 0,
                created_at REAL NOT NULL)""",
            f"""CREATE TABLE IF NOT EXISTS consolidations (
                id {pk}, person_id TEXT NOT NULL, summary TEXT NOT NULL,
                created_at REAL NOT NULL)""",
        ]
        for stmt in stmts:
            self.db.execute(stmt)

    # -- accounts ------------------------------------------------------
    def register(self, email: str, password: str, name: str = "") -> dict:
        email = email.strip().lower()
        if not _EMAIL_RE.match(email):
            raise ValueError("That email does not look valid.")
        if len(password) < 8:
            raise ValueError("Password needs at least 8 characters.")
        if self.db.query_one("SELECT id FROM users WHERE email=?", (email,)):
            raise ValueError("An account with that email already exists. Sign in.")
        uid = self.db.insert(
            "INSERT INTO users (email,name,password_hash,created_at) VALUES (?,?,?,?)",
            (email, name.strip()[:80], _hash_password(password), time.time()))
        return {"id": uid, "email": email, "name": name.strip(),
                "person_id": f"u_{uid}"}

    def login(self, email: str, password: str) -> tuple[dict, str]:
        row = self.db.query_one(
            "SELECT id,email,name,password_hash FROM users WHERE email=?",
            (email.strip().lower(),))
        if not row or not _check_password(password, row[3]):
            raise ValueError("Email or password is incorrect.")
        token = secrets.token_urlsafe(32)
        self.db.insert(
            "INSERT INTO sessions (user_id,token_hash,expires_at,created_at) "
            "VALUES (?,?,?,?)",
            (row[0], hashlib.sha256(token.encode()).hexdigest(),
             time.time() + 30 * 86400, time.time()))
        return ({"id": row[0], "email": row[1], "name": row[2],
                 "person_id": f"u_{row[0]}"}, token)

    def user_for_token(self, token: str) -> dict | None:
        if not token:
            return None
        row = self.db.query_one(
            "SELECT u.id,u.email,u.name FROM sessions s JOIN users u "
            "ON u.id=s.user_id WHERE s.token_hash=? AND s.expires_at>?",
            (hashlib.sha256(token.encode()).hexdigest(), time.time()))
        if not row:
            return None
        return {"id": row[0], "email": row[1], "name": row[2],
                "person_id": f"u_{row[0]}"}

    def logout(self, token: str) -> bool:
        cur = self.db.execute(
            "DELETE FROM sessions WHERE token_hash=?",
            (hashlib.sha256(token.encode()).hexdigest(),))
        return cur.rowcount > 0

    def merge_guest(self, guest_id: str, person_id: str,
                    memory=None, tasks=None) -> dict:
        """Move a guest browser identity's rows into the account."""
        moved = {}
        if not guest_id or guest_id == person_id:
            return moved
        for table in ("push_subs", "jobs", "feed_items", "ideas",
                      "tracking", "vault_entries", "approvals",
                      "connectors", "notifications", "consolidations",
                      "room_members", "room_messages"):
            try:
                cur = self.db.execute(
                    f"UPDATE {table} SET person_id=? WHERE person_id=?",
                    (person_id, guest_id))
                moved[table] = cur.rowcount
            except Exception:
                moved[table] = 0
        for store, table in ((memory, "memories"), (tasks, "tasks")):
            if store is None:
                continue
            try:
                cur = store.conn.execute(
                    f"UPDATE {table} SET person_id=? WHERE person_id=?",
                    (person_id, guest_id))
                store.conn.commit()
                moved[table] = cur.rowcount
            except Exception:
                moved[table] = 0
        return moved

    # -- push ------------------------------------------------------------
    def save_push_sub(self, person_id: str, subscription: dict) -> int:
        endpoint = str(subscription.get("endpoint", ""))[:1000]
        if not endpoint.startswith("https://"):
            raise ValueError("Push subscription needs an https endpoint.")
        existing = self.db.query_one(
            "SELECT id FROM push_subs WHERE endpoint=?", (endpoint,))
        blob = json.dumps(subscription)[:4000]
        if existing:
            self.db.execute(
                "UPDATE push_subs SET person_id=?, subscription=? WHERE id=?",
                (person_id, blob, existing[0]))
            return int(existing[0])
        return self.db.insert(
            "INSERT INTO push_subs (person_id,endpoint,subscription,created_at) "
            "VALUES (?,?,?,?)", (person_id, endpoint, blob, time.time()))

    def push_subs(self, person_id: str) -> list[dict]:
        rows = self.db.query(
            "SELECT subscription FROM push_subs WHERE person_id=?", (person_id,))
        return [json.loads(r[0]) for r in rows]

    def send_push(self, person_id: str, title: str, body: str) -> dict:
        """Real Web Push when VAPID keys + pywebpush are present."""
        private = os.environ.get("VAPID_PRIVATE_KEY", "")
        subject = os.environ.get("VAPID_SUBJECT", "mailto:admin@example.com")
        subs = self.push_subs(person_id)
        if not private:
            return {"sent": 0, "reason": "VAPID_PRIVATE_KEY not set on server"}
        if not subs:
            return {"sent": 0, "reason": "no push subscription for this person"}
        try:
            from pywebpush import webpush  # type: ignore
        except ImportError:
            return {"sent": 0, "reason": "pywebpush not installed on server"}
        sent, errors = 0, []
        for sub in subs:
            try:
                webpush(subscription_info=sub,
                        data=json.dumps({"title": title, "body": body}),
                        vapid_private_key=private,
                        vapid_claims={"sub": subject})
                sent += 1
            except Exception as exc:  # provider status only, no secrets
                errors.append(type(exc).__name__)
        return {"sent": sent, "errors": errors}

    # -- jobs / notifications -------------------------------------------
    def schedule_job(self, person_id: str, kind: str, spec: dict,
                     run_at: float, repeat_s: float | None = None) -> int:
        return self.db.insert(
            "INSERT INTO jobs (person_id,kind,spec,run_at,repeat_s,created_at) "
            "VALUES (?,?,?,?,?,?)",
            (person_id, kind[:40], json.dumps(spec)[:2000], run_at,
             repeat_s, time.time()))

    def due_jobs(self, now: float | None = None) -> list[dict]:
        rows = self.db.query(
            "SELECT id,person_id,kind,spec,run_at,repeat_s FROM jobs "
            "WHERE status='pending' AND run_at<=? ORDER BY run_at LIMIT 50",
            (now or time.time(),))
        return [{"id": r[0], "person_id": r[1], "kind": r[2],
                 "spec": json.loads(r[3] or "{}"), "run_at": r[4],
                 "repeat_s": r[5]} for r in rows]

    def finish_job(self, job: dict, result: str):
        if job.get("repeat_s"):
            self.db.execute(
                "UPDATE jobs SET run_at=?, result=? WHERE id=?",
                (time.time() + float(job["repeat_s"]), result[:500], job["id"]))
        else:
            self.db.execute(
                "UPDATE jobs SET status='done', result=? WHERE id=?",
                (result[:500], job["id"]))

    def list_jobs(self, person_id: str) -> list[dict]:
        rows = self.db.query(
            "SELECT id,kind,spec,run_at,repeat_s,status,result FROM jobs "
            "WHERE person_id=? ORDER BY id DESC LIMIT 100", (person_id,))
        return [{"id": r[0], "kind": r[1], "spec": json.loads(r[2] or "{}"),
                 "run_at": r[3], "repeat_s": r[4], "status": r[5],
                 "result": r[6]} for r in rows]

    def cancel_job(self, person_id: str, job_id: int) -> bool:
        cur = self.db.execute(
            "DELETE FROM jobs WHERE id=? AND person_id=?", (job_id, person_id))
        return cur.rowcount > 0

    def notify(self, person_id: str, title: str, body: str = "") -> int:
        nid = self.db.insert(
            "INSERT INTO notifications (person_id,title,body,created_at) "
            "VALUES (?,?,?,?)", (person_id, title[:200], body[:1000], time.time()))
        self.send_push(person_id, title, body)
        return nid

    def notifications(self, person_id: str, unseen_only=False) -> list[dict]:
        sql = ("SELECT id,title,body,seen,created_at FROM notifications "
               "WHERE person_id=?")
        if unseen_only:
            sql += " AND seen=0"
        sql += " ORDER BY id DESC LIMIT 100"
        return [{"id": r[0], "title": r[1], "body": r[2],
                 "seen": bool(r[3]), "created_at": r[4]}
                for r in self.db.query(sql, (person_id,))]

    def mark_seen(self, person_id: str) -> int:
        cur = self.db.execute(
            "UPDATE notifications SET seen=1 WHERE person_id=? AND seen=0",
            (person_id,))
        return cur.rowcount

    # -- feed / ideas / tracking -----------------------------------------
    def _add_simple(self, table, person_id, title, body="", extra=None):
        cols = "person_id,title,body,created_at"
        vals = [person_id, title.strip()[:300], body.strip()[:4000], time.time()]
        if table == "feed_items":
            cols = "person_id,title,body,source,created_at"
            vals = [person_id, title.strip()[:300], body.strip()[:4000],
                    str((extra or {}).get("source", ""))[:500], time.time()]
        if table == "tracking":
            cols = "person_id,title,detail,due_at,created_at"
            vals = [person_id, title.strip()[:300], body.strip()[:4000],
                    (extra or {}).get("due_at"), time.time()]
        marks = ",".join("?" * len(vals))
        return self.db.insert(
            f"INSERT INTO {table} ({cols}) VALUES ({marks})", tuple(vals))

    def add_feed(self, person_id, title, body="", source=""):
        return self._add_simple("feed_items", person_id, title, body,
                                {"source": source})

    def add_idea(self, person_id, title, body=""):
        return self._add_simple("ideas", person_id, title, body)

    def add_tracking(self, person_id, title, detail="", due_at=None):
        return self._add_simple("tracking", person_id, title, detail,
                                {"due_at": due_at})

    def list_simple(self, table: str, person_id: str) -> list[dict]:
        if table not in ("feed_items", "ideas", "tracking"):
            raise ValueError("unknown list")
        rows = self.db.query(
            f"SELECT * FROM {table} WHERE person_id=? ORDER BY id DESC LIMIT 100",
            (person_id,))
        if table == "feed_items":
            return [{"id": r[0], "title": r[2], "body": r[3], "source": r[4],
                     "created_at": r[5]} for r in rows]
        if table == "ideas":
            return [{"id": r[0], "title": r[2], "body": r[3], "status": r[4],
                     "created_at": r[5]} for r in rows]
        return [{"id": r[0], "title": r[2], "detail": r[3], "status": r[4],
                 "due_at": r[5], "created_at": r[6]} for r in rows]

    def set_simple_status(self, table, person_id, item_id, status) -> bool:
        if table not in ("ideas", "tracking"):
            raise ValueError("unknown list")
        if status not in ("open", "done", "killed"):
            raise ValueError("status must be open, done, or killed")
        cur = self.db.execute(
            f"UPDATE {table} SET status=? WHERE id=? AND person_id=?",
            (status, item_id, person_id))
        return cur.rowcount > 0

    # -- rooms -------------------------------------------------------------
    def create_room(self, owner: str, name: str, display: str = "") -> dict:
        code = secrets.token_urlsafe(9)
        rid = self.db.insert(
            "INSERT INTO rooms (name,owner,invite_code,created_at) VALUES (?,?,?,?)",
            (name.strip()[:120] or "Room", owner, code, time.time()))
        self.db.insert(
            "INSERT INTO room_members (room_id,person_id,display,joined_at) "
            "VALUES (?,?,?,?)", (rid, owner, display[:60], time.time()))
        return {"id": rid, "name": name.strip()[:120], "invite_code": code}

    def join_room(self, person_id: str, invite_code: str,
                  display: str = "") -> dict:
        row = self.db.query_one(
            "SELECT id,name FROM rooms WHERE invite_code=?", (invite_code,))
        if not row:
            raise ValueError("That invite code does not match a room.")
        if not self.db.query_one(
                "SELECT id FROM room_members WHERE room_id=? AND person_id=?",
                (row[0], person_id)):
            self.db.insert(
                "INSERT INTO room_members (room_id,person_id,display,joined_at) "
                "VALUES (?,?,?,?)", (row[0], person_id, display[:60], time.time()))
        return {"id": row[0], "name": row[1]}

    def my_rooms(self, person_id: str) -> list[dict]:
        rows = self.db.query(
            "SELECT r.id,r.name,r.invite_code FROM rooms r JOIN room_members m "
            "ON m.room_id=r.id WHERE m.person_id=? ORDER BY r.id DESC",
            (person_id,))
        return [{"id": r[0], "name": r[1], "invite_code": r[2]} for r in rows]

    def _member(self, room_id: int, person_id: str) -> bool:
        return bool(self.db.query_one(
            "SELECT id FROM room_members WHERE room_id=? AND person_id=?",
            (room_id, person_id)))

    def post_room(self, room_id: int, person_id: str, text: str,
                  display: str = "") -> int:
        if not self._member(room_id, person_id):
            raise ValueError("You are not a member of that room.")
        return self.db.insert(
            "INSERT INTO room_messages (room_id,person_id,display,text,created_at) "
            "VALUES (?,?,?,?,?)",
            (room_id, person_id, display[:60], text.strip()[:2000], time.time()))

    def room_messages(self, room_id: int, person_id: str) -> list[dict]:
        if not self._member(room_id, person_id):
            raise ValueError("You are not a member of that room.")
        rows = self.db.query(
            "SELECT id,person_id,display,text,created_at FROM room_messages "
            "WHERE room_id=? ORDER BY id DESC LIMIT 100", (room_id,))
        return [{"id": r[0], "person_id": r[1], "display": r[2],
                 "text": r[3], "created_at": r[4]}
                for r in reversed(rows)]

    # -- vault ---------------------------------------------------------------
    def vault_put(self, person_id: str, label: str, secret: str,
                  passphrase: str) -> int:
        if len(passphrase) < 8:
            raise ValueError("Vault passphrase needs at least 8 characters.")
        return self.db.insert(
            "INSERT INTO vault_entries (person_id,label,ciphertext,created_at) "
            "VALUES (?,?,?,?)",
            (person_id, label.strip()[:120],
             encrypt_with_passphrase(passphrase, secret[:4000]), time.time()))

    def vault_list(self, person_id: str) -> list[dict]:
        rows = self.db.query(
            "SELECT id,label,created_at FROM vault_entries WHERE person_id=? "
            "ORDER BY id DESC", (person_id,))
        return [{"id": r[0], "label": r[1], "created_at": r[2]} for r in rows]

    def vault_get(self, person_id: str, entry_id: int,
                  passphrase: str) -> str:
        row = self.db.query_one(
            "SELECT ciphertext FROM vault_entries WHERE id=? AND person_id=?",
            (entry_id, person_id))
        if not row:
            raise ValueError("No vault entry with that number for you.")
        return decrypt_with_passphrase(passphrase, row[0])

    def vault_delete(self, person_id: str, entry_id: int) -> bool:
        cur = self.db.execute(
            "DELETE FROM vault_entries WHERE id=? AND person_id=?",
            (entry_id, person_id))
        return cur.rowcount > 0

    # -- approvals -------------------------------------------------------------
    def request_approval(self, person_id: str, action: str,
                         detail: str = "") -> int:
        return self.db.insert(
            "INSERT INTO approvals (person_id,action,detail,created_at) "
            "VALUES (?,?,?,?)",
            (person_id, action.strip()[:200], detail.strip()[:2000], time.time()))

    def list_approvals(self, person_id: str) -> list[dict]:
        rows = self.db.query(
            "SELECT id,action,detail,status,created_at FROM approvals "
            "WHERE person_id=? ORDER BY id DESC LIMIT 100", (person_id,))
        return [{"id": r[0], "action": r[1], "detail": r[2], "status": r[3],
                 "created_at": r[4]} for r in rows]

    def decide_approval(self, person_id: str, approval_id: int,
                        approve: bool) -> bool:
        cur = self.db.execute(
            "UPDATE approvals SET status=?, decided_at=? WHERE id=? "
            "AND person_id=? AND status='pending'",
            ("approved" if approve else "rejected", time.time(),
             approval_id, person_id))
        return cur.rowcount > 0

    # -- connectors (per-user OAuth scaffolding) ------------------------------
    PROVIDERS = {
        "google": {
            "auth": "https://accounts.google.com/o/oauth2/v2/auth",
            "token": "https://oauth2.googleapis.com/token",
            "scopes": ("openid email "
                       "https://www.googleapis.com/auth/gmail.readonly "
                       "https://www.googleapis.com/auth/calendar.readonly "
                       "https://www.googleapis.com/auth/contacts.readonly"),
            "client_id_env": "GOOGLE_OAUTH_CLIENT_ID",
            "client_secret_env": "GOOGLE_OAUTH_CLIENT_SECRET",
        },
        "microsoft": {
            "auth": "https://login.microsoftonline.com/common/oauth2/v2.0/authorize",
            "token": "https://login.microsoftonline.com/common/oauth2/v2.0/token",
            "scopes": "openid email offline_access Mail.Read Calendars.Read Contacts.Read",
            "client_id_env": "MICROSOFT_OAUTH_CLIENT_ID",
            "client_secret_env": "MICROSOFT_OAUTH_CLIENT_SECRET",
        },
    }

    def connector_status(self, person_id: str) -> dict:
        rows = self.db.query(
            "SELECT provider,account,scopes,created_at FROM connectors "
            "WHERE person_id=?", (person_id,))
        connected = [{"provider": r[0], "account": r[1], "scopes": r[2],
                      "created_at": r[3]} for r in rows]
        configured = {
            name: bool(os.environ.get(cfg["client_id_env"]))
            for name, cfg in self.PROVIDERS.items()}
        return {"connected": connected, "providers_configured": configured,
                "note": ("Each person connects only their own account. "
                         "Nothing is connected until they complete OAuth.")}

    def connector_connect_url(self, person_id: str, provider: str,
                              redirect_uri: str) -> str:
        cfg = self.PROVIDERS.get(provider)
        if not cfg:
            raise ValueError("Unknown connector provider.")
        client_id = os.environ.get(cfg["client_id_env"], "")
        if not client_id:
            raise ValueError(
                f"{provider} connector is not configured on this server "
                f"yet ({cfg['client_id_env']} missing).")
        state = secrets.token_urlsafe(24)
        self.db.insert(
            "INSERT INTO oauth_states (person_id,provider,state,created_at) "
            "VALUES (?,?,?,?)", (person_id, provider, state, time.time()))
        params = {"client_id": client_id, "redirect_uri": redirect_uri,
                  "response_type": "code", "scope": cfg["scopes"],
                  "state": state, "access_type": "offline", "prompt": "consent"}
        return cfg["auth"] + "?" + urllib.parse.urlencode(params)

    def connector_callback(self, provider: str, code: str, state: str,
                           redirect_uri: str, opener=None) -> dict:
        row = self.db.query_one(
            "SELECT person_id FROM oauth_states WHERE state=? AND provider=?",
            (state, provider))
        if not row:
            raise ValueError("OAuth state does not match. Start again.")
        person_id = row[0]
        self.db.execute("DELETE FROM oauth_states WHERE state=?", (state,))
        cfg = self.PROVIDERS[provider]
        data = urllib.parse.urlencode({
            "code": code, "client_id": os.environ.get(cfg["client_id_env"], ""),
            "client_secret": os.environ.get(cfg["client_secret_env"], ""),
            "redirect_uri": redirect_uri,
            "grant_type": "authorization_code"}).encode()
        req = urllib.request.Request(
            cfg["token"], data=data,
            headers={"Content-Type": "application/x-www-form-urlencoded"})
        open_fn = opener or urllib.request.urlopen
        with open_fn(req, timeout=30) as resp:
            tokens = json.loads(resp.read().decode())
        if "access_token" not in tokens:
            raise ValueError("Provider did not return an access token.")
        cipher = _server_encrypt(json.dumps(tokens))
        cid = self.db.insert(
            "INSERT INTO connectors (person_id,provider,account,token_cipher,"
            "scopes,created_at) VALUES (?,?,?,?,?,?)",
            (person_id, provider, "", cipher, cfg["scopes"], time.time()))
        return {"id": cid, "provider": provider, "person_id": person_id}

    def connector_disconnect(self, person_id: str, provider: str) -> bool:
        cur = self.db.execute(
            "DELETE FROM connectors WHERE person_id=? AND provider=?",
            (person_id, provider))
        return cur.rowcount > 0

    # -- consolidation ---------------------------------------------------------
    def save_consolidation(self, person_id: str, summary: str) -> int:
        return self.db.insert(
            "INSERT INTO consolidations (person_id,summary,created_at) "
            "VALUES (?,?,?)", (person_id, summary[:8000], time.time()))

    def latest_consolidation(self, person_id: str) -> dict | None:
        row = self.db.query_one(
            "SELECT id,summary,created_at FROM consolidations "
            "WHERE person_id=? ORDER BY id DESC LIMIT 1", (person_id,))
        return ({"id": row[0], "summary": row[1], "created_at": row[2]}
                if row else None)

    def status(self) -> dict:
        return {
            "storage": self.db.kind,
            "durable": self.db.durable,
            "push_configured": bool(os.environ.get("VAPID_PRIVATE_KEY")),
            "vapid_public_key": os.environ.get("VAPID_PUBLIC_KEY", ""),
            "connector_encryption": bool(
                os.environ.get("CONNECTOR_ENCRYPTION_KEY")),
        }
