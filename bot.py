"""Football signals bot.  Usage: python bot.py check | picks | results

Without TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, messages are only printed.
"""
import json
import os
import sqlite3
import sys
import time
from datetime import datetime, timedelta, timezone
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import model

API = "https://v3.football.api-sports.io"
LAGOS = timezone(timedelta(hours=1))
# "Home/Away" (12) is left out: in the backtest it did little better than chance
DOUBLE_CHANCE = {"Home/Draw": "1X", "Draw/Away": "X2"}
LABELS = {
    "Over 1.5": "Over 1.5 goals",
    "1X": "{home} win or draw",
    "X2": "{away} win or draw",
    "12": "Either team to win (no draw)",
}
VOID_STATUSES = {"PST", "CANC", "ABD", "AWD", "WO"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS fixtures(
  id INTEGER PRIMARY KEY, league INTEGER, season INTEGER, kickoff INTEGER,
  status TEXT, home_id INTEGER, away_id INTEGER, home TEXT, away TEXT,
  home_goals INTEGER, away_goals INTEGER);
CREATE TABLE IF NOT EXISTS picks(
  fixture_id INTEGER PRIMARY KEY, market TEXT, prob REAL, odds REAL,
  posted INTEGER DEFAULT 0, result TEXT, reported INTEGER DEFAULT 0);
"""


def load_env(path=".env"):
    if os.path.exists(path):
        with open(path) as f:
            for line in f:
                key, sep, value = line.strip().partition("=")
                if sep and not key.startswith("#"):
                    os.environ.setdefault(key, value)


def connect(path="signals.db"):
    db = sqlite3.connect(path)
    db.executescript(SCHEMA)
    return db


def api_get(path, **params):
    """One API-Football request. Spaced out to respect the per-minute limit."""
    req = Request(f"{API}/{path}?{urlencode(params)}",
                  headers={"x-apisports-key": os.environ["API_FOOTBALL_KEY"]})
    with urlopen(req, timeout=30) as resp:
        data = json.load(resp)
    time.sleep(float(os.environ.get("API_DELAY", "7")))
    if data.get("errors"):  # the API reports errors with HTTP 200
        raise RuntimeError(f"API-Football: {data['errors']}")
    return data


def leagues():
    return [int(x) for x in os.environ.get("LEAGUES", "39,140,135").split(",")]


def season():
    return int(os.environ.get("SEASON", "2026"))


def sync_fixtures(db, get=api_get):
    """One request per league fetches the whole season (history and upcoming)."""
    for league in leagues():
        for f in get("fixtures", league=league, season=season())["response"]:
            fx, teams, score = f["fixture"], f["teams"], f["score"]["fulltime"]
            db.execute(
                "INSERT OR REPLACE INTO fixtures VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (fx["id"], league, season(), fx["timestamp"], fx["status"]["short"],
                 teams["home"]["id"], teams["away"]["id"],
                 teams["home"]["name"], teams["away"]["name"],
                 score["home"], score["away"]))
    db.commit()


def parse_odds(bookmakers):
    """Take the first bookmaker quoting each market."""
    odds = {}
    for bm in bookmakers:
        for bet in bm["bets"]:
            for v in bet["values"]:
                if bet["name"] == "Goals Over/Under" and v["value"] == "Over 1.5":
                    odds.setdefault("Over 1.5", float(v["odd"]))
                elif bet["name"] == "Double Chance" and v["value"] in DOUBLE_CHANCE:
                    odds.setdefault(DOUBLE_CHANCE[v["value"]], float(v["odd"]))
    return odds


def fetch_odds(date, get=api_get):
    found = {}
    for league in leagues():
        page = total = 1
        while page <= total:
            data = get("odds", league=league, season=season(), date=date,
                       timezone="Africa/Lagos", page=page)
            total = data["paging"]["total"]
            for item in data["response"]:
                found[item["fixture"]["id"]] = parse_odds(item["bookmakers"])
            page += 1
    return found


def make_picks(db, odds, now):
    """Save one pick for each upcoming fixture that has odds and passes filters.

    Unposted picks are rebuilt from these odds, so a stale price is never sent.
    """
    db.execute("DELETE FROM picks WHERE posted=0")
    for fid, prices in odds.items():
        row = db.execute(
            "SELECT league, season, home_id, away_id FROM fixtures "
            "WHERE id=? AND status='NS' AND kickoff>?", (fid, now)).fetchone()
        if not row:
            continue
        league, yr, home, away = row
        results = db.execute(
            "SELECT home_id, away_id, home_goals, away_goals FROM fixtures "
            "WHERE league=? AND season=? AND status IN ('FT','AET','PEN') "
            "AND home_goals IS NOT NULL", (league, yr)).fetchall()
        xg = model.expected_goals(results, home, away)
        pick = xg and model.best_pick(model.market_probs(*xg), prices)
        if pick:
            db.execute(
                "INSERT OR IGNORE INTO picks(fixture_id, market, prob, odds) "
                "VALUES (?,?,?,?)", (fid, pick["market"], pick["prob"], pick["odds"]))
    db.commit()


def send(text):
    """Returns True only if the message really went to Telegram."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        print("[dry run]\n" + text + "\n")
        return False
    body = urlencode({"chat_id": chat, "text": text}).encode()
    with urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                 data=body, timeout=30) as resp:
        if not json.load(resp).get("ok"):
            raise RuntimeError("Telegram rejected the message")
    return True


