import os
import tempfile
import time
import unittest
from pathlib import Path

from dovaria_ai.agent import DovariaAI
from dovaria_ai.memory_store import MemoryStore
from dovaria_ai.platform import (Database, Platform, _db_url_variants,
                                _derive_vapid_public,
                                _generate_vapid_keypair,
                                _sanitize_db_error)
from dovaria_ai.tasks import TaskStore


def make_platform():
    tmp = tempfile.mkdtemp()
    return Platform(Database(Path(tmp) / "p.db")), tmp


class PlatformTests(unittest.TestCase):
    def setUp(self):
        self.platform, self.tmp = make_platform()

    def test_auth_and_guest_merge(self):
        memory = MemoryStore(Path(self.tmp) / "m.db")
        tasks = TaskStore(Path(self.tmp) / "t.db")
        memory.remember("guest1", "fact", "Likes tea")
        tasks.add("guest1", "Ship it")
        user = self.platform.register("a@example.com", "password123", "A")
        user2, token = self.platform.login("a@example.com", "password123")
        self.assertEqual(user["person_id"], user2["person_id"])
        self.assertEqual(self.platform.user_for_token(token)["email"],
                         "a@example.com")
        moved = self.platform.merge_guest("guest1", user["person_id"],
                                          memory=memory, tasks=tasks)
        self.assertEqual(moved["memories"], 1)
        self.assertEqual(memory.recall(user["person_id"])[0]["text"],
                         "Likes tea")
        with self.assertRaises(ValueError):
            self.platform.login("a@example.com", "wrong-password")

    def test_vault_roundtrip_and_wrong_passphrase(self):
        vid = self.platform.vault_put("u_1", "api key", "secret-value",
                                      "correct horse")
        self.assertEqual(
            self.platform.vault_get("u_1", vid, "correct horse"),
            "secret-value")
        with self.assertRaises(ValueError):
            self.platform.vault_get("u_1", vid, "wrong horse!!")
        self.assertNotIn("secret", str(self.platform.vault_list("u_1")))

    def test_rooms_isolation(self):
        room = self.platform.create_room("u_1", "Team")
        self.platform.post_room(room["id"], "u_1", "hello")
        with self.assertRaises(ValueError):
            self.platform.room_messages(room["id"], "u_2")
        self.platform.join_room("u_2", room["invite_code"])
        msgs = self.platform.room_messages(room["id"], "u_2")
        self.assertEqual(msgs[0]["text"], "hello")

    def test_jobs_feed_ideas_tracking_approvals(self):
        jid = self.platform.schedule_job("u_1", "reminder",
                                         {"title": "x"}, time.time() - 1)
        due = self.platform.due_jobs()
        self.assertEqual(due[0]["id"], jid)
        self.platform.finish_job(due[0], "done")
        self.assertEqual(self.platform.due_jobs(), [])
        self.platform.add_feed("u_1", "Item", "body")
        self.platform.add_idea("u_1", "Idea")
        self.platform.add_tracking("u_1", "Parcel")
        self.assertEqual(len(self.platform.list_simple("feed_items", "u_1")), 1)
        self.assertEqual(len(self.platform.list_simple("ideas", "u_1")), 1)
        self.assertEqual(len(self.platform.list_simple("tracking", "u_1")), 1)
        aid = self.platform.request_approval("u_1", "send email")
        self.assertTrue(self.platform.decide_approval("u_1", aid, True))
        self.assertFalse(self.platform.decide_approval("u_1", aid, True))

    def test_push_self_configures_vapid(self):
        for var in ("VAPID_PRIVATE_KEY", "VAPID_PUBLIC_KEY"):
            os.environ.pop(var, None)
        platform, _ = make_platform()
        status = platform.status()
        self.assertTrue(status["push_configured"])
        self.assertEqual(status["vapid_key_source"], "database")
        self.assertEqual(len(status["vapid_public_key"]), 87)
        # No subscription yet is the honest blocker, not missing keys.
        result = platform.send_push("u_1", "t", "b")
        self.assertEqual(result["sent"], 0)
        self.assertIn("no push subscription", result["reason"])

    def test_vapid_and_connector_keys_persist_across_restart(self):
        for var in ("VAPID_PRIVATE_KEY", "VAPID_PUBLIC_KEY",
                    "CONNECTOR_ENCRYPTION_KEY"):
            os.environ.pop(var, None)
        first = Platform(Database(Path(self.tmp) / "shared.db"))
        second = Platform(Database(Path(self.tmp) / "shared.db"))
        self.assertEqual(first.vapid_private, second.vapid_private)
        self.assertEqual(first.vapid_public, second.vapid_public)
        self.assertEqual(first.connector_key, second.connector_key)
        self.assertEqual(second.status()["connector_key_source"],
                         "database")
        # Secrets never leak through status.
        blob = str(second.status())
        self.assertNotIn(second.vapid_private, blob)
        self.assertNotIn(second.connector_key, blob)
        # Connector encryption round-trips with the generated key.
        cipher = second._server_encrypt("token-value")
        self.assertEqual(first._server_decrypt(cipher), "token-value")

    def test_vapid_keypair_format_and_derive(self):
        private, public = _generate_vapid_keypair()
        self.assertEqual(len(public), 87)
        self.assertEqual(_derive_vapid_public(private), public)

    def test_connector_status_honest(self):
        status = self.platform.connector_status("u_1")
        self.assertEqual(status["connected"], [])
        with self.assertRaises(ValueError):
            self.platform.connector_connect_url(
                "u_1", "google", "https://example.com/cb")


