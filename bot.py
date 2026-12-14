"""Football signals bot.  Usage: python bot.py check | picks | results

Matches and results come from football-data.org, odds from The Odds API.
Without TELEGRAM_BOT_TOKEN and TELEGRAM_CHAT_ID, messages are only printed.
"""
import json
import os
import re
import sqlite3
import sys
import time
import unicodedata
from datetime import datetime, timedelta, timezone
from urllib.error import HTTPError, URLError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import model

FOOTBALL_API = "https://api.football-data.org/v4"
ODDS_API = "https://api.the-odds-api.com/v4"
LAGOS = timezone(timedelta(hours=1))
# football-data.org competition code -> The Odds API sport key
SPORTS = {"PL": "soccer_epl", "PD": "soccer_spain_la_liga", "SA": "soccer_italy_serie_a"}
# football-data.org statuses, shortened; anything else is stored as it is
STATUSES = {"SCHEDULED": "NS", "TIMED": "NS", "FINISHED": "FT",
            "POSTPONED": "PST", "CANCELLED": "CANC", "AWARDED": "AWD"}
# words that say nothing about which club is meant
CLUB_WORDS = {"fc", "cf", "afc", "ac", "as", "us", "ss", "ssc", "sc", "bc", "cd", "ud",
              "rc", "rcd", "sd", "ca", "club", "de", "del", "and", "calcio", "balompie"}
# button text, setting that overrides the link (e.g. with an affiliate link), default
BETTING_SITES = [
    ("SportyBet", "SPORTY_URL", "https://www.sportybet.com/ng/"),
    ("1xBet", "ONEXBET_URL", "https://1xbet.ng/"),
]
LABELS = {
    "Over 1.5": "Over 1.5 goals",
    "1X": "{home} win or draw",
    "X2": "{away} win or draw",
    "12": "Either team to win (no draw)",
}
VOID_STATUSES = {"PST", "CANC", "AWD"}

