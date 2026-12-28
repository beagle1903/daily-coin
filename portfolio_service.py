"""
Shared portfolio generation service used by both CLI (main.py) and API (server.py).
"""
import asyncio
import dataclasses
import time
import weakref

from binance_client import (
    fetch_all_market_data,
    get_current_prices,
    get_hourly_closes,
    get_tradeable_symbols,
    mock_serve_count,
)
from constants import (
    BENCHMARK_SYMBOL,
    DEFAULT_LLM_MODEL,
    DEFAULT_VARIANCE_PERCENTILE,
    MIN_EVALUATION_AGE_SECONDS,
    NEWS_ANALYZE_LIMIT,
    NEWS_DISPLAY_LIMIT,
    TRADEABLE_UNIVERSE_SIZE,
)
from history import get_unevaluated_records, load_history, record_run
from llm_client import LLM_UNAVAILABLE, LLMError, require_api_key
from llm_selection import build_shortlist, build_user_prompt, choose_with_llm, validate_options
from logic import (
    ConstraintError,
    Constraints,
    base_symbol,
    compute_bucket_stats,
    evaluate_performance,
    fixed_interval_returns,
    format_pick_explanation,
    last_portfolio_winners,
    learning_price_ranges,
    learning_records,
    load_coin_scores,
    pick_portfolio,
    theme_cap_allows,
    theme_of,
)
from news import analyze_news_impact, get_latest_news

INCLUDED_NOTE = "It is always included by your settings."


def held_note(change):
    return f"It was held from the last portfolio, where it gained {change * 100:+.2f}%."


def _fill_bucket(picks, candidates, count, prices, scores, required=(), max_per_theme=0):
    """
    Keep the picks that have a non-zero price, then add the highest-scoring other
    candidates with a price (within the theme cap) until ``count`` is reached.
    Returned best score first.

    :raises ConstraintError: when an always-include coin has no current price.
    """
    unpriced = sorted(base_symbol(coin) for coin in required if prices.get(coin, 0.0) <= 0)
    if unpriced:
        raise ConstraintError(f"No current price for always-include coin(s): {', '.join(unpriced)}.")
    filled = [coin for coin in picks if prices.get(coin, 0.0) > 0]
    chosen = set(picks)
    for candidate in sorted(candidates, key=lambda coin: scores[coin], reverse=True):
        if len(filled) >= count:
            break
        if (
            candidate not in chosen
            and prices.get(candidate, 0.0) > 0
            and theme_cap_allows(filled, candidate, max_per_theme)
        ):
            filled.append(candidate)
    return sorted(filled, key=lambda coin: scores[coin], reverse=True)


# One lock per event loop. A module-level asyncio.Lock would be tied to the first
# loop that waits on it, and the CLI and the tests each run their own loop.
_run_locks: "weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock]" = (
    weakref.WeakKeyDictionary()
)


def _run_lock() -> asyncio.Lock:
    loop = asyncio.get_running_loop()
    lock = _run_locks.get(loop)
    if lock is None:
        lock = _run_locks[loop] = asyncio.Lock()
    return lock


async def _select_with_llm(
    *, provider, model, available, quant, prices, scores, breakdowns, market_data, settings,
    constraints,
):
    """
    Let the model replace the quant picks from a per-bucket shortlist.

    :return: (picks by bucket, selection metadata)
    """
    counts = {bucket: len(coins) for bucket, coins in quant.items()}
    shortlists = {
        bucket: build_shortlist(available[bucket], quant[bucket], prices, scores)
        for bucket in quant
    }
    prompt = build_user_prompt(
        shortlists, counts, breakdowns, market_data, prices, settings, constraints
    )
    reasons, attempts = await asyncio.to_thread(
        choose_with_llm, model, prompt, shortlists, counts, constraints
    )

    chosen = {
        bucket: sorted((c for c in coins if c in reasons), key=lambda c: scores[c], reverse=True)
        for bucket, coins in shortlists.items()
    }
    quant_picks = [coin for coins in quant.values() for coin in coins]
    llm_picks = [coin for coins in chosen.values() for coin in coins]
    selection = {
        "mode": "llm",
        "provider": provider,
        "model": model,
        "attempts": attempts,
        "shortlist_size": sum(len(coins) for coins in shortlists.values()),
        "replaced": [coin for coin in quant_picks if coin not in reasons],
        "added": [coin for coin in llm_picks if coin not in quant_picks],
        "reasons": {coin: reasons[coin] for coin in llm_picks},
    }
    return chosen, selection


