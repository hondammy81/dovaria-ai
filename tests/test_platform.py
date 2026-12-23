import os
import tempfile
import time
import unittest
from pathlib import Path

from dovaria_ai.agent import DovariaAI
from dovaria_ai.memory_store import MemoryStore
from dovaria_ai.platform import Database, Platform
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

    def test_push_honest_without_vapid(self):
        os.environ.pop("VAPID_PRIVATE_KEY", None)
        result = self.platform.send_push("u_1", "t", "b")
        self.assertEqual(result["sent"], 0)
        self.assertIn("VAPID", result["reason"])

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