SCHEMA = """
CREATE TABLE IF NOT EXISTS fixtures(
  id INTEGER PRIMARY KEY, league TEXT, season INTEGER, kickoff INTEGER,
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


def get_json(url, headers=None):
    try:
        with urlopen(Request(url, headers=headers or {}), timeout=30) as resp:
            return json.load(resp)
    except HTTPError as error:  # keep the URL out of the message: it may hold a key
        reason = error.read().decode(errors="replace")[:300]
        host = url.split("/")[2]
        raise RuntimeError(f"{host} returned {error.code}: {reason}") from None


def football_get(path, **params):
    """One football-data.org request, spaced out for the 10-a-minute limit."""
    data = get_json(f"{FOOTBALL_API}/{path}?{urlencode(params)}",
                    {"X-Auth-Token": os.environ["FOOTBALL_DATA_TOKEN"]})
    time.sleep(float(os.environ.get("API_DELAY", "7")))
    return data


def odds_get(path, **params):
    """One request to The Odds API."""
    params["apiKey"] = os.environ["ODDS_API_KEY"]
    data = get_json(f"{ODDS_API}/{path}?{urlencode(params)}")
    time.sleep(1)
    return data


def competitions():
    codes = os.environ.get("COMPETITIONS", "PL,PD,SA").split(",")
    unknown = [c for c in codes if c not in SPORTS]
    if unknown:
        sys.exit(f"Unknown competition {unknown[0]!r}. Choose from {', '.join(SPORTS)}.")
    return codes


def season():
    return int(os.environ.get("SEASON", "2026"))


def iso(timestamp):
    return datetime.fromtimestamp(timestamp, timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def unix(text):
    return int(datetime.fromisoformat(text.replace("Z", "+00:00")).timestamp())


def sync_fixtures(db, get=football_get):
    """One request per competition fetches the whole season."""
    for code in competitions():
        data = get(f"competitions/{code}/matches", season=season())
        for m in data["matches"]:
            home, away, score = m["homeTeam"], m["awayTeam"], m["score"]["fullTime"]
            if not (home.get("id") and away.get("id")):
                continue  # teams not decided yet
            db.execute(
                "INSERT OR REPLACE INTO fixtures VALUES (?,?,?,?,?,?,?,?,?,?,?)",
                (m["id"], code, season(), unix(m["utcDate"]),
                 STATUSES.get(m["status"], m["status"]), home["id"], away["id"],
                 home["name"], away["name"], score["home"], score["away"]))
    db.commit()


def words(name):
    plain = unicodedata.normalize("NFKD", name).encode("ascii", "ignore").decode()
    return {w for w in re.findall(r"[a-z]+", plain.lower()) if w not in CLUB_WORDS}


def similarity(a, b):
    """0 unless every word of the shorter name is found in the longer one.

    A word also matches its longer form, e.g. "inter" and "internazionale".
    """
    a, b = sorted((words(a), words(b)), key=len)
    same = lambda x, y: x == y or (min(len(x), len(y)) >= 4
                                   and (x.startswith(y) or y.startswith(x)))
    if not a or not all(any(same(x, y) for y in b) for x in a):
        return 0
    return len(a) / len(b)


def find_fixture(db, code, event, now):
    """The id of the upcoming fixture an odds event refers to, or None if unsure."""
    start = unix(event["commence_time"])
    rows = db.execute(
        "SELECT id, home, away FROM fixtures WHERE league=? AND status='NS' "
        "AND kickoff>? AND ABS(kickoff-?)<=7200", (code, now, start)).fetchall()
    scored = []
    for fid, home, away in rows:
        h = similarity(home, event["home_team"])
        a = similarity(away, event["away_team"])
        if h and a:
            scored.append((h + a, fid))
    scored.sort(reverse=True)
    if not scored or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    return scored[0][1]


def parse_odds(event):
    """Take the first bookmaker quoting each market."""
    home, away = words(event["home_team"]), words(event["away_team"])
    odds = {}
    for bookmaker in event["bookmakers"]:
        for market in bookmaker["markets"]:
            for o in market["outcomes"]:
                if (market["key"] == "alternate_totals" and o["name"] == "Over"
                        and o.get("point") == 1.5):
                    odds.setdefault("Over 1.5", float(o["price"]))
                elif market["key"] == "double_chance":
                    # "12" (either team) is left out: in the backtest it did
                    # little better than chance
                    named = words(o["name"])
                    if "draw" in named and (home <= named) != (away <= named):
                        odds.setdefault("1X" if home <= named else "X2",
                                        float(o["price"]))
    return odds


def event_odds(sport, event_id, get=odds_get):
    return get(f"sports/{sport}/events/{event_id}/odds",
               regions=os.environ.get("ODDS_REGION", "eu"),
               markets="double_chance,alternate_totals", oddsFormat="decimal")


def fetch_odds(db, date, now, get=odds_get):
    """Odds for the day's matches (Lagos time), keyed by fixture id.

    Listing events is free; each match's odds cost credits, so only matches
    that are in the database are requested.
    """
    start = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=LAGOS).timestamp()
    found = {}
    for code in competitions():
        sport = SPORTS[code]
        for event in get(f"sports/{sport}/events", commenceTimeFrom=iso(start),
                         commenceTimeTo=iso(start + 86399)):
            fid = find_fixture(db, code, event, now)
            if fid is None:
                if unix(event["commence_time"]) > now:
                    print(f"No matching fixture: {event['home_team']} "
                          f"vs {event['away_team']}")
                continue
            found[fid] = parse_odds(event_odds(sport, event["id"], get))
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


def betting_buttons():
    """(text, url) for each site; a setting left empty hides its button."""
    links = ((name, os.environ.get(setting, default))
             for name, setting, default in BETTING_SITES)
    return [(name, url) for name, url in links if url]


def send_pick(text):
    return send(text, betting_buttons())


def send(text, buttons=()):
    """Returns True only if Telegram confirmed it received the message."""
    token = os.environ.get("TELEGRAM_BOT_TOKEN")
    chat = os.environ.get("TELEGRAM_CHAT_ID")
    if not (token and chat):
        links = "".join(f"\n[button] {name}: {url}" for name, url in buttons)
        print("[dry run]\n" + text + links + "\n")
        return False
    message = {"chat_id": chat, "text": text}
    if buttons:
        row = [{"text": name, "url": url} for name, url in buttons]
        message["reply_markup"] = json.dumps({"inline_keyboard": [row]})
    body = urlencode(message).encode()
    for attempt in (1, 2, 3):
        try:
            with urlopen(f"https://api.telegram.org/bot{token}/sendMessage",
                         data=body, timeout=30) as resp:
                if not json.load(resp).get("ok"):
                    raise RuntimeError("Telegram rejected the message")
            return True
        except HTTPError:
            raise  # a wrong token or chat id: trying again will not help
        except URLError as error:  # failed while connecting or sending
            reason = error.reason
            if attempt < 3:
                time.sleep(5 * attempt)
        except OSError as error:  # no reply: it may have arrived, so do not resend
            reason = error
            break
    print(f"Could not send to Telegram ({reason}). Run the command again later.")
    return False


def post_picks(db, now, sender=send_pick):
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
                f"Level: {model.level(prob)} ({int(prob * 100 + 1e-9)}% estimated)\n"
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


def check():
    """Show what both providers return. Uses at most 2 odds credits."""
    code = competitions()[0]
    db = connect(":memory:")
    sync_fixtures(db)
    for league, count, finished in db.execute(
            "SELECT league, COUNT(*), SUM(status='FT') FROM fixtures GROUP BY league"):
        print(f"{league}: {count} matches, {finished} finished")
    now = time.time()
    events = odds_get(f"sports/{SPORTS[code]}/events")
    upcoming = [e for e in events if unix(e["commence_time"]) > now]
    matched = [e for e in upcoming if find_fixture(db, code, e, now)]
    print(f"{code}: {len(matched)} of {len(upcoming)} odds events matched to a fixture")
    for e in upcoming:
        if e not in matched:
            print(f"  not matched: {e['home_team']} vs {e['away_team']}")
    if not matched:
        return
    data = event_odds(SPORTS[code], matched[0]["id"])
    print(f"Odds for {data['home_team']} vs {data['away_team']}:")
    for market in ("double_chance", "alternate_totals"):
        names = [f"{o['name']} {o.get('point') or ''}".strip()
                 for b in data["bookmakers"] for m in b["markets"]
                 if m["key"] == market for o in m["outcomes"]]
        print(f"  {market}: {sorted(set(names)) or 'none returned'}")
    print(f"  read by the bot as: {parse_odds(data)}")


def main():
    load_env()
    command = sys.argv[1] if len(sys.argv) > 1 else ""
    if command not in ("check", "picks", "results"):
        sys.exit(__doc__)
    today = datetime.now(LAGOS).strftime("%Y-%m-%d")
    if command == "check":  # do both providers give the data we need?
        check()
        return
    db = connect()
    sync_fixtures(db)
    if command == "picks":
        make_picks(db, fetch_odds(db, today, time.time()), time.time())
        post_picks(db, time.time())
    else:
        post_results(db)


if __name__ == "__main__":
    main()