async def generate_portfolio(
    stable_count: int,
    volatile_count: int,
    variance_percentile: float = DEFAULT_VARIANCE_PERCENTILE,
    selection_mode: str = "quant",
    llm_provider: str = "openrouter",
    llm_model: str | None = None,
    exclude_symbols=(),
    include_symbols=(),
    max_per_theme: int = 0,
    hold_winners: bool = False,
):
    """
    Runs the pipeline. Runs in the same process are serialized: a second request
    waits for the first to finish, so each run sees the history the previous one
    saved. Runs in different processes (the CLI next to the API) are kept
    consistent by the single locked history write in ``history.record_run``.

    ``selection_mode="llm"`` lets a language model choose from a shortlist; the
    result then also has ``selection`` metadata and a ``reason`` per pick.

    ``exclude_symbols`` and ``include_symbols`` are base tickers ("BTC") never or
    always picked; ``max_per_theme`` caps picks of one theme per bucket (0 = off).
    Both selection modes respect them.

    ``hold_winners`` keeps the coins that gained in the newest saved portfolio (once
    it is evaluated) and picks only the other slots; the result then has
    ``held_winners``, and each kept pick has ``held_return``.

    :raises ValueError: for invalid selection options.
    :raises ConstraintError: when the constraints cannot be met this run. Past
        evaluations are still saved; no new portfolio is.
    :raises LLMError: when the LLM mode cannot produce a checked answer. Past
        evaluations are still saved; no new portfolio is.
    """
    validate_options(selection_mode, llm_provider, llm_model)
    model = None
    if selection_mode == "llm":
        require_api_key()  # fail before any slow work
        model = llm_model or DEFAULT_LLM_MODEL
    constraints = Constraints.from_bases(exclude_symbols, include_symbols, max_per_theme)
    async with _run_lock():
        return await _generate_portfolio(
            stable_count, volatile_count, variance_percentile, llm_provider, model, constraints,
            hold_winners,
        )


