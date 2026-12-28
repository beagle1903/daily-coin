"""
Fixed-horizon strategy score (#86): every saved portfolio is scored against BTC at
the close of the UTC day that contains ``timestamp + SCORE_HORIZON_SECONDS``, from
Binance daily klines, independent of when the app happens to run. Nothing is
written back to history.
"""
from dataclasses import dataclass
from math import sqrt
from statistics import mean, pvariance
from typing import Any, Callable, Dict, List, Optional

from constants import (
    BENCHMARK_SYMBOL,
    SCORE_HORIZON_SECONDS,
    SCORE_MARGIN_ERRORS,
    SCORE_MIN_BEAT_RATE,
    SCORE_MIN_RUNS,
    SELECTION_MODES,
    STRATEGY_VERSION,
    UNVERSIONED_STRATEGY,
)

DAY_SECONDS = 24 * 60 * 60

# fetch(symbol, start_ms, end_ms) -> {day open time in ms: close}, or None when the
# request failed (a symbol with no candles in the range returns an empty dict)
DailyClosesFetcher = Callable[[str, int, int], Optional[Dict[int, float]]]


class PriceFetchError(RuntimeError):
    """Daily klines could not be fetched, so the score would be incomplete."""


@dataclass
class VersionScore:
    version: str
    mode: str  # one of SELECTION_MODES
    returns: List[tuple]  # (timestamp, portfolio_return, btc_return), one per UTC day
    pending: int = 0
    unscorable: int = 0

    @property
    def n(self) -> int:
        return len(self.returns)

    @property
    def mean_excess(self) -> Optional[float]:
        return mean(p - b for _, p, b in self.returns) if self.returns else None

    @property
    def margin(self) -> Optional[float]:
        """What the mean excess must clear: SCORE_MARGIN_ERRORS standard errors."""
        if self.n < 2:
            return None
        overlap = _mean_overlap([t for t, _, _ in self.returns])
        # Overlapping runs move together, so their spread understates the variance
        # of one run by the factor (1 - overlap).
        variance = pvariance([p - b for _, p, b in self.returns]) / (1 - overlap)
        return SCORE_MARGIN_ERRORS * sqrt(variance * overlap)

    @property
    def beat_rate(self) -> Optional[float]:
        if not self.returns:
            return None
        return sum(1 for _, p, b in self.returns if p > b) / len(self.returns)

    @property
    def first(self) -> Optional[float]:
        return self.returns[0][0] if self.returns else None

    @property
    def last(self) -> Optional[float]:
        return self.returns[-1][0] if self.returns else None


def _mean_overlap(timestamps: List[float]) -> float:
    """
    Mean share of the holding period that two runs have in common, over all pairs
    including each run with itself. Its inverse is the effective number of
    independent runs. ``timestamps`` must be sorted.
    """
    periods = [(t, _exit_close(t)) for t in timestamps]
    total = float(len(periods))
    for i, (start, end) in enumerate(periods):
        for later_start, later_end in periods[i + 1:]:
            if later_start >= end:
                break
            total += 2 * (end - later_start) / sqrt((end - start) * (later_end - later_start))
    return total / len(periods) ** 2


def verdict(score: VersionScore) -> str:
    """The fixed bar: insufficient_data below SCORE_MIN_RUNS, then pass or flag."""
    if score.n < SCORE_MIN_RUNS:
        return "insufficient_data"
    if score.mean_excess > score.margin and score.beat_rate >= SCORE_MIN_BEAT_RATE:
        return "pass"
    return "flag"


def version_of(record: Dict[str, Any]) -> str:
    return record.get("strategy_version") or UNVERSIONED_STRATEGY


def mode_of(record: Dict[str, Any]) -> str:
    """Only LLM runs save a ``selection``; every other record is a quant run."""
    return (record.get("selection") or {}).get("mode") or "quant"


