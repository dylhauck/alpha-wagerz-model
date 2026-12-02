import unittest
from model.nhl.outcome_probabilities import outcome_probabilities, period_outcome_probabilities


class PeriodProbabilityTests(unittest.TestCase):
    def test_three_way_and_draw_no_bet(self):
        p = period_outcome_probabilities(.925, .755, 6)
        self.assertAlmostEqual(p["away_win_probability"] + p["home_win_probability"] + p["tie_probability"], 1, places=7)
        self.assertGreater(p["tie_probability"], 0)
        self.assertGreater(p["away_win_probability"], p["home_win_probability"])
        self.assertAlmostEqual(p["away_moneyline_probability"] + p["home_moneyline_probability"], 1, places=7)
        self.assertAlmostEqual(p["away_moneyline_probability"], p["away_win_probability"] / (1 - p["tie_probability"]), places=7)

    def test_distributions_and_symmetry(self):
        p = period_outcome_probabilities(1, 1, 5)
        self.assertAlmostEqual(p["away_moneyline_probability"], .5)
        self.assertAlmostEqual(sum(p["goal_difference_probabilities"]), 1)
        self.assertAlmostEqual(sum(p["total_goal_probabilities"]), 1)
        self.assertAlmostEqual(p["goal_difference_probabilities"][24], p["tie_probability"], places=7)
        self.assertAlmostEqual(p["goal_difference_probabilities"][23], p["goal_difference_probabilities"][25])
        self.assertAlmostEqual(p["total_goal_probabilities"][0], .1353352832366)

    def test_insufficient_data(self):
        for args in [(1, 1, 4), (None, 1, 10), (float("nan"), 1, 10), (0, 1, 10)]:
            self.assertIsNone(period_outcome_probabilities(*args))

    def test_full_game_unchanged(self):
        p = outcome_probabilities(3, 3, 5)
        self.assertAlmostEqual(p["away_win_probability"], .5)
        self.assertAlmostEqual(p["home_win_probability"], .5)


if __name__ == "__main__":
    unittest.main()
