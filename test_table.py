import unittest
import random
from unittest.mock import patch
import server as table


class TableTest(unittest.TestCase):
    def setUp(self):
        rng = patch.object(table, "RNG", random.Random(36))
        rng.start()
        self.addCleanup(rng.stop)
        table.initialize()
        self.s = table.S

    def test_deal_and_hidden_cards(self):
        data = table.public()
        self.assertEqual(data["to_act"], 0)
        self.assertEqual(data["to_call"], 2)
        self.assertEqual(data["pot"], 3)
        self.assertNotIn("deck", data)
        self.assertEqual([len(p["hole"]) for p in data["players"]], [2] + [0] * 7)
        cards = self.s["deck"] + sum((p["hole"] for p in self.s["players"]), [])
        self.assertEqual(len(set(cards)), 52)

    def test_hand_rank(self):
        wheel = table.score("As 2s 3c 4h 5c".split())
        self.assertEqual(wheel, (4, 5))
        self.assertGreater(table.score("2d 3c 4h 5s 6c".split()), wheel)
        self.assertEqual(table.score("Ah Kh Qh Jh Th 2d 3d".split()), (8, 14))

    def test_illegal_actions(self):
        for action in [(1, "call"), (0, "raise", 3), (0, "raise", 201), (0, "other")]:
            with self.assertRaises(ValueError):
                table.act(*action)
        with self.assertRaises(ValueError):
            table.next_hand()
        self.assertEqual(self.s["pot"], 3)

    def test_side_pot_and_refund(self):
        self.s.update(board="2d 5s 6h 8c Th".split(), pot=180)
        for i, p in enumerate(self.s["players"]):
            p.update(folded=i>=3, stack=0, total_contribution=0)
        for p, bet, hand in zip(self.s["players"], [30, 60, 90], ["Ac As", "Kc Ks", "Qc Qs"]):
            p.update(total_contribution=bet, hole=hand.split())
        table.settle()
        self.assertEqual([p["stack"] for p in self.s["players"][:3]], [90, 60, 30])

    def test_showdown_and_button_rotation(self):
        for _ in range(32):
            table.act(self.s["to_act"], "call")
        self.assertTrue(self.s["complete"])
        self.assertEqual(len(self.s["board"]), 5)
        self.assertEqual(sum(p["stack"] for p in self.s["players"]), 1600)
        table.next_hand()
        self.assertEqual(self.s["button_seat"], 6)
        self.assertEqual(self.s["hand_number"], 2)

    def test_automated_opponents(self):
        for _ in range(120):
            if self.s["complete"]:
                break
            i = self.s["to_act"]
            table.act(i, * (("call", 0) if i == 0 else table.bot(i)))
        self.assertTrue(self.s["complete"])
        self.assertEqual(sum(p["stack"] for p in self.s["players"]), 1600)


if __name__ == "__main__":
    unittest.main()