def post_picks(db, now, sender=send):
    rows = db.execute(
        "SELECT p.fixture_id, p.market, p.prob, p.odds, f.home, f.away, f.kickoff "
        "FROM picks p JOIN fixtures f ON f.id=p.fixture_id "
        "WHERE p.posted=0 AND f.status='NS' AND f.kickoff>? ORDER BY f.kickoff",
        (now,)).fetchall()
    if not rows:
        print("No new picks.")
    for fid, market, prob, odds, home, away, kickoff in rows:
        when = datetime.fromtimestamp(kickoff, LAGOS).strftime("%a %d %b, %I:%M %p")
        text = (f"⚽ {home} vs {away}\n{when}\n"
                f"Pick: {LABELS[market].format(home=home, away=away)}\n"
                f"Level: {model.level(prob)} ({prob:.0%} estimated)\n"
                f"Odds: {odds:.2f}\n\nNot guaranteed. 18+ only.")
        if sender(text):
            db.execute("UPDATE picks SET posted=1 WHERE fixture_id=?", (fid,))
            db.commit()


def post_results(db, sender=send):
    """Settle and report only picks that were actually posted."""
    rows = db.execute(
        "SELECT p.fixture_id, p.market, f.status, f.home_goals, f.away_goals, "
        "f.home, f.away FROM picks p JOIN fixtures f ON f.id=p.fixture_id "
        "WHERE p.posted=1 AND p.reported=0").fetchall()
    for fid, market, status, hg, ag, home, away in rows:
        if status in ("FT", "AET", "PEN") and hg is not None:
            result = "won" if model.settle(market, hg, ag) else "cut"
            head = "✅ WON" if result == "won" else "❌ CUT"
            score = f"{home} {hg}-{ag} {away}"
        elif status in VOID_STATUSES:
            result, head, score = "void", "➖ VOID", f"{home} vs {away}"
        else:
            continue
        db.execute("UPDATE picks SET result=? WHERE fixture_id=?", (result, fid))
        label = LABELS[market].format(home=home, away=away)
        if sender(f"{head}\n{score}\nPick: {label}"):
            db.execute("UPDATE picks SET reported=1 WHERE fixture_id=?", (fid,))
        db.commit()
    won, total = db.execute(
        "SELECT COALESCE(SUM(result='won'),0), COUNT(*) FROM picks "
        "WHERE result IN ('won','cut')").fetchone()
    if total:
        print(f"Record: {won}/{total} won ({won / total:.0%})")


def main():
    load_env()
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in ("check", "picks", "results"):
        sys.exit(__doc__)
    today = datetime.now(LAGOS).strftime("%Y-%m-%d")
    if command == "check":  # does this API plan give the data we need?
        league = leagues()[0]
        games = api_get("fixtures", league=league, season=season())["response"]
        odds = api_get("odds", league=league, season=season())
        print(f"League {league}: {len(games)} fixtures, "
              f"{len(odds['response'])} odds entries on page 1")
        return
    db = connect()
    sync_fixtures(db)
    if command == "picks":
        make_picks(db, fetch_odds(today), time.time())
        post_picks(db, time.time())
    else:
        post_results(db)


if __name__ == "__main__":
    main()
