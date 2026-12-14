"""Offline tests for the backtest: python -m unittest"""
import unittest

import backtest

DAY = 86400


def season(games, league=39, year=2024):
    """games: (home, away, home_goals, away_goals), one match per day."""
    return [(league, year, i * DAY, *g) for i, g in enumerate(games)]


# teams 1 and 2 each get five games at home / away before they meet
HISTORY = [(1, 3, 3, 1)] * 5 + [(4, 2, 2, 1)] * 5


class ReplayTests(unittest.TestCase):
    def test_predicts_only_once_there_is_history(self):
        rows = backtest.replay(season(HISTORY + [(1, 2, 0, 0)]))
        self.assertEqual({r[0] for r in rows}, {"Over 1.5", "1X", "X2", "12"})
        self.assertEqual(len(rows), 4)

    def test_does_not_see_the_match_it_predicts(self):
        low = backtest.replay(season(HISTORY + [(1, 2, 0, 0)]))
        high = backtest.replay(season(HISTORY + [(1, 2, 9, 9)]))
        self.assertEqual([r[1] for r in low], [r[1] for r in high])
        self.assertNotEqual([r[2] for r in low], [r[2] for r in high])

    def test_history_does_not_cross_seasons_or_leagues(self):
        meeting = [(39, 2024, 99 * DAY, 1, 2, 1, 0)]
        self.assertEqual(backtest.replay(season(HISTORY, year=2023) + meeting), [])
        self.assertEqual(backtest.replay(season(HISTORY, league=140) + meeting), [])

    def test_summary_compares_estimate_with_actual(self):
        rows = [("1X", 0.90, True), ("1X", 0.86, False), ("1X", 0.50, True)]
        [banker], base = backtest.summarise(rows)
        self.assertEqual(banker[:3], ("1X", "Banker", 2))
        self.assertAlmostEqual(banker[3], 0.88)  # average estimate
        self.assertAlmostEqual(banker[4], 0.50)  # actual win rate
        self.assertAlmostEqual(base["1X"], 2 / 3)  # all matches


if __name__ == "__main__":
    unittest.main()
