# Football signals bot

A Telegram bot that posts football betting signals. It sends signals only and
never places bets. Signals are estimates, not guarantees. 18+ only.

## How it works

- Fetches fixtures and odds from [API-Football](https://www.api-football.com/).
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
| `API_FOOTBALL_KEY` | Your API-Football key |
| `TELEGRAM_BOT_TOKEN` | Token from @BotFather |
| `TELEGRAM_CHAT_ID` | Channel the bot posts to (the bot must be an admin) |
| `LEAGUES` | League IDs (39 Premier League, 140 La Liga, 135 Serie A) |
| `SEASON` | Year the season started |

Without the two Telegram settings, messages are only printed.

API-Football's free plan does not cover the current season, so live picks need a
paid plan.

## Usage

```bash
python3 bot.py check     # does your API plan return the data needed?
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
- Odds handling has not yet been checked against live data.
