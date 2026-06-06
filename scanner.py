"""
scanner.py — NBA prop scanner.

Parses KXNBAPTS tickers, finds upcoming games, identifies legs
with implied probability in the configured range, and builds
candidate combo sets (3-4 legs from different players).

Ticker format: KXNBAPTS-{26MAR22PORDEN}-{PORTCAMARA33}-{25}
  date+matchup: year(2-digit) + month(3-char) + day(2-digit) + matchup-code
  player_id:    team-prefix + player-surname + jersey-number
  threshold:    integer points threshold
"""

import re
from datetime import date, datetime, timezone, timedelta
from itertools import combinations
from math import prod

from config import MIN_LEG_PROB, MAX_LEG_PROB, MIN_LEGS, MAX_LEGS

_MONTH = {
    'JAN': 1, 'FEB': 2, 'MAR': 3, 'APR': 4, 'MAY': 5, 'JUN': 6,
    'JUL': 7, 'AUG': 8, 'SEP': 9, 'OCT': 10, 'NOV': 11, 'DEC': 12,
}
_DATE_RE = re.compile(r'^(\d{2})([A-Z]{3})(\d{2})')

MAX_COMBO_CANDIDATES = 50   # top combos to return
MAX_LEGS_TO_COMBINE = 30    # cap the leg pool before running combinations


def parse_price(val) -> float:
    try:
        return float(val)
    except (TypeError, ValueError):
        return 0.0


def implied_prob(market: dict) -> float:
    """
    Best estimate of YES probability from a market dict.
    Prefers mid-price; falls back to ask (what we'd actually pay),
    then last price.
    """
    bid = parse_price(market.get("yes_bid_dollars"))
    ask = parse_price(market.get("yes_ask_dollars"))

    if bid > 0 and ask > 0:
        return (bid + ask) / 2
    if ask > 0:
        return ask          # ask-only market — use ask as our cost
    if bid > 0:
        return bid
    return parse_price(market.get("last_price_dollars"))


def _parse_game_date(date_matchup: str) -> date | None:
    """Extract game date from e.g. '26MAR22PORDEN' → date(2026, 3, 22)."""
    m = _DATE_RE.match(date_matchup)
    if not m:
        return None
    yr, mon_str, day = m.groups()
    month = _MONTH.get(mon_str)
    if not month:
        return None
    try:
        return date(2000 + int(yr), month, int(day))
    except ValueError:
        return None


def get_candidate_legs(markets: list, days_ahead: int = 1) -> list:
    """
    Filter NBA prop markets to:
      - Games within the next `days_ahead` days (inclusive of today)
      - Implied prob in [MIN_LEG_PROB, MAX_LEG_PROB]

    Returns list of leg dicts with prob, player_id, game_key, etc.
    """
    today = datetime.now(timezone.utc).date()
    cutoff = today + timedelta(days=days_ahead)

    legs = []
    for m in markets:
        ticker = m.get("ticker", "")
        parts = ticker.split("-")
        if len(parts) < 4 or parts[0] != "KXNBAPTS":
            continue

        game_date = _parse_game_date(parts[1])
        if game_date is None or not (today <= game_date <= cutoff):
            continue

        try:
            threshold = int(parts[3])
        except (ValueError, IndexError):
            continue

        prob = implied_prob(m)
        if not (MIN_LEG_PROB <= prob <= MAX_LEG_PROB):
            continue

        legs.append({
            "ticker": ticker,
            "title": m.get("title", ticker),
            "game_key": parts[1],       # e.g. "26MAR22PORDEN"
            "player_id": parts[2],      # e.g. "PORTCAMARA33" — dedup key
            "threshold": threshold,
            "prob": prob,
            "yes_ask": parse_price(m.get("yes_ask_dollars")),
            "yes_bid": parse_price(m.get("yes_bid_dollars")),
        })

    return legs


def _best_leg_per_player(legs: list) -> list:
    """
    For each player (player_id), keep only the single leg whose prob
    is closest to 0.72 (sweet spot — high enough to win, not a near-lock).
    This prevents the same player appearing multiple times in one combo.
    """
    TARGET = 0.72
    by_player: dict[str, dict] = {}
    for leg in legs:
        pid = leg["player_id"]
        if pid not in by_player or abs(leg["prob"] - TARGET) < abs(by_player[pid]["prob"] - TARGET):
            by_player[pid] = leg
    return list(by_player.values())


def build_combos(legs: list) -> list:
    """
    Generate candidate combos of MIN_LEGS..MAX_LEGS legs from unique players.
    Returns list of combo dicts sorted by fair_prob descending.
    """
    unique = _best_leg_per_player(legs)
    # Work with top N legs by prob to keep combinations tractable
    unique.sort(key=lambda x: x["prob"], reverse=True)
    pool = unique[:MAX_LEGS_TO_COMBINE]

    combos = []
    for size in range(MIN_LEGS, min(MAX_LEGS, len(pool)) + 1):
        for combo_legs in combinations(pool, size):
            fp = prod(leg["prob"] for leg in combo_legs)
            combos.append({
                "legs": list(combo_legs),
                "fair_prob": fp,
                "num_legs": size,
            })

    combos.sort(key=lambda x: x["fair_prob"], reverse=True)
    return combos[:MAX_COMBO_CANDIDATES]


def scan_nba_props(client, series_ticker: str = "KXNBAPTS", days_ahead: int = 1) -> tuple[list, list]:
    """
    Main scanner entry point.

    Returns:
        (legs, combos)
        legs:   all candidate individual legs found
        combos: ranked combo sets built from those legs
    """
    markets = client.get_all_markets(series_ticker=series_ticker)
    legs = get_candidate_legs(markets, days_ahead=days_ahead)
    combos = build_combos(legs)
    return legs, combos
