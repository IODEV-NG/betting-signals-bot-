"""Offline tests with made-up data: python -m unittest"""
import io
import json
import os
import unittest
from contextlib import redirect_stdout
from unittest import mock
from urllib.error import URLError
from urllib.parse import parse_qs

import bot
import model

os.environ["COMPETITIONS"] = "PL"

NOW = 1_800_000_000          # any fixed time
KICKOFF = NOW + 3600


def iso(ts):
    return bot.iso(ts)


def fixture(fid, home, away, goals=(None, None), status="FINISHED", ts=NOW - 86400,
            names=None):
    home_name, away_name = names or (f"Team{home}", f"Team{away}")
    return {
        "id": fid, "utcDate": iso(ts), "status": status,
        "homeTeam": {"id": home, "name": home_name},
        "awayTeam": {"id": away, "name": away_name},
        "score": {"fullTime": {"home": goals[0], "away": goals[1]}},
    }


def history():
    games = [fixture(i, 1, 3, (3, 1)) for i in range(1, 7)]
    games += [fixture(i, 4, 2, (2, 1)) for i in range(7, 13)]
    return games


def load(games):
    db = bot.connect(":memory:")
    bot.sync_fixtures(db, get=lambda *a, **k: {"matches": games})
    return db


def outcome(name, price, point=None):
    return {"name": name, "price": price, "point": point}


def event(eid, home, away, ts=KICKOFF):
    return {"id": eid, "commence_time": iso(ts), "home_team": home, "away_team": away}


class ModelTests(unittest.TestCase):
    def test_probabilities_add_up(self):
        p = model.market_probs(1.6, 1.1)
        self.assertAlmostEqual(p["1X"] + p["X2"] + p["12"], 2.0)
        self.assertTrue(0 < p["Over 1.5"] < 1)

    def test_too_little_history(self):
        self.assertIsNone(model.expected_goals([(1, 2, 1, 0)], 1, 2))

    def test_filters(self):
        self.assertIsNone(model.best_pick({"1X": 0.69}, {"1X": 1.5}))  # unlikely
        self.assertIsNone(model.best_pick({"1X": 0.90}, {"1X": 1.05}))  # short odds
        self.assertIsNone(model.best_pick({"1X": 0.90}, {"1X": 2.00}))  # suspicious

    def test_never_claims_certainty(self):
        # the away side has not scored in its five away games
        results = [(1, 3, 2, 0)] * 5 + [(4, 2, 2, 0)] * 5 + [(5, 6, 1, 1)] * 10
        xg = model.expected_goals(results, 1, 2)
        self.assertGreater(xg[1], 0)
        self.assertLess(model.market_probs(*xg)["1X"], 1.0)

    def test_shown_probability_is_capped(self):
        pick = model.best_pick({"1X": 0.999}, {"1X": 1.10})
        self.assertEqual(pick["prob"], model.MAX_PROB)

    def test_rejects_bad_value(self):
        # odds of 1.10 need about 91% to break even
        self.assertIsNone(model.best_pick({"1X": 0.70}, {"1X": 1.10}))
        self.assertIsNotNone(model.best_pick({"1X": 0.80}, {"1X": 1.30}))

    def test_settle(self):
        self.assertTrue(model.settle("Over 1.5", 1, 1))
        self.assertFalse(model.settle("X2", 1, 0))
        self.assertFalse(model.settle("12", 2, 2))


class PipelineTests(unittest.TestCase):
    def upcoming(self):
        db = load(history() + [fixture(99, 1, 2, status="TIMED", ts=KICKOFF)])
        bot.make_picks(db, {99: {"Over 1.5": 1.25}}, now=NOW)
        return db

    def stored_odds(self, db):
        return [odds for (odds,) in db.execute("SELECT odds FROM picks")]

    def test_pick_then_result_posted_once(self):
        db = self.upcoming()
        sent = []
        sender = lambda text: sent.append(text) or True
        bot.post_picks(db, NOW, sender)
        bot.post_picks(db, NOW, sender)
        self.assertEqual(len(sent), 1)
        self.assertIn("Over 1.5 goals", sent[0])

        done = history() + [fixture(99, 1, 2, (2, 1), ts=KICKOFF)]
        bot.sync_fixtures(db, get=lambda *a, **k: {"matches": done})
        bot.post_results(db, sender)
        bot.post_results(db, sender)
        self.assertEqual(len(sent), 2)
        self.assertIn("WON", sent[1])

    def test_postponed_match_is_void(self):
        db = self.upcoming()
        sent = []
        sender = lambda text: sent.append(text) or True
        bot.post_picks(db, NOW, sender)
        off = [fixture(99, 1, 2, status="POSTPONED", ts=KICKOFF)]
        bot.sync_fixtures(db, get=lambda *a, **k: {"matches": off})
        bot.post_results(db, sender)
        self.assertIn("VOID", sent[1])

    def test_shown_percentage_never_rounds_into_the_next_level(self):
        db = self.upcoming()
        db.execute("UPDATE picks SET prob=0.848")
        sent = []
        bot.post_picks(db, NOW, lambda text: sent.append(text) or True)
        self.assertIn("Strong (84% estimated)", sent[0])

    def test_dry_run_leaves_pick_unposted(self):
        db = self.upcoming()
        bot.post_picks(db, NOW, lambda text: False)
        self.assertEqual(db.execute("SELECT posted FROM picks").fetchone(), (0,))

    def test_unposted_pick_takes_new_odds(self):
        db = self.upcoming()
        bot.make_picks(db, {99: {"Over 1.5": 1.22}}, now=NOW)
        self.assertEqual(self.stored_odds(db), [1.22])

    def test_unposted_pick_dropped_when_it_no_longer_passes(self):
        db = self.upcoming()
        bot.make_picks(db, {99: {"Over 1.5": 1.01}}, now=NOW)
        self.assertEqual(self.stored_odds(db), [])

    def test_unposted_pick_dropped_when_odds_disappear(self):
        db = self.upcoming()
        bot.make_picks(db, {}, now=NOW)
        self.assertEqual(self.stored_odds(db), [])

    def test_posted_pick_keeps_its_odds(self):
        db = self.upcoming()
        bot.post_picks(db, NOW, lambda text: True)
        bot.make_picks(db, {99: {"Over 1.5": 1.22}}, now=NOW)
        self.assertEqual(self.stored_odds(db), [1.25])