def day_ms(timestamp: float) -> int:
    """UTC open time (ms) of the daily candle that contains ``timestamp``."""
    return int(timestamp // DAY_SECONDS * DAY_SECONDS) * 1000


def _exit_close(timestamp: float) -> float:
    """When the daily candle holding the 7-day mark of a run closes."""
    return day_ms(timestamp + SCORE_HORIZON_SECONDS) / 1000 + DAY_SECONDS


def is_pending(record: Dict[str, Any], now: float) -> bool:
    """True until the daily candle holding the 7-day mark has closed."""
    return now < _exit_close(record["timestamp"])


def _fetch_closes(records: List[Dict[str, Any]], fetch: DailyClosesFetcher) -> Dict[str, Dict[int, float]]:
    """One request per symbol, covering every day the records need."""
    needed: Dict[str, List[int]] = {}
    for record in records:
        exit_day = day_ms(record["timestamp"] + SCORE_HORIZON_SECONDS)
        for coin in set(record.get("portfolio", [])) | {BENCHMARK_SYMBOL}:
            needed.setdefault(coin, []).append(exit_day)
        if not record.get("entry_prices", {}).get(BENCHMARK_SYMBOL):
            needed[BENCHMARK_SYMBOL].append(day_ms(record["timestamp"]))
    closes, failed = {}, []
    for symbol in sorted(needed):
        days = needed[symbol]
        result = fetch(symbol, min(days), max(days) + DAY_SECONDS * 1000 - 1)
        if result is None:
            failed.append(symbol)
        else:
            closes[symbol] = result
    if failed:
        raise PriceFetchError(f"daily klines could not be fetched for {', '.join(failed)}")
    return closes


def _change(entry: Optional[float], exit_: Optional[float]) -> Optional[float]:
    if not entry or exit_ is None:
        return None
    return (exit_ - entry) / entry


def score_record(record: Dict[str, Any], closes: Dict[str, Dict[int, float]]) -> Optional[tuple]:
    """
    (portfolio_return, btc_return) at the 7-day mark, or None when BTC or every
    coin lacks a price. Coins use their saved entry price; BTC uses its saved one,
    or, for records saved before #20, the close of the entry day (backfill).
    """
    exit_day = day_ms(record["timestamp"] + SCORE_HORIZON_SECONDS)
    entry_prices = record.get("entry_prices", {})
    changes = [
        _change(entry_prices.get(coin), closes.get(coin, {}).get(exit_day))
        for coin in record.get("portfolio", [])
    ]
    changes = [c for c in changes if c is not None]
    btc = closes.get(BENCHMARK_SYMBOL, {})
    btc_entry = entry_prices.get(BENCHMARK_SYMBOL) or btc.get(day_ms(record["timestamp"]))
    btc_return = _change(btc_entry, btc.get(exit_day))
    if not changes or btc_return is None:
        return None
    return mean(changes), btc_return


def _one_per_day(returns: List[tuple]) -> List[tuple]:
    """The first scored run of each UTC day; later ones cover almost the same days."""
    kept: Dict[int, tuple] = {}
    for item in sorted(returns):
        kept.setdefault(day_ms(item[0]), item)
    return list(kept.values())


def score_history(
    history: List[Dict[str, Any]], fetch: DailyClosesFetcher, now: float
) -> List[VersionScore]:
    """
    One VersionScore per strategy version and selection mode, the current version
    last. The current version always has a row for every mode, even with no runs.

    :raises PriceFetchError: when any symbol's daily klines could not be fetched.
    """
    records = [r for r in history if r.get("portfolio") and r.get("timestamp")]
    ready = [r for r in records if not is_pending(r, now)]
    closes = _fetch_closes(ready, fetch) if ready else {}

    scores = {(STRATEGY_VERSION, mode): VersionScore(STRATEGY_VERSION, mode, []) for mode in SELECTION_MODES}
    for record in records:
        key = (version_of(record), mode_of(record))
        score = scores.setdefault(key, VersionScore(*key, []))
        if is_pending(record, now):
            score.pending += 1
            continue
        result = score_record(record, closes)
        if result is None:
            score.unscorable += 1
        else:
            score.returns.append((record["timestamp"], *result))
    for score in scores.values():
        score.returns = _one_per_day(score.returns)
    return sorted(
        scores.values(),
        key=lambda s: (s.version == STRATEGY_VERSION, s.version, s.mode != "quant"),
    )