class AgentAll5Tests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp()
        platform, _ = make_platform()
        self.agent = DovariaAI(
            memory=MemoryStore(Path(self.tmp) / "m.db"),
            tasks=TaskStore(Path(self.tmp) / "t.db"),
            platform=platform)

    def test_feed_idea_room_commands(self):
        self.assertIn("added", self.agent.talk("p1", "add idea: solar lamp")["reply"])
        self.assertIn("solar lamp", self.agent.talk("p1", "my ideas")["reply"])
        room = self.agent.talk("p1", "create room: Builders")["reply"]
        self.assertIn("Invite code", room)

    def test_code_refusal_and_consolidation(self):
        self.assertIn("No arbitrary shell",
                      self.agent.talk("p1", "run shell rm -rf /")["reply"])
        self.agent.talk("p1", "remember that I like tea")
        out = self.agent.talk("p1", "consolidate memory")
        self.assertEqual(out["route"], "consolidation")

    def test_video_honest_without_key(self):
        os.environ.pop("POLLINATIONS_API_KEY", None)
        out = self.agent.talk("p1", "make a video of a tower")
        self.assertIn("POLLINATIONS_API_KEY", out["reply"])


if __name__ == "__main__":
    unittest.main()


class StorageFallbackTests(unittest.TestCase):
    def test_neon_url_variants_strip_channel_binding(self):
        url = ("postgresql://owner:s3cret@ep-x-pooler.us-east-2.aws."
               "neon.tech/neondb?sslmode=require&channel_binding=require"
               "&options=endpoint%3Dep-x")
        variants = _db_url_variants(url)
        self.assertEqual(variants[0], url)
        self.assertTrue(any("channel_binding" not in v
                            and "options=" not in v
                            and "sslmode=require" in v
                            for v in variants[1:]))
        no_ssl = _db_url_variants(
            "postgresql://u:p@ep-x-pooler.aws.neon.tech/db"
            "?channel_binding=require")
        self.assertTrue(any("sslmode=require" in v for v in no_ssl))

    def test_sanitize_db_error_redacts_secret(self):
        url = ("postgresql://owner:s3cret@ep-x-pooler.aws.neon.tech/"
               "neondb?sslmode=require")
        err = _sanitize_db_error(
            Exception(f"could not connect to {url} password=s3cret"), url)
        self.assertNotIn("s3cret", err)
        self.assertNotIn("neon.tech", err)
        self.assertNotIn("owner", err)

    def test_fake_database_url_falls_back_with_storage_error(self):
        tmp = tempfile.mkdtemp()
        os.environ["DATABASE_CONNECT_TIMEOUT"] = "1"
        try:
            db = Database(Path(tmp) / "fallback.db",
                          url="postgresql://owner:s3cret@127.0.0.1:1/"
                              "neondb?sslmode=require"
                              "&channel_binding=require")
        finally:
            os.environ.pop("DATABASE_CONNECT_TIMEOUT", None)
        # Fallback still works, but the failure is visible and clean.
        self.assertEqual(db.kind, "sqlite")
        self.assertFalse(db.durable)
        self.assertTrue(db.storage_error)
        self.assertNotIn("s3cret", db.storage_error)
        self.assertNotIn("127.0.0.1", db.storage_error)
        platform = Platform(db)
        status = platform.status()
        self.assertEqual(status["storage_error"], db.storage_error)
        self.assertFalse(status["durable"])
