"""
Offline check of the learning loop (#107): does the history adjustment predict
later returns? For every saved run, the adjustment is rebuilt from the records that
had reached the learning interval by then (no look-ahead) and rank-correlated with the returns
its coins had afterwards, from Binance daily klines. Nothing is written to history.
"""
from dataclasses import dataclass
from statistics import mean
from typing import Any, Callable, Dict, List, Optional, Tuple

import numpy as np

from constants import (
    BENCHMARK_SYMBOL,
    REPLAY_EVALUATION_MARGIN_SECONDS,
    REPLAY_HORIZONS_SECONDS,
    REPLAY_MAX_CONSECUTIVE_FAILURES,
    REPLAY_MIN_COINS,
    REPLAY_SAME_RUN_SECONDS,
    REPLAY_SHRINK_SAMPLES,
)
from logic import (
    fixed_interval_returns,
    history_samples,
    learning_price_ranges,
    learning_records,
)
from scoring import DAY_SECONDS, DailyClosesFetcher, PriceFetchError, day_ms

# fetch({symbol: (start_ms, end_ms)}) -> {symbol: {hour open time in ms: close}}, with
# None for a symbol whose request failed
HourlyClosesFetcher = Callable[
    [Dict[str, Tuple[int, int]]], Dict[str, Optional[Dict[int, float]]]
]

# rule(universe, returns) -> {coin: adjustment}, only for coins that have samples.
# ``returns`` is the output of logic.fixed_interval_returns.
Rule = Callable[[List[str], List[Dict[str, Any]]], Dict[str, float]]


def current_rule(universe, returns):
    """The adjustment the picker uses: the plain average of the capped samples."""
    return {c: mean(s) for c, s in history_samples(universe, returns).items() if s}


def shrunk_rule(universe, returns):
    """Variant: the same average, pulled towards 0 when a coin has few samples."""
    return {
        c: sum(s) / (len(s) + REPLAY_SHRINK_SAMPLES)
        for c, s in history_samples(universe, returns).items() if s
    }


# To test another learning rule, add it here; every rule is replayed on the same runs
RULES: Dict[str, Rule] = {"current": current_rule, "shrunk": shrunk_rule}


@dataclass
class ReplayScore:
    rule: str
    horizon_seconds: int
    results: List[Tuple[float, float, int]]  # (timestamp, correlation, coins), one per run
    pending: int = 0
    skipped: int = 0  # too few coins with both an adjustment and a price

    @property
    def n(self) -> int:
        return len(self.results)

    @property
    def mean_correlation(self) -> Optional[float]:
        return mean(r for _, r, _ in self.results) if self.results else None

    @property
    def positive_rate(self) -> Optional[float]:
        return mean(r > 0 for _, r, _ in self.results) if self.results else None

    @property
    def mean_coins(self) -> Optional[float]:
        return mean(coins for _, _, coins in self.results) if self.results else None

    @property
    def independent(self) -> int:
        """
        Runs left when their return periods may not overlap. A period ends at the
        daily close after the horizon, so it is up to a day longer than the horizon.
        """
        count, free_from = 0, float("-inf")
        for timestamp in sorted(t for t, _, _ in self.results):
            if timestamp >= free_from:
                count += 1
                free_from = _exit_day(timestamp, self.horizon_seconds) / 1000 + DAY_SECONDS
        return count


def _spaced(timestamps: List[float], gap: float) -> List[float]:
    kept: List[float] = []
    for timestamp in sorted(timestamps):
        if not kept or timestamp - kept[-1] >= gap:
            kept.append(timestamp)
    return kept


def _ranks(values: List[float]) -> np.ndarray:
    """Ranks from 0; tied values share their average rank."""
    _, inverse, counts = np.unique(values, return_inverse=True, return_counts=True)
    return (np.cumsum(counts) - (counts + 1) / 2)[inverse]


def rank_correlation(a: List[float], b: List[float]) -> Optional[float]:
    """Spearman correlation, or None when either side has no spread."""
    ranks_a, ranks_b = _ranks(a), _ranks(b)
    if ranks_a.std() == 0 or ranks_b.std() == 0:
        return None
    return float(np.corrcoef(ranks_a, ranks_b)[0, 1])


