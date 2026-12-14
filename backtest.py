"""Replay past seasons to see how often each level really wins.

Usage: python backtest.py

Past seasons come from API-Football (its free plan covers 2022-2024) and are
kept in history.db, so API_FOOTBALL_KEY is only needed for the first run.
Each match is predicted from earlier results in the same league and season only.
There are no past odds, so the odds filters are not applied and this says
nothing about profit.
"""
import os
import time
from urllib.parse import urlencode

import bot
import model

SEASONS = (2022, 2023, 2024)
LEAGUES = (39, 140, 135)  # Premier League, La Liga, Serie A
MATCH_LENGTH = 3 * 3600  # a result is only known once the match has finished


def replay(matches):
    """matches: (league, season, kickoff, home_id, away_id, home_goals, away_goals).

    Returns (market, estimate, won) for every market of every predictable match.
    """
    rows = []
    history = {}
    for league, year, kickoff, home, away, hg, ag in sorted(matches, key=lambda m: m[2]):
        played = history.setdefault((league, year), [])
        known = [r for start, r in played if start + MATCH_LENGTH <= kickoff]
        xg = model.expected_goals(known, home, away)
        if xg:
            for market, prob in model.market_probs(*xg).items():
                rows.append((market, min(prob, model.MAX_PROB),
                             model.settle(market, hg, ag)))
        played.append((kickoff, (home, away, hg, ag)))
    return rows


def summarise(rows):
    """Returns (table, base): table rows are (market, level, count, estimate,
    actual); base is each market's win rate over all predicted matches."""
    groups, everything = {}, {}
    for market, prob, won in rows:
        everything.setdefault(market, []).append(won)
        if model.level(prob):
            groups.setdefault((market, model.level(prob)), []).append((prob, won))
    order = ["Banker", "Strong", "Fair"]
    table = [
        (market, name, len(g), sum(p for p, _ in g) / len(g),
         sum(w for _, w in g) / len(g))
        for (market, name), g in sorted(
            groups.items(), key=lambda x: (x[0][0], order.index(x[0][1])))
    ]
    base = {market: sum(w) / len(w) for market, w in everything.items()}
    return table, base


def api_football_get(path, **params):
    data = bot.get_json(
        f"https://v3.football.api-sports.io/{path}?{urlencode(params)}",
        {"x-apisports-key": os.environ["API_FOOTBALL_KEY"]})
    time.sleep(float(os.environ.get("API_DELAY", "7")))
    if data.get("errors"):  # the API reports errors with HTTP 200
        raise RuntimeError(f"API-Football: {data['errors']}")
    return data


def fetch_season(db, year, get=api_football_get):
    for league in LEAGUES:
        for f in get("fixtures", league=league, season=year)["response"]:
            fx, teams, score = f["fixture"], f["teams"], f["score"]["fulltime"]
            db.execute(
                "INSERT OR REPLACE INTO fixtures VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (fx["id"], league, year, fx["timestamp"], fx["status"]["short"],
                 teams["home"]["id"], teams["away"]["id"],
                 teams["home"]["name"], teams["away"]["name"],
                 score["home"], score["away"]))
    db.commit()


def load_matches(db, get=api_football_get):
    """Past seasons are fetched once and kept in the database."""
    for year in SEASONS:
        if not db.execute("SELECT 1 FROM fixtures WHERE season=?", (year,)).fetchone():
            fetch_season(db, year, get)
    return db.execute(
        "SELECT league, season, kickoff, home_id, away_id, home_goals, away_goals "
        "FROM fixtures WHERE status IN ('FT','AET','PEN') "
        "AND home_goals IS NOT NULL").fetchall()


def main():
    bot.load_env()
    matches = load_matches(bot.connect("history.db"))
    table, base = summarise(replay(matches))
    print(f"{len(matches)} finished matches\n")
    print(f"{'Market':<9}{'Level':<8}{'Picks':>6}{'Estimate':>10}{'Actual':>8}"
          f"{'All matches':>13}")
    for market, name, count, estimate, actual in table:
        print(f"{market:<9}{name:<8}{count:>6}{estimate:>10.0%}{actual:>8.0%}"
              f"{base[market]:>13.0%}")


if __name__ == "__main__":
    main()