class SendTests(unittest.TestCase):
    def send(self, *outcomes):
        """Run bot.send against a stand-in Telegram; returns (sent?, attempts)."""
        env = {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c"}
        with mock.patch.dict(os.environ, env), mock.patch("bot.time.sleep"), \
                mock.patch("bot.urlopen", side_effect=outcomes) as urlopen, \
                redirect_stdout(io.StringIO()):
            return bot.send("hello"), urlopen.call_count

    def ok(self):
        return io.BytesIO(b'{"ok": true}')

    def test_retries_when_the_connection_drops(self):
        self.assertEqual(self.send(URLError("reset"), self.ok()), (True, 2))

    def test_gives_up_after_three_attempts_without_crashing(self):
        self.assertEqual(self.send(*[URLError("reset")] * 3), (False, 3))

    def test_no_retry_when_the_message_may_have_arrived(self):
        # a timeout while waiting for the reply: retrying could post it twice
        self.assertEqual(self.send(TimeoutError(), self.ok()), (False, 1))


class ButtonTests(unittest.TestCase):
    def sent_body(self, function, **env):
        env = {"TELEGRAM_BOT_TOKEN": "t", "TELEGRAM_CHAT_ID": "c", **env}
        with mock.patch.dict(os.environ, env), \
                mock.patch("bot.urlopen",
                           return_value=io.BytesIO(b'{"ok": true}')) as urlopen:
            function("hello")
        return parse_qs(urlopen.call_args.kwargs["data"].decode())

    def buttons(self, body):
        return [(b["text"], b["url"])
                for row in json.loads(body["reply_markup"][0])["inline_keyboard"]
                for b in row]

    def test_pick_has_a_button_for_each_site(self):
        body = self.sent_body(bot.send_pick, SPORTY_URL="https://sporty.example",
                              ONEXBET_URL="https://onex.example")
        self.assertEqual(self.buttons(body), [("SportyBet", "https://sporty.example"),
                                              ("1xBet", "https://onex.example")])

    def test_empty_link_hides_that_button(self):
        body = self.sent_body(bot.send_pick, SPORTY_URL="https://sporty.example",
                              ONEXBET_URL="")
        self.assertEqual(self.buttons(body), [("SportyBet", "https://sporty.example")])

    def test_results_have_no_buttons(self):
        self.assertNotIn("reply_markup", self.sent_body(bot.send))


class OddsTests(unittest.TestCase):
    def parse(self, *markets):
        data = {"home_team": "Arsenal", "away_team": "Chelsea",
                "bookmakers": [{"markets": [
                    {"key": key, "outcomes": outcomes} for key, outcomes in markets]}]}
        return bot.parse_odds(data)

    def test_over_one_and_a_half_only(self):
        self.assertEqual(self.parse(("alternate_totals", [
            outcome("Over", 1.30, 1.5), outcome("Under", 3.4, 1.5),
            outcome("Over", 1.9, 2.5)])), {"Over 1.5": 1.30})

    def test_double_chance_and_never_either_team(self):
        self.assertEqual(self.parse(("double_chance", [
            outcome("Arsenal or Draw", 1.2), outcome("Draw or Chelsea", 2.1),
            outcome("Arsenal or Chelsea", 1.3)])), {"1X": 1.2, "X2": 2.1})

    def test_names_match_across_providers(self):
        db = load([
            fixture(1, 10, 11, status="TIMED", ts=KICKOFF,
                    names=("Manchester United FC", "FC Internazionale Milano")),
            fixture(2, 12, 13, status="TIMED", ts=KICKOFF,
                    names=("Manchester City FC", "Club Atlético de Madrid")),
        ])
        find = lambda e: bot.find_fixture(db, "PL", e, NOW)
        self.assertEqual(find(event("a", "Manchester United", "Inter Milan")), 1)
        self.assertEqual(find(event("b", "Manchester City", "Atletico Madrid")), 2)
        self.assertIsNone(find(event("c", "Manchester City", "Inter Milan")))
        self.assertIsNone(find(event("d", "Manchester United", "Inter Milan",
                                     ts=KICKOFF + 86400)))

    def test_odds_are_only_requested_for_known_matches(self):
        db = load([fixture(1, 10, 11, status="TIMED", ts=KICKOFF,
                           names=("Arsenal FC", "Chelsea FC"))])
        asked = []

        def get(path, **params):
            asked.append(path)
            if path.endswith("/events"):
                return [event("known", "Arsenal", "Chelsea"),
                        event("other", "Leeds", "Everton")]
            return {"home_team": "Arsenal", "away_team": "Chelsea", "bookmakers": [
                {"markets": [{"key": "double_chance",
                              "outcomes": [outcome("Arsenal or Draw", 1.2)]}]}]}

        self.assertEqual(bot.fetch_odds(db, "2027-01-15", NOW, get), {1: {"1X": 1.2}})
        self.assertEqual(asked, ["sports/soccer_epl/events",
                                 "sports/soccer_epl/events/known/odds"])


if __name__ == "__main__":
    unittest.main()