def known_returns(
    records: List[Dict[str, Any]], closes: Dict[str, Optional[Dict[int, float]]], timestamp: float
) -> List[Dict[str, Any]]:
    """
    What the run saved at ``timestamp`` could learn from. The margin is there because
    a run reads prices before it is saved: a borderline record counts as known one run
    late, never early.
    """
    return fixed_interval_returns(
        learning_records(records, timestamp), closes, timestamp - REPLAY_EVALUATION_MARGIN_SECONDS
    )


def _exit_day(timestamp: float, horizon: int) -> int:
    """UTC open time (ms) of the daily candle whose close ends the horizon."""
    return day_ms(timestamp + horizon)


def _is_pending(timestamp: float, horizon: int, now: float) -> bool:
    return now < _exit_day(timestamp, horizon) / 1000 + DAY_SECONDS


def _fetch_closes(needed: Dict[str, List[int]], fetch: DailyClosesFetcher):
    """
    One request per symbol. A symbol that fails (for example a removed pair) is left
    out and returned as failed. Several failures in a row are an outage and raise, so
    the command does not wait for every remaining request to time out.
    """
    closes, failed, in_a_row = {}, [], 0
    for symbol, days in sorted(needed.items()):
        result = fetch(symbol, min(days), max(days) + DAY_SECONDS * 1000 - 1)
        if result is None:
            failed.append(symbol)
            in_a_row += 1
            if in_a_row >= REPLAY_MAX_CONSECUTIVE_FAILURES:
                raise PriceFetchError(
                    f"daily klines could not be fetched for {in_a_row} coins in a row"
                )
        else:
            closes[symbol] = result
            in_a_row = 0
    return closes, failed


def replay_history(
    history: List[Dict[str, Any]],
    fetch: DailyClosesFetcher,
    fetch_hourly: HourlyClosesFetcher,
    now: float,
    rules: Optional[Dict[str, Rule]] = None,
    horizons=REPLAY_HORIZONS_SECONDS,
) -> Tuple[List[ReplayScore], List[str]]:
    """
    One ReplayScore per horizon and rule, and the symbols whose klines failed.

    Runs within REPLAY_SAME_RUN_SECONDS of a kept run are left out as repeats of it.
    Returns are not taken relative to BTC: within one run that subtracts the same
    number from every coin, so the ranks do not change.

    :raises PriceFetchError: when several daily requests in a row fail, or BTC's hourly
        klines do, without which nothing can be learned.
    """
    rules = RULES if rules is None else rules
    records = [r for r in history if r.get("timestamp") and r.get("entry_prices")]
    kept = set(_spaced([r["timestamp"] for r in records], REPLAY_SAME_RUN_SECONDS))
    ranges = learning_price_ranges(records, now)
    hourly = fetch_hourly(ranges) if ranges else {}
    if ranges and hourly.get(BENCHMARK_SYMBOL) is None:
        raise PriceFetchError("hourly klines could not be fetched for BTC")
    runs = []  # (timestamp, entry prices, adjustments by rule)
    for record in records:
        timestamp = record["timestamp"]
        if timestamp not in kept:
            continue
        entry = {c: p for c, p in record["entry_prices"].items() if p > 0}
        known = known_returns(records, hourly, timestamp)
        runs.append((timestamp, entry, {n: rule(list(entry), known) for n, rule in rules.items()}))

    needed: Dict[str, List[int]] = {}
    for timestamp, _, adjustments in runs:
        for horizon in horizons:
            if not _is_pending(timestamp, horizon, now):
                for coin in set().union(*adjustments.values()):
                    needed.setdefault(coin, []).append(_exit_day(timestamp, horizon))
    closes, failed = _fetch_closes(needed, fetch) if needed else ({}, [])
    failed = sorted({*failed, *(coin for coin in ranges if hourly.get(coin) is None)})

    scores = []
    for horizon in horizons:
        for name in rules:
            score = ReplayScore(name, horizon, [])
            scores.append(score)
            for timestamp, entry, adjustments in runs:
                if _is_pending(timestamp, horizon, now):
                    score.pending += 1
                    continue
                day = _exit_day(timestamp, horizon)
                pairs = [
                    (adjustment, closes[coin][day] / entry[coin] - 1)
                    for coin, adjustment in adjustments[name].items()
                    if day in closes.get(coin, {})
                ]
                correlation = (
                    rank_correlation(*map(list, zip(*pairs, strict=True)))
                    if len(pairs) >= REPLAY_MIN_COINS else None
                )
                if correlation is None:
                    score.skipped += 1
                else:
                    score.results.append((timestamp, correlation, len(pairs)))
    return scores, failed
