import random
from collections import Counter
from dataclasses import dataclass

from constants import (
    BENCHMARK_SYMBOL,
    COIN_THEMES,
    DEFAULT_STABLE_COUNT,
    DEFAULT_VOLATILE_COUNT,
    HOLD_WINNER_MIN_RETURN,
    INITIAL_SCORE,
    LEARNING_INTERVAL_SECONDS,
    LEARNING_SHRINK_SAMPLES,
    LEARNING_WINDOW_SECONDS,
    MACD_ADJUSTMENT,
    MAX_PER_RECORD_ADJUSTMENT,
    QUOTE_ASSET,
    RSI_ADJUSTMENT,
    RSI_NEUTRAL,
    RSI_OVERBOUGHT,
    RSI_OVERSOLD,
    SAME_RUN_SECONDS,
    SCORE_CEILING,
    SCORE_FLOOR,
)

HOUR_SECONDS = 60 * 60


def learning_records(history, now, window_seconds=LEARNING_WINDOW_SECONDS):
    """
    Records saved within ``window_seconds`` of ``now``: the ones the history
    adjustment learns from. History is kept longer (HISTORY_TTL_SECONDS) for the
    7-day strategy score, and that must not change the picks (#92).
    """
    return [record for record in history if now - record.get("timestamp", 0) <= window_seconds]


