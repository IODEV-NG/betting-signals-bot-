"""Probability estimates (Poisson goals model) and pick selection."""
from math import exp, factorial

MIN_GAMES = 5        # home games for the home side, away games for the away side
MIN_PROB = 0.70
MIN_ODDS = 1.10      # anything shorter is not worth posting
MAX_EDGE = 0.15      # model far above the bookie usually means the model is wrong
MAX_PROB = 0.95      # never show a pick as (near) certain
PRIOR_GAMES = 5      # league-average games blended into each team's record


def expected_goals(results, home, away):
    """results: iterable of (home_id, away_id, home_goals, away_goals).

    Returns (home_xg, away_xg), or None when there is too little history.
    """
    results = list(results)
    hg = [r for r in results if r[0] == home]
    ag = [r for r in results if r[1] == away]
    if len(hg) < MIN_GAMES or len(ag) < MIN_GAMES:
        return None
    avg_home = sum(r[2] for r in results) / len(results)
    avg_away = sum(r[3] for r in results) / len(results)
    if not avg_home or not avg_away:
        return None
    def strength(games, column, average):
        """Goals relative to the league average, pulled towards 1 on small samples."""
        goals = sum(r[column] for r in games) + PRIOR_GAMES * average
        return goals / (len(games) + PRIOR_GAMES) / average

    home_attack = strength(hg, 2, avg_home)
    home_defence = strength(hg, 3, avg_away)
    away_attack = strength(ag, 3, avg_away)
    away_defence = strength(ag, 2, avg_home)
    return (home_attack * away_defence * avg_home,
            away_attack * home_defence * avg_away)


def market_probs(home_xg, away_xg, max_goals=12):
    def pmf(k, lam):
        return exp(-lam) * lam ** k / factorial(k)

    over = home = draw = away = 0.0
    for h in range(max_goals + 1):
        for a in range(max_goals + 1):
            p = pmf(h, home_xg) * pmf(a, away_xg)
            if h + a >= 2:
                over += p
            if h > a:
                home += p
            elif h == a:
                draw += p
            else:
                away += p
    total = home + draw + away
    return {
        "Over 1.5": over / total,
        "1X": (home + draw) / total,
        "X2": (draw + away) / total,
        "12": (home + away) / total,
    }


def level(prob):
    if prob >= 0.85:
        return "Banker"
    if prob >= 0.75:
        return "Strong"
    if prob >= MIN_PROB:
        return "Fair"
    return None


def best_pick(probs, odds):
    """One pick per match: the most likely market that passes every filter."""
    capped = {market: min(p, MAX_PROB) for market, p in probs.items()}
    ok = [
        (p, market, odds[market])
        for market, p in capped.items()
        if market in odds
        and p >= MIN_PROB
        and odds[market] >= MIN_ODDS
        and p * odds[market] >= 1  # not bad value at this price
        and p - 1 / odds[market] <= MAX_EDGE
    ]
    if not ok:
        return None
    p, market, price = max(ok)
    return {"market": market, "prob": p, "odds": price}


def settle(market, home_goals, away_goals):
    """True if the pick won, False if it cut. Uses the 90-minute score."""
    return {
        "Over 1.5": home_goals + away_goals >= 2,
        "1X": home_goals >= away_goals,
        "X2": away_goals >= home_goals,
        "12": home_goals != away_goals,
    }[market]