async def _generate_portfolio(
    stable_count: int,
    volatile_count: int,
    variance_percentile: float,
    llm_provider: str,
    model: str | None,
    constraints: Constraints,
    hold_winners: bool = False,
):
    """
    Full portfolio generation pipeline:
    1. Load history once
    2. Evaluate past portfolios
    3. Fetch symbols, news, market data concurrently
    4. Score, pick, and verify prices
    5. Persist and return results

    Binance and file calls are blocking, so they run in worker threads and the
    event loop stays free to answer other API requests meanwhile. History is
    written once, at the end of the run: the evaluated records and the new record
    together.

    If Binance was unavailable and any step fell back to mock data, the run is
    display-only: past records are not evaluated against mock prices, the new
    portfolio is not saved to history, and the result has ``mock`` set to True.

    Pending records younger than MIN_EVALUATION_AGE_SECONDS are not evaluated yet;
    ``held_evaluations`` is how many were left for a later run.

    :returns: dict with keys: evaluation_results, held_evaluations, news,
              sentiment_impacts, portfolio (list of dicts), mock
              OR dict with an 'error' key on failure.
    """
    mock_mark = mock_serve_count()

    def used_mock():
        return mock_serve_count() != mock_mark

    # 1. Load history once
    history = await asyncio.to_thread(load_history)
    # Only records past the minimum holding time are evaluated; younger ones stay pending
    unevaluated = get_unevaluated_records(
        history=history, min_age_seconds=MIN_EVALUATION_AGE_SECONDS
    )
    held_evaluations = len(get_unevaluated_records(history=history)) - len(unevaluated)
    evaluation_results = []
    # Evaluations by record timestamp, saved with the run's other changes
    evaluations_by_timestamp = {}

    async def save(portfolio=None, prices=None, picks=None, selection=None):
        if evaluations_by_timestamp or portfolio is not None:
            extra = {} if selection is None else {"selection": selection}
            await asyncio.to_thread(
                record_run, evaluations_by_timestamp, portfolio, prices, picks, **extra
            )

    # 2. Get tradeable symbols
    valid_symbols = await asyncio.to_thread(get_tradeable_symbols, limit=TRADEABLE_UNIVERSE_SIZE)
    if not valid_symbols:
        return {"error": "Could not fetch valid symbols from Binance."}

    if unevaluated and not used_mock():
        # The benchmark is priced too, to compare each portfolio with holding BTC
        all_coins = {BENCHMARK_SYMBOL}
        for record in unevaluated:
            all_coins.update(record["portfolio"])

        current_prices = await asyncio.to_thread(get_current_prices, list(all_coins))
        # Records stay pending if the prices came from the mock fallback
        if not used_mock():
            updated_history, results = evaluate_performance(unevaluated, current_prices, history, valid_symbols)
            evaluation_results = results
            evaluations_by_timestamp = {
                r["timestamp"]: {k: v for k, v in r.items() if k != "timestamp"} for r in results
            }
            # Score this run with the new results; they are saved at the end
            history = updated_history

    # Hold-winners mode: gainers of the newest portfolio, judged on the evaluation above
    winners = last_portfolio_winners(history) if hold_winners else {}

    # 3. Fetch news and market data concurrently
    # Sentiment uses the wider set of headlines; only the newest few are displayed
    news_task = get_latest_news(limit=NEWS_ANALYZE_LIMIT)
    market_data_task = fetch_all_market_data(valid_symbols)

    news_items, market_data = await asyncio.gather(news_task, market_data_task)

    impacts = []
    if news_items:
        impacts = analyze_news_impact(news_items, valid_symbols)

    # 4. Categorize symbols based on variance
    sorted_symbols = sorted(
        [s for s in valid_symbols if s in market_data],
        key=lambda x: market_data[x]["variance"]
    )
    if not sorted_symbols:
        await save()
        return {"error": "No valid market data retrieved from Binance."}

    threshold_idx = max(1, int(len(sorted_symbols) * (variance_percentile / 100.0)))
    # Excluded coins are dropped after the split, so excluding does not move the threshold
    available_stable = [s for s in sorted_symbols[:threshold_idx] if s not in constraints.exclude]
    available_volatile = [s for s in sorted_symbols[threshold_idx:] if s not in constraints.exclude]

    universe = available_stable + available_volatile

    # Past picks are measured over a fixed interval, not by the evaluation above (#108)
    now = time.time()
    past_records = learning_records(history, now)
    needed = {*universe, BENCHMARK_SYMBOL}
    ranges = {
        coin: span for coin, span in learning_price_ranges(past_records, now).items()
        if coin in needed
    }
    closes = await get_hourly_closes(ranges) if ranges else {}
    scores, breakdowns = load_coin_scores(
        universe, fixed_interval_returns(past_records, closes, now), impacts, market_data
    )

    # 5. Pick portfolio (raises ConstraintError if the constraints cannot be met)
    try:
        stable_picks, volatile_picks = pick_portfolio(
            available_stable, available_volatile, scores,
            stable_count=stable_count, volatile_count=volatile_count,
            constraints=constraints, held=list(winners),
        )
    except ConstraintError:
        await save()
        raise

    # 6. Keep picks that have a non-zero price; top each bucket up from the
    #    remaining candidates by score
    picked = set(stable_picks + volatile_picks)
    prices = await asyncio.to_thread(get_current_prices, stable_picks + volatile_picks)
    # The benchmark's entry price is saved with the record even if BTC is not in
    # the universe, so the next evaluation can compare against it
    remaining = [s for s in universe if s not in picked]
    if BENCHMARK_SYMBOL not in picked and BENCHMARK_SYMBOL not in remaining:
        remaining.append(BENCHMARK_SYMBOL)
    if remaining:
        prices.update(await asyncio.to_thread(get_current_prices, remaining))

    cap = constraints.max_per_theme
    try:
        final_stable = _fill_bucket(
            stable_picks, available_stable, stable_count, prices, scores,
            [c for c in stable_picks if c in constraints.include], cap,
        )
        final_volatile = _fill_bucket(
            volatile_picks, available_volatile, volatile_count, prices, scores,
            [c for c in volatile_picks if c in constraints.include], cap,
        )
        # With constraints a bucket must be filled, also after unpriced coins drop out
        if constraints.active:
            for bucket, final, count in (
                ("Stable", final_stable, stable_count),
                ("Volatile", final_volatile, volatile_count),
            ):
                if len(final) < count:
                    raise ConstraintError(
                        f"The {bucket} bucket can fill only {len(final)} of {count} picks "
                        "with coins that have a current price under the constraints."
                    )
    except ConstraintError:
        await save()
        raise
    final_portfolio = final_stable + final_volatile
    held = [coin for coin in final_portfolio if coin in winners]

    if not final_portfolio:
        await save()
        return {"error": "Could not find any coins with non-zero prices."}

    # LLM mode: the quant picks above set the bucket counts and join the shortlist
    selection = None
    if model is not None:
        try:
            if used_mock():
                raise LLMError(
                    LLM_UNAVAILABLE,
                    "Binance is unavailable; LLM selection does not run on mock data.",
                )
            chosen, selection = await _select_with_llm(
                provider=llm_provider,
                model=model,
                available={"Stable": available_stable, "Volatile": available_volatile},
                quant={"Stable": final_stable, "Volatile": final_volatile},
                prices=prices,
                scores=scores,
                breakdowns=breakdowns,
                market_data=market_data,
                settings={
                    "stable_count": stable_count,
                    "volatile_count": volatile_count,
                    "variance_percentile": variance_percentile,
                },
                # Held coins are fixed: the model must keep them like always-include coins
                constraints=dataclasses.replace(
                    constraints, include=constraints.include | frozenset(held)
                ),
            )
        except LLMError:
            await save()
            raise
        final_stable, final_volatile = chosen["Stable"], chosen["Volatile"]
        final_portfolio = final_stable + final_volatile

    is_mock = used_mock()

    # Build structured result
    bucket_stats = {
        "Stable": compute_bucket_stats(available_stable, scores),
        "Volatile": compute_bucket_stats(available_volatile, scores),
    }
    stable_set = set(final_stable)
    portfolio_items = []
    for coin in final_portfolio:
        display_name = coin.replace("USDT", "")
        bucket_type = "Stable" if coin in stable_set else "Volatile"
        breakdown = breakdowns[coin]
        stats = bucket_stats[bucket_type][coin]
        if selection is not None:
            note = {"selection_note": f"It was chosen by the model {model} from a shortlist."}
        elif coin in constraints.include:
            note = {"selection_note": INCLUDED_NOTE}
        elif coin in winners:
            note = {"selection_note": held_note(winners[coin])}
        else:
            note = {}
        explanation = {
            "summary": format_pick_explanation(
                breakdown, stats, bucket_type, variance_percentile, display_name, **note
            ),
            **breakdown,
            **stats,
        }
        portfolio_items.append({
            "coin": coin,
            "display_name": display_name,
            "type": bucket_type,
            "theme": theme_of(coin),
            "price": prices[coin],
            "score": scores[coin],
            "rsi": breakdown["rsi"],
            "variance": market_data[coin]["variance"],
            "explanation": explanation,
        })
        if selection is not None:
            portfolio_items[-1]["reason"] = selection["reasons"][coin]
        if coin in winners:
            portfolio_items[-1]["held_return"] = winners[coin]

    if is_mock:
        await save()
    else:
        await save(final_portfolio, prices, portfolio_items, selection)

    result = {
        "evaluation_results": evaluation_results,
        "held_evaluations": held_evaluations,
        "news": news_items[:NEWS_DISPLAY_LIMIT],
        "sentiment_impacts": impacts,
        "portfolio": portfolio_items,
        "mock": is_mock,
    }
    if selection is not None:
        result["selection"] = selection
    if hold_winners:
        result["held_winners"] = [coin for coin in final_portfolio if coin in winners]
    return result
