import unittest
from dovaria_ai import server

class ViewQualityTests(unittest.TestCase):
    def test_page_carries_tower_inside_and_every_section(self):
        page = server.PAGE
        for marker in ["body:before", "/tower.webp", "Awake in the tower",
                       "showFeed", "showIdeas", "showGoals", "showMemory",
                       "showRooms", "showAccount", "showCaps", "showSearch",
                       "Generate feed card", "Steer your feed",
                       "Close with proof", "Create a room", "Ask me now"]:
            self.assertIn(marker, page)
        self.assertNotIn("#c9a227", page.lower())  # no gold

    def test_feed_home_and_generate_from_real_data(self):
        person = "test-feed-person"
        server.AGENT.tasks.add(person, "Close the test loop", kind="goal")
        server.PLATFORM.add_idea(person, "Test idea", "worth pushing")
        home = server._feed_home(person)
        self.assertTrue(any(t["title"] == "Close the test loop"
                            for t in home["open_loops"]))
        card = server._generate_feed_card(person, "open loops first")
        self.assertIn("Close the test loop", card["body"])
        self.assertEqual(server._memory_kind(person, "feed_prompt"),
                         "open loops first")

if __name__ == "__main__":
    unittest.main()
