# Football signals bot

A Telegram bot that posts football betting signals. It sends signals only and
never places bets. Signals are estimates, not guarantees. 18+ only.

## How it works

- Fetches matches and results from
  [football-data.org](https://www.football-data.org/) and odds from
  [The Odds API](https://the-odds-api.com/).
- Estimates each match with a Poisson goals model built on that season's results.
- Considers over 1.5 goals and double chance (home or draw, away or draw).
- Posts at most one pick per match, labelled by estimated probability:

  | Level  | Estimate |
  |--------|----------|
  | Banker | 85% or more |
  | Strong | 75% to 85% |
  | Fair   | 70% to 75% |

- Posts nothing when no pick passes the filters, and reports each posted pick as
  won, cut or void.

## Requirements

Python 3.8 or newer. No third-party packages.

## Setup

```bash
cp .env.example .env
```

Fill in `.env`:

| Setting | Meaning |
|---------|---------|
| `FOOTBALL_DATA_TOKEN` | Free token from football-data.org |
| `ODDS_API_KEY` | Free key from The Odds API (500 credits a month) |
| `TELEGRAM_BOT_TOKEN` | Token from @BotFather |
| `TELEGRAM_CHAT_ID` | Channel the bot posts to (the bot must be an admin) |
| `COMPETITIONS` | `PL` Premier League, `PD` La Liga, `SA` Serie A |
| `SEASON` | Year the season started |
| `SPORTY_URL`, `ONEXBET_URL` | Links for the SportyBet and 1xBet buttons under each pick. Defaults to their Nigerian home pages; empty hides a button |
| `ODDS_REGION` | Optional bookmaker region, default `eu` |
| `API_FOOTBALL_KEY` | Only for the first run of `backtest.py` |

Without the two Telegram settings, messages are only printed.

Each match's odds cost up to 2 credits, so run `picks` once a day.

## Usage

```bash
python3 bot.py check     # do both providers return the data needed?
python3 bot.py picks     # make and post today's picks
python3 bot.py results   # settle and report posted picks
python3 backtest.py      # compare estimates with past seasons
python3 -m unittest      # offline tests
```

Times are shown in Lagos time.

## Limits

- Needs at least 5 home games for the home side and 5 away games for the away
  side, so there are no picks early in a season.
- Ignores injuries, lineups and recent form.
- The backtest has no past odds, so it says nothing about profit.
- Run `check` after adding your keys, and confirm that over 1.5 and double
  chance odds come back.
- The providers name clubs differently. A match that cannot be paired is
  skipped and printed.
