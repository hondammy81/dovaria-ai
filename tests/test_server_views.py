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

    def test_light_warm_background(self):
        page = server.PAGE
        self.assertIn("--ink:#faf3ea", page)
        self.assertIn("--text:#2b1d12", page)
        self.assertIn('content="#faf3ea"', page)
        self.assertNotIn("rgba(13,17,23", page)

    def test_reference_layout_own_identity(self):
        page = server.PAGE
        for marker in ['id="menubtn"', 'class="avatar" id="avatar"',
                       'class="namepill">Dovaria AI', 'id="callbtn"',
                       'id="giftbtn"', 'placeholder="Message"',
                       "emberFloat", "emberBlink", "Hey, I\\'m Dovaria AI",
                       "nav a[data-view=search]"]:
            self.assertIn(marker, page)
        self.assertIn(".me{background:linear-gradient(145deg,#1a8cff", page)
        self.assertIn(".ai{background:#2e2a26", page)

    def test_mobile_fit_390(self):
        page = server.PAGE
        # iOS zoom guard: inputs at 16px on mobile, composer always.
        self.assertIn("input,textarea,select{font-size:16px}", page)
        self.assertIn("#composer textarea{flex:1 1 auto;min-width:0", page)
        # Nav fits 390px: nine equal cells, no horizontal scroll.
        self.assertIn("nav a{flex:1 1 0;min-width:0", page)
        self.assertIn("overflow:hidden;gap:2px", page)
        self.assertNotIn("overflow-x:auto", page)
        # Composer and main cannot be pushed off screen.
        self.assertIn("main{position:relative;z-index:1;flex:1 1 auto;"
                      "display:flex;flex-direction:column;min-width:0;"
                      "min-height:0}", page)
        self.assertIn("#composer{flex:0 0 auto", page)
        self.assertIn("touch-action:pan-y", page)
        self.assertIn("pointer-events:none", page)
        # No keyboard pop on phones after Enter.
        self.assertIn("if(window.innerWidth>680)inp.focus()", page)

if __name__ == "__main__":
    unittest.main()