def _learning_exit_hour(record):
    """UTC open time (s) of the hourly candle whose close ends the learning interval."""
    return int((record["timestamp"] + LEARNING_INTERVAL_SECONDS) // HOUR_SECONDS) * HOUR_SECONDS


def _reached_interval(record, now):
    return now >= _learning_exit_hour(record) + HOUR_SECONDS


def learning_price_ranges(records, now):
    """
    {symbol: (first, last)} open times (ms) of the hourly candles needed to measure
    ``records``: their picks and BTC. Records still inside the interval need none.
    """
    hours = {}
    for record in records:
        if _reached_interval(record, now):
            for coin in {BENCHMARK_SYMBOL, *record.get("portfolio", ())}:
                hours.setdefault(coin, []).append(_learning_exit_hour(record) * 1000)
    return {coin: (min(h), max(h)) for coin, h in hours.items()}


def fixed_interval_returns(records, closes, now):
    """
    One ``{"timestamp", "performance", "btc_return"}`` per record: the picks' and
    BTC's returns from the saved entry price to the end of the fixed learning
    interval (#108). ``closes`` is {symbol: {hour open time in ms: close}}, with None
    for a symbol whose request failed.

    A record still inside the interval or without both BTC prices is left out, and so
    is a coin without both prices: a missing price never counts as a 0% change.
    """
    returns = []
    for record in records:
        if not _reached_interval(record, now):
            continue
        exit_ms = _learning_exit_hour(record) * 1000
        entry_prices = record.get("entry_prices") or {}
        changes = {}
        for coin in {BENCHMARK_SYMBOL, *record.get("portfolio", ())}:
            entry, exit_price = entry_prices.get(coin), (closes.get(coin) or {}).get(exit_ms)
            if entry and exit_price:
                changes[coin] = (exit_price - entry) / entry
        if BENCHMARK_SYMBOL in changes:
            returns.append({
                "timestamp": record["timestamp"],
                "performance": {c: changes[c] for c in record.get("portfolio", ()) if c in changes},
                "btc_return": changes[BENCHMARK_SYMBOL],
            })
    return returns


def history_samples(universe, returns):
    """
    Learning samples per coin of ``universe``: each past pick's return minus BTC's
    over the same interval, in percentage points, capped at MAX_PER_RECORD_ADJUSTMENT.
    ``returns`` comes from ``fixed_interval_returns``, not straight from history.

    A coin's sample less than SAME_RUN_SECONDS after its last counted one is left out:
    a quant and an LLM run made together measure almost the same interval (#109).
    """
    samples = {coin: [] for coin in universe}
    counted_at = {}
    for record in sorted(returns, key=lambda r: r["timestamp"]):
        timestamp = record["timestamp"]
        for coin, p_change in record["performance"].items():
            if coin in samples and timestamp - counted_at.get(coin, float("-inf")) >= SAME_RUN_SECONDS:
                counted_at[coin] = timestamp
                raw = (p_change - record["btc_return"]) * 100
                capped = max(-MAX_PER_RECORD_ADJUSTMENT, min(MAX_PER_RECORD_ADJUSTMENT, raw))
                samples[coin].append(capped)
    return samples


def history_adjustments(universe, returns):
    """
    {coin: adjustment} for the coins of ``universe`` that have learning samples: their
    average, pulled towards 0 when there are few (LEARNING_SHRINK_SAMPLES, #109).
    """
    return {
        coin: sum(samples) / (len(samples) + LEARNING_SHRINK_SAMPLES)
        for coin, samples in history_samples(universe, returns).items() if samples
    }


def load_coin_scores(universe, past_returns, sentiment_impacts=None, technical_indicators=None):
    """
    Pure function that calculates heuristic scores for the coin universe.

    The history adjustment comes from ``history_adjustments``, and ``past_returns``
    from ``fixed_interval_returns``.

    :return: (scores, breakdowns) where scores is dict[str, float] and
             breakdowns is dict[str, dict] of intended score components.
    """
    scores = {coin: INITIAL_SCORE for coin in universe}
    breakdowns = {
        coin: {
            "base": INITIAL_SCORE,
            "history_adjustment": 0.0,
            "news_adjustment": 0.0,
            "news_headline": None,
            "news_sentiment": None,
            "rsi": RSI_NEUTRAL,
            "rsi_adjustment": 0.0,
            "macd": 0.0,
            "signal": 0.0,
            "macd_adjustment": 0.0,
            "score": INITIAL_SCORE,
        }
        for coin in universe
    }

    for coin, adjustment in history_adjustments(universe, past_returns).items():
        breakdowns[coin]["history_adjustment"] = adjustment
        scores[coin] = max(SCORE_FLOOR, min(SCORE_CEILING, scores[coin] + adjustment))

    if sentiment_impacts:
        for impact in sentiment_impacts:
            coin = impact["coin"]
            if coin in scores:
                breakdowns[coin]["news_adjustment"] += impact["adjustment"]
                if "headline" in impact:
                    breakdowns[coin]["news_headline"] = impact["headline"]
                if "sentiment" in impact:
                    breakdowns[coin]["news_sentiment"] = impact["sentiment"]
                scores[coin] = max(SCORE_FLOOR, min(SCORE_CEILING, scores[coin] + impact["adjustment"]))

    if technical_indicators:
        for coin in scores:
            ti = technical_indicators.get(coin, {"rsi": RSI_NEUTRAL, "macd": 0.0, "signal": 0.0})
            rsi = ti["rsi"]
            macd = ti["macd"]
            signal = ti["signal"]
            breakdowns[coin]["rsi"] = rsi
            breakdowns[coin]["macd"] = macd
            breakdowns[coin]["signal"] = signal

            if rsi < RSI_OVERSOLD:
                rsi_adj = RSI_ADJUSTMENT
            elif rsi > RSI_OVERBOUGHT:
                rsi_adj = -RSI_ADJUSTMENT
            else:
                rsi_adj = 0.0

            if macd > signal:
                macd_adj = MACD_ADJUSTMENT
            elif macd < signal:
                macd_adj = -MACD_ADJUSTMENT
            else:
                macd_adj = 0.0

            breakdowns[coin]["rsi_adjustment"] = rsi_adj
            breakdowns[coin]["macd_adjustment"] = macd_adj
            scores[coin] += rsi_adj
            scores[coin] += macd_adj
            scores[coin] = max(SCORE_FLOOR, min(SCORE_CEILING, scores[coin]))

    for coin in scores:
        breakdowns[coin]["score"] = scores[coin]

    return scores, breakdowns


def compute_bucket_stats(bucket_symbols, scores):
    """Rank coins in a variance bucket by score (desc), then symbol (asc)."""
    if not bucket_symbols:
        return {}
    size = len(bucket_symbols)
    avg = sum(scores.get(symbol, INITIAL_SCORE) for symbol in bucket_symbols) / size
    ranked = sorted(
        bucket_symbols,
        key=lambda symbol: (-scores.get(symbol, INITIAL_SCORE), symbol),
    )
    stats = {}
    for index, symbol in enumerate(ranked, start=1):
        stats[symbol] = {
            "bucket_size": size,
            "bucket_rank": index,
            "bucket_avg_score": avg,
        }
    return stats


SAMPLED_NOTE = "It was sampled with this weight, not chosen as a guaranteed top pick."


def format_pick_explanation(
    breakdown, bucket_stats, bucket_type, variance_percentile, display_name,
    selection_note=SAMPLED_NOTE,
):
    """Build the templated explanation paragraph for one pick."""
    parts = []
    percentile = int(round(variance_percentile if bucket_type == "Stable" else 100 - variance_percentile))
    direction = "lowest" if bucket_type == "Stable" else "highest"
    parts.append(
        f"{display_name} is in the {bucket_type} bucket "
        f"({direction} ~{percentile}% of 30-day variance among tradeable pairs this run)."
    )

    size = 0
    if bucket_stats:
        size = bucket_stats.get("bucket_size", 0) or 0
    if size:
        score = breakdown["score"]
        avg = bucket_stats["bucket_avg_score"]
        rank = bucket_stats["bucket_rank"]
        delta = score - avg
        abs_delta = abs(delta)
        if abs_delta >= 3:
            rel = "well above" if delta > 0 else "well below"
        elif abs_delta >= 1:
            rel = "above" if delta > 0 else "below"
        else:
            rel = "near"
        parts.append(
            f"Score {score:.2f} is {rel} the {bucket_type} average of {avg:.2f} "
            f"(rank {rank} of {size} by score)."
        )

    history_adjustment = breakdown.get("history_adjustment", 0.0)
    if history_adjustment != 0:
        kind = "bonus" if history_adjustment > 0 else "penalty"
        parts.append(f"Past picks, measured against BTC, added a {kind} of {history_adjustment:+.2f}.")

    news_adjustment = breakdown.get("news_adjustment", 0.0)
    if news_adjustment != 0:
        sentiment = breakdown.get("news_sentiment")
        if not sentiment:
            sentiment = "Bullish" if news_adjustment > 0 else "Bearish"
        headline = breakdown.get("news_headline") or ""
        if len(headline) > 80:
            headline = headline[:80] + "..."
        parts.append(f"{sentiment} news ({headline}) added {news_adjustment:+.2f}.")

    rsi = breakdown.get("rsi", RSI_NEUTRAL)
    if rsi < RSI_OVERSOLD:
        rsi_clause = f"oversold; {RSI_ADJUSTMENT:+.1f}"
    elif rsi > RSI_OVERBOUGHT:
        rsi_clause = f"overbought; {-RSI_ADJUSTMENT:+.1f}"
    else:
        rsi_clause = "neutral; no RSI adjustment"
    parts.append(f"RSI {rsi:.1f} is {rsi_clause}.")

    macd = breakdown.get("macd", 0.0)
    signal = breakdown.get("signal", 0.0)
    if macd > signal:
        macd_clause = f"above its signal ({MACD_ADJUSTMENT:+.1f})"
    elif macd < signal:
        macd_clause = f"below its signal ({-MACD_ADJUSTMENT:+.1f})"
    else:
        macd_clause = "even with its signal (no MACD adjustment)"
    parts.append(f"MACD is {macd_clause}.")

    parts.append(selection_note)

    unclamped = (
        breakdown.get("base", INITIAL_SCORE)
        + breakdown.get("history_adjustment", 0.0)
        + breakdown.get("news_adjustment", 0.0)
        + breakdown.get("rsi_adjustment", 0.0)
        + breakdown.get("macd_adjustment", 0.0)
    )
    score = breakdown["score"]
    if unclamped > SCORE_CEILING and score == SCORE_CEILING:
        parts.append(f"The total was clamped to the {SCORE_CEILING:.1f} score limit.")
    elif unclamped < SCORE_FLOOR and score == SCORE_FLOOR:
        parts.append(f"The total was clamped to the {SCORE_FLOOR:.1f} score limit.")

    return " ".join(parts)

class ConstraintError(ValueError):
    """The user's portfolio constraints cannot be met in this run."""


def base_symbol(symbol):
    """'BTCUSDT' -> 'BTC'. Symbols without the quote asset are returned as they are."""
    if symbol.endswith(QUOTE_ASSET) and len(symbol) > len(QUOTE_ASSET):
        return symbol[:-len(QUOTE_ASSET)]
    return symbol


def theme_of(symbol):
    """Theme from the explicit COIN_THEMES map, or None for a coin that is not listed."""
    return COIN_THEMES.get(base_symbol(symbol))


@dataclass(frozen=True)
class Constraints:
    """
    User constraints on a run. ``exclude`` and ``include`` hold pair symbols
    ("BTCUSDT"); ``max_per_theme`` caps picks of one theme per bucket (0 = no cap).
    """

    exclude: frozenset = frozenset()
    include: frozenset = frozenset()
    max_per_theme: int = 0

    @classmethod
    def from_bases(cls, exclude=(), include=(), max_per_theme=0):
        return cls(
            exclude=frozenset(f"{base}{QUOTE_ASSET}" for base in exclude),
            include=frozenset(f"{base}{QUOTE_ASSET}" for base in include),
            max_per_theme=max_per_theme or 0,
        )

    @property
    def active(self):
        return bool(self.exclude or self.include or self.max_per_theme)


NO_CONSTRAINTS = Constraints()


def theme_cap_allows(chosen, candidate, max_per_theme):
    """True if adding ``candidate`` keeps every theme in ``chosen`` within the cap."""
    theme = theme_of(candidate)
    if not max_per_theme or theme is None:
        return True
    return sum(1 for coin in chosen if theme_of(coin) == theme) < max_per_theme


def plan_constraints(buckets, counts, constraints):
    """
    Check that each bucket can be filled under the constraints.

    :param buckets: bucket name -> available symbols (excluded coins already removed)
    :param counts: bucket name -> number of picks wanted
    :return: bucket name -> always-include coins that fall in that bucket
    :raises ConstraintError: with a message that says which constraint cannot be met
    """
    located = {coin for coins in buckets.values() for coin in coins}
    missing = sorted(base_symbol(coin) for coin in constraints.include - located)
    if missing:
        raise ConstraintError(
            f"Always-include coin(s) not in this run's tradeable universe: {', '.join(missing)}."
        )

    cap = constraints.max_per_theme
    required = {}
    for bucket, available in buckets.items():
        count = counts[bucket]
        required[bucket] = [coin for coin in available if coin in constraints.include]
        if len(required[bucket]) > count:
            raise ConstraintError(
                f"{len(required[bucket])} always-include coins fall in the {bucket} bucket, "
                f"which has room for {count}."
            )
        if cap:
            crowded = Counter(theme_of(coin) for coin in required[bucket] if theme_of(coin))
            for theme, n in sorted(crowded.items()):
                if n > cap:
                    raise ConstraintError(
                        f"Always-include coins put {n} {theme} coins in the {bucket} bucket, "
                        f"above the theme cap of {cap}."
                    )
        themes = Counter(theme_of(coin) for coin in available)
        untagged = themes.pop(None, 0)
        capacity = untagged + sum(min(n, cap) if cap else n for n in themes.values())
        if capacity < count:
            raise ConstraintError(
                f"The {bucket} bucket can fill only {capacity} of {count} picks "
                "after the exclude list and theme cap. Exclude fewer coins, raise the "
                "theme cap or lower the count."
            )
    return required


def sample_bucket(population, k, scores, required=(), max_per_theme=0):
    """
    Score-weighted sample of ``k`` unique coins. ``required`` coins come first;
    a coin whose theme already has ``max_per_theme`` picks is skipped.
    """
    selected = list(required)[:k]
    pool = [coin for coin in population if coin not in selected]
    while len(selected) < k:
        pool = [coin for coin in pool if theme_cap_allows(selected, coin, max_per_theme)]
        if not pool:
            break
        weights = [scores.get(coin, INITIAL_SCORE) for coin in pool]
        choice = random.choices(pool, weights=weights, k=1)[0]
        selected.append(choice)
        pool.remove(choice)
    return selected


def last_portfolio_winners(history, min_return=HOLD_WINNER_MIN_RETURN):
    """
    Coins of the newest saved portfolio whose return is above ``min_return``,
    as coin -> return, best first. Empty when the newest record is not evaluated
    yet (too young), so a run then picks a fresh portfolio.
    """
    if not history:
        return {}
    newest = max(history, key=lambda record: record.get("timestamp", 0))
    if not newest.get("evaluated"):
        return {}
    gains = (newest.get("performance") or {}).items()
    winners = sorted(
        ((coin, change) for coin, change in gains if change > min_return),
        key=lambda item: (-item[1], item[0]),
    )
    return dict(winners)


def _with_held(bucket, count, required, held, max_per_theme):
    """
    ``required`` plus the ``held`` coins that are in ``bucket``, in ``held`` order,
    while there is room for ``count`` picks and the theme cap allows.
    """
    keep = list(required)
    for coin in held:
        if len(keep) >= count:
            break
        if coin in bucket and coin not in keep and theme_cap_allows(keep, coin, max_per_theme):
            keep.append(coin)
    return keep


def pick_portfolio(
    available_stable, available_volatile, scores,
    stable_count=DEFAULT_STABLE_COUNT, volatile_count=DEFAULT_VOLATILE_COUNT,
    constraints=NO_CONSTRAINTS, held=(),
):
    """
    Pure function that selects stable and volatile picks based on scores.

    Without constraints a bucket that is smaller than its count gives fewer picks.
    With constraints (see ``Constraints``) excluded coins are skipped, always-include
    coins are picked first, the theme cap holds per bucket, and a bucket that cannot
    be filled raises ``ConstraintError``.

    ``held`` coins (hold-winners mode, best first) are kept in whichever bucket they
    are available in this run, after the always-include coins and within the count
    and theme cap; the rest of each bucket is sampled. A held coin that is not
    available (excluded, or no market data) is dropped.

    :param available_stable: List of stable symbols sorted by variance (lowest first)
    :param available_volatile: List of volatile symbols sorted by variance
    :param scores: Dict of symbol -> score
    :param stable_count: Number of stable coins to select
    :param volatile_count: Number of volatile coins to select
    :param constraints: Optional ``Constraints``
    :param held: Optional coins to keep from the last portfolio, best first
    :return: (selected_stable_picks, selected_volatile_picks)
    """
    if not constraints.active:
        picks = []
        for available, count in (
            (available_stable, stable_count), (available_volatile, volatile_count),
        ):
            k = min(count, len(available))
            picks.append(sample_bucket(available, k, scores, _with_held(available, k, (), held, 0)))
        return picks[0], picks[1]

    buckets = {
        "Stable": [c for c in available_stable if c not in constraints.exclude],
        "Volatile": [c for c in available_volatile if c not in constraints.exclude],
    }
    counts = {"Stable": stable_count, "Volatile": volatile_count}
    required = plan_constraints(buckets, counts, constraints)
    picks = {
        bucket: sample_bucket(
            buckets[bucket], counts[bucket], scores,
            _with_held(
                buckets[bucket], counts[bucket], required[bucket], held, constraints.max_per_theme
            ),
            constraints.max_per_theme,
        )
        for bucket in buckets
    }
    return picks["Stable"], picks["Volatile"]


def portfolio_return(performance):
    """Equal-weight return of one evaluated portfolio, or None when it has no coins."""
    if not performance:
        return None
    return sum(performance.values()) / len(performance)


def benchmark_return(entry_prices, current_prices, symbol=BENCHMARK_SYMBOL):
    """
    Return of holding ``symbol`` over the same interval as a saved portfolio.

    None when either price is missing or not positive (older records without a
    saved benchmark price, or a failed fetch), so a missing price is never read
    as a -100% loss.
    """
    entry = entry_prices.get(symbol, 0)
    current = current_prices.get(symbol, 0)
    if entry > 0 and current > 0:
        return (current - entry) / entry
    return None


def evaluate_performance(unevaluated_records, current_prices, history, tradeable_symbols=None):
    """
    Pure function that evaluates the performance of unevaluated past records.

    Each result also has ``portfolio_return`` (equal-weight average) and
    ``btc_return`` (holding BTC over the same interval, None if a price is missing).
    ``unpriced`` lists the coins whose 0.0 change stands in for a missing price;
    it is left out when there are none.

    :param unevaluated_records: List of unevaluated history records
    :param current_prices: Dict of coin symbol -> current price
    :param history: The complete list of history records to be updated
    :param tradeable_symbols: Optional set/list of currently tradeable symbols to distinguish between fetch failure and delisting
    :return: (updated_history, results)
    """
    if tradeable_symbols is None:
        tradeable_symbols = set()
    else:
        tradeable_symbols = set(tradeable_symbols)

    results = []
    updated_history = [dict(r) for r in history]

    for record in unevaluated_records:
        portfolio = record["portfolio"]
        old_prices = record["entry_prices"]

        performance = {}
        unpriced = []
        for coin in portfolio:
            old_p = old_prices.get(coin, 0)
            curr_p = current_prices.get(coin, 0)
            if old_p > 0 and curr_p > 0:
                performance[coin] = (curr_p - old_p) / old_p
            elif curr_p == 0 and old_p > 0:
                if not tradeable_symbols or coin not in tradeable_symbols:
                    # Coin was delisted; record -100% performance loss
                    performance[coin] = -1.0
                else:
                    # Transient price fetch error, but coin still tradeable. Assume 0.0 change.
                    performance[coin] = 0.0
                    unpriced.append(coin)
            else:
                performance[coin] = 0.0
                unpriced.append(coin)

        evaluation = {
            "performance": performance,
            "portfolio_return": portfolio_return(performance),
            "btc_return": benchmark_return(old_prices, current_prices),
        }
        if unpriced:
            evaluation["unpriced"] = unpriced
        for r in updated_history:
            if r.get("timestamp") == record["timestamp"]:
                r.update(evaluation)
                r["evaluated"] = True
                break

        results.append({"timestamp": record["timestamp"], **evaluation})

    return updated_history, results
