import pytest

from constants import LEARNING_INTERVAL_SECONDS
from logic import (
    benchmark_return,
    compute_bucket_stats,
    evaluate_performance,
    fixed_interval_returns,
    format_pick_explanation,
    history_samples,
    learning_price_ranges,
    load_coin_scores,
    pick_portfolio,
    portfolio_return,
)


def test_load_coin_scores():
    universe = ["BTCUSDT", "ETHUSDT", "SOLUSDT"]
    past_returns = [{
        "timestamp": 1,
        "performance": {
            "BTCUSDT": 0.05,
            "ETHUSDT": -0.02
        },
        "btc_return": 0.0,
    }]
    sentiment_impacts = [
        {"coin": "BTCUSDT", "adjustment": 0.5, "headline": "Bitcoin rallies", "sentiment": "Bullish"}
    ]
    technical_indicators = {
        "BTCUSDT": {"rsi": 25.0, "macd": 0.1, "signal": 0.0},
        "ETHUSDT": {"rsi": 75.0, "macd": -0.1, "signal": 0.0},
        "SOLUSDT": {"rsi": 50.0, "macd": 0.0, "signal": 0.0}
    }

    scores, breakdowns = load_coin_scores(universe, past_returns, sentiment_impacts, technical_indicators)
    # One sample counts for a third (#109): +5 becomes +5/3 and -2 becomes -2/3
    assert scores["BTCUSDT"] == pytest.approx(13.5 + 5 / 3)
    assert scores["ETHUSDT"] == pytest.approx(7 - 2 / 3)
    assert scores["SOLUSDT"] == 10.0

    btc = breakdowns["BTCUSDT"]
    assert btc["base"] == 10.0
    assert btc["history_adjustment"] == pytest.approx(5 / 3)
    assert btc["news_adjustment"] == 0.5
    assert btc["news_headline"] == "Bitcoin rallies"
    assert btc["news_sentiment"] == "Bullish"
    assert btc["rsi"] == 25.0
    assert btc["rsi_adjustment"] == 2.0
    assert btc["macd"] == 0.1
    assert btc["signal"] == 0.0
    assert btc["macd_adjustment"] == 1.0
    assert btc["score"] == scores["BTCUSDT"]

    eth = breakdowns["ETHUSDT"]
    assert eth["history_adjustment"] == pytest.approx(-2 / 3)
    assert eth["news_adjustment"] == 0.0
    assert eth["news_headline"] is None
    assert eth["news_sentiment"] is None
    assert eth["rsi_adjustment"] == -2.0
    assert eth["macd_adjustment"] == -1.0
    assert eth["score"] == scores["ETHUSDT"]

    sol = breakdowns["SOLUSDT"]
    assert sol["history_adjustment"] == 0.0
    assert sol["news_adjustment"] == 0.0
    assert sol["rsi_adjustment"] == 0.0
    assert sol["macd_adjustment"] == 0.0
    assert sol["score"] == 10.0

def test_pick_portfolio():
    available_stable = ["USDT", "USDC"]
    available_volatile = ["BTC", "ETH", "SOL"]
    scores = {"USDT": 10.0, "USDC": 10.0, "BTC": 10.0, "ETH": 10.0, "SOL": 10.0}
    
    stable_picks, volatile_picks = pick_portfolio(available_stable, available_volatile, scores, stable_count=1, volatile_count=2)
    assert len(stable_picks) == 1
    assert len(volatile_picks) == 2
    assert stable_picks[0] in available_stable
    assert volatile_picks[0] in available_volatile
    assert volatile_picks[1] in available_volatile

def test_evaluate_performance():
    unevaluated = [
        {
            "timestamp": 123456,
            "portfolio": ["BTCUSDT", "ETHUSDT", "DELISTEDUSDT"],
            "entry_prices": {"BTCUSDT": 100.0, "ETHUSDT": 50.0, "DELISTEDUSDT": 10.0}
        }
    ]
    current_prices = {
        "BTCUSDT": 110.0,
        "ETHUSDT": 45.0,
        "DELISTEDUSDT": 0.0
    }
    history = [
        {
            "timestamp": 123456,
            "portfolio": ["BTCUSDT", "ETHUSDT", "DELISTEDUSDT"],
            "entry_prices": {"BTCUSDT": 100.0, "ETHUSDT": 50.0, "DELISTEDUSDT": 10.0},
            "evaluated": False
        }
    ]
    
    updated_history, results = evaluate_performance(unevaluated, current_prices, history)
    
    assert len(results) == 1
    perf = results[0]["performance"]
    assert perf["BTCUSDT"] == pytest.approx(0.10)
    assert perf["ETHUSDT"] == pytest.approx(-0.10)
    assert perf["DELISTEDUSDT"] == pytest.approx(-1.0)
    
    assert updated_history[0]["evaluated"] is True
    assert updated_history[0]["performance"] == perf
    expected_average = (0.10 - 0.10 - 1.0) / 3
    assert results[0]["portfolio_return"] == pytest.approx(expected_average)
    assert results[0]["btc_return"] == pytest.approx(0.10)
    assert updated_history[0]["portfolio_return"] == pytest.approx(expected_average)
    assert updated_history[0]["btc_return"] == pytest.approx(0.10)


def test_evaluate_performance_compares_with_btc_outside_the_portfolio():
    record = {
        "timestamp": 1,
        "portfolio": ["ETHUSDT", "SOLUSDT"],
        "entry_prices": {"ETHUSDT": 100.0, "SOLUSDT": 10.0, "BTCUSDT": 50000.0},
    }
    current_prices = {"ETHUSDT": 110.0, "SOLUSDT": 12.0, "BTCUSDT": 52500.0}

    _, results = evaluate_performance([record], current_prices, [dict(record)])

    assert results[0]["portfolio_return"] == pytest.approx((0.10 + 0.20) / 2)
    assert results[0]["btc_return"] == pytest.approx(0.05)
    assert "BTCUSDT" not in results[0]["performance"]


@pytest.mark.parametrize(
    "entry_prices, current_prices",
    [
        ({"ETHUSDT": 100.0}, {"ETHUSDT": 110.0, "BTCUSDT": 50000.0}),  # older record, no BTC entry
        ({"ETHUSDT": 100.0, "BTCUSDT": 50000.0}, {"ETHUSDT": 110.0}),  # BTC fetch failed
        ({"ETHUSDT": 100.0, "BTCUSDT": 50000.0}, {"ETHUSDT": 110.0, "BTCUSDT": 0.0}),
    ],
)
def test_missing_btc_price_gives_no_btc_return_not_a_loss(entry_prices, current_prices):
    record = {"timestamp": 1, "portfolio": ["ETHUSDT"], "entry_prices": entry_prices}

    updated, results = evaluate_performance([record], current_prices, [dict(record)], ["ETHUSDT", "BTCUSDT"])

    assert results[0]["btc_return"] is None
    assert results[0]["portfolio_return"] == pytest.approx(0.10)
    assert updated[0]["btc_return"] is None


def test_portfolio_return_of_empty_performance_is_none():
    assert portfolio_return({}) is None
    assert portfolio_return({"A": 0.1, "B": -0.3}) == pytest.approx(-0.1)


def test_benchmark_return_uses_the_given_symbol():
    assert benchmark_return({"ETHUSDT": 10.0}, {"ETHUSDT": 9.0}, symbol="ETHUSDT") == pytest.approx(-0.1)
    assert benchmark_return({}, {}) is None

def test_pick_portfolio_empty():
    stable_picks, volatile_picks = pick_portfolio([], [], {}, stable_count=1, volatile_count=2)
    assert len(stable_picks) == 0
    assert len(volatile_picks) == 0


def test_pick_portfolio_empty_stable_only():
    scores = {"BTC": 10.0, "ETH": 8.0}
    stable_picks, volatile_picks = pick_portfolio([], ["BTC", "ETH"], scores, stable_count=1, volatile_count=1)
    assert stable_picks == []
    assert len(volatile_picks) == 1
    assert volatile_picks[0] in {"BTC", "ETH"}

@pytest.mark.parametrize(
    "coin_return, btc_return, expected",
    [
        (0.02, 0.04, -2.0),  # rose less than BTC: penalty
        (-0.01, -0.04, 3.0),  # fell less than BTC: bonus
        (0.04, 0.04, 0.0),
        (0.20, 0.01, 5.0),  # capped
        (-0.01, 0.20, -5.0),  # the cap applies to the difference
    ],
)
def test_history_adjustment_is_relative_to_btc(coin_return, btc_return, expected):
    past_returns = [{"timestamp": 1, "performance": {"ETHUSDT": coin_return}, "btc_return": btc_return}]
    assert history_samples(["ETHUSDT"], past_returns) == {"ETHUSDT": [pytest.approx(expected)]}
    scores, breakdowns = load_coin_scores(["ETHUSDT"], past_returns)
    assert breakdowns["ETHUSDT"]["history_adjustment"] == pytest.approx(expected / 3)
    assert scores["ETHUSDT"] == pytest.approx(10.0 + expected / 3)


def past_return(timestamp, **changes):
    """What fixed_interval_returns gives for one record; BTC is flat."""
    return {
        "timestamp": timestamp,
        "performance": {f"{coin}USDT": change for coin, change in changes.items()},
        "btc_return": 0.0,
    }


def eth_adjustment(past_returns):
    return load_coin_scores(["ETHUSDT"], past_returns)[1]["ETHUSDT"]["history_adjustment"]


@pytest.mark.parametrize("count, expected", [(1, 1.0), (2, 1.5), (10, 2.5), (100, 3.0 * 100 / 102)])
def test_few_samples_pull_the_adjustment_towards_zero(count, expected):
    # Every sample is +3, so a plain average would be 3.0 whatever the count (#109)
    past_returns = [past_return(day * 86400, ETH=0.03) for day in range(count)]
    assert eth_adjustment(past_returns) == pytest.approx(expected)


def test_a_quant_and_an_llm_run_in_the_same_hour_count_once():
    quant, llm = past_return(1000, ETH=0.03, SOL=0.01), past_return(1300, ETH=0.031, ADA=0.02)
    samples = history_samples(["ETHUSDT", "SOLUSDT", "ADAUSDT"], [llm, quant])
    # The earlier run counts, whatever the order; a coin only the later run picked still counts
    assert samples == {"ETHUSDT": [pytest.approx(3.0)], "SOLUSDT": [pytest.approx(1.0)],
                       "ADAUSDT": [pytest.approx(2.0)]}
    assert eth_adjustment([quant, llm]) == eth_adjustment([quant]) == pytest.approx(1.0)


@pytest.mark.parametrize("seconds, kept", [
    ([0, 3599], 1),
    ([0, 3600], 2),
    ([0, 2400, 4800], 2),  # measured from the last counted run, so a chain does not merge
])
def test_same_run_boundary(seconds, kept):
    past_returns = [past_return(1000 + s, ETH=0.03) for s in seconds]
    assert len(history_samples(["ETHUSDT"], past_returns)["ETHUSDT"]) == kept


HOUR = 3600
SAVED = 1_760_000_000 // HOUR * HOUR + 1800  # half past an hour
EXIT_HOUR = SAVED - 1800 + LEARNING_INTERVAL_SECONDS  # opens the candle holding the 7-day mark


def saved_record(**extra):
    return {
        "timestamp": SAVED,
        "portfolio": ["ETHUSDT", "SOLUSDT"],
        "entry_prices": {"BTCUSDT": 100.0, "ETHUSDT": 10.0, "SOLUSDT": 1.0},
        **extra,
    }


def hourly_closes(**prices):
    return {f"{coin}USDT": {EXIT_HOUR * 1000: price} for coin, price in prices.items()}


CLOSES = hourly_closes(BTC=104.0, ETH=10.6, SOL=1.0)


@pytest.mark.parametrize("now", [
    SAVED + HOUR,
    SAVED + LEARNING_INTERVAL_SECONDS - 1,
    SAVED + LEARNING_INTERVAL_SECONDS,  # at the mark, but its candle is still open
    EXIT_HOUR + HOUR - 1,
])
def test_a_record_inside_the_learning_interval_is_skipped(now):
    # The run-to-run evaluation is not a substitute, and a price must not leak in early
    record = saved_record(evaluated=True, performance={"ETHUSDT": 0.5, "SOLUSDT": 0.5}, btc_return=0.0)
    assert learning_price_ranges([record], now) == {}
    assert fixed_interval_returns([record], CLOSES, now) == []


@pytest.mark.parametrize("now", [EXIT_HOUR + HOUR, SAVED + 25 * 24 * HOUR])
@pytest.mark.parametrize("evaluation", [
    {"evaluated": False},
    {"evaluated": True, "performance": {"ETHUSDT": -0.5, "SOLUSDT": 0.5}, "btc_return": 0.2},
])
def test_the_learned_return_does_not_depend_on_when_the_next_run_happens(now, evaluation):
    record = saved_record(**evaluation)
    span = (EXIT_HOUR * 1000, EXIT_HOUR * 1000)
    assert learning_price_ranges([record], now) == dict.fromkeys(["BTCUSDT", "ETHUSDT", "SOLUSDT"], span)

    (returns,) = fixed_interval_returns([record], CLOSES, now)

    assert returns["btc_return"] == pytest.approx(0.04)
    assert returns["performance"] == pytest.approx({"ETHUSDT": 0.06, "SOLUSDT": 0.0})
    assert history_samples(["ETHUSDT", "SOLUSDT"], [returns]) == {
        "ETHUSDT": [pytest.approx(2.0)], "SOLUSDT": [pytest.approx(-4.0)],
    }


def test_learning_price_ranges_span_every_record_of_a_coin():
    later = saved_record(timestamp=SAVED + 5 * HOUR, portfolio=["ETHUSDT"])
    ranges = learning_price_ranges([later, saved_record()], EXIT_HOUR + 6 * HOUR)
    first, last = EXIT_HOUR * 1000, (EXIT_HOUR + 5 * HOUR) * 1000
    assert ranges == {"BTCUSDT": (first, last), "ETHUSDT": (first, last), "SOLUSDT": (first, first)}


@pytest.mark.parametrize("missing", [{"SOLUSDT": None}, {"SOLUSDT": {}}])
def test_a_coin_without_an_exit_price_is_skipped_not_counted_as_flat(missing):
    # None: the request failed. {}: the coin has no candle for that hour.
    (returns,) = fixed_interval_returns([saved_record()], {**CLOSES, **missing}, EXIT_HOUR + HOUR)
    assert list(returns["performance"]) == ["ETHUSDT"]


def test_a_coin_without_an_entry_price_is_skipped():
    record = saved_record(entry_prices={"BTCUSDT": 100.0, "ETHUSDT": 10.0, "SOLUSDT": 0.0})
    (returns,) = fixed_interval_returns([record], CLOSES, EXIT_HOUR + HOUR)
    assert list(returns["performance"]) == ["ETHUSDT"]


@pytest.mark.parametrize("record, closes", [
    (saved_record(), {**CLOSES, "BTCUSDT": None}),
    (saved_record(), {}),
    (saved_record(entry_prices={"ETHUSDT": 10.0, "SOLUSDT": 1.0}), CLOSES),
])
def test_a_record_without_both_btc_prices_is_skipped(record, closes):
    assert fixed_interval_returns([record], closes, EXIT_HOUR + HOUR) == []


def test_unpriced_coins_are_listed_by_the_evaluation():
    record = {
        "timestamp": 1,
        "portfolio": ["ETHUSDT", "SOLUSDT", "ADAUSDT", "XRPUSDT", "GONEUSDT"],
        # ADA has no entry price, SOL's current price fetch failed, XRP is really flat
        "entry_prices": {"ETHUSDT": 100.0, "SOLUSDT": 10.0, "XRPUSDT": 1.0, "GONEUSDT": 1.0, "BTCUSDT": 100.0},
    }
    current_prices = {"ETHUSDT": 106.0, "ADAUSDT": 1.0, "XRPUSDT": 1.0, "BTCUSDT": 104.0}
    tradeable = ["ETHUSDT", "SOLUSDT", "ADAUSDT", "XRPUSDT", "BTCUSDT"]

    history, results = evaluate_performance([record], current_prices, [record], tradeable)

    assert results[0]["unpriced"] == history[0]["unpriced"] == ["SOLUSDT", "ADAUSDT"]
    assert results[0]["performance"]["SOLUSDT"] == 0.0  # the displayed change is unchanged


def test_load_coin_scores_empty_universe():
    scores, breakdowns = load_coin_scores([], [])
    assert scores == {}
    assert breakdowns == {}

def test_evaluate_performance_all_zero():
    unevaluated = [
        {
            "timestamp": 123456,
            "portfolio": ["BTCUSDT", "ETHUSDT"],
            "entry_prices": {"BTCUSDT": 0.0, "ETHUSDT": 0.0}
        }
    ]
    current_prices = {"BTCUSDT": 100.0, "ETHUSDT": 50.0}
    history = [
        {
            "timestamp": 123456,
            "portfolio": ["BTCUSDT", "ETHUSDT"],
            "entry_prices": {"BTCUSDT": 0.0, "ETHUSDT": 0.0},
            "evaluated": False
        }
    ]
    updated_history, results = evaluate_performance(unevaluated, current_prices, history, ["BTCUSDT", "ETHUSDT"])
    
    assert results[0]["performance"]["BTCUSDT"] == 0.0
    assert results[0]["performance"]["ETHUSDT"] == 0.0


def test_compute_bucket_stats_ranks_by_score_then_symbol():
    scores = {"AAAUSDT": 10.0, "BTCUSDT": 18.5, "ETHUSDT": 18.5, "SOLUSDT": 5.0}
    stats = compute_bucket_stats(["SOLUSDT", "BTCUSDT", "ETHUSDT", "AAAUSDT"], scores)
    assert stats["BTCUSDT"]["bucket_rank"] == 1
    assert stats["ETHUSDT"]["bucket_rank"] == 2
    assert stats["AAAUSDT"]["bucket_rank"] == 3
    assert stats["SOLUSDT"]["bucket_rank"] == 4
    assert stats["BTCUSDT"]["bucket_size"] == 4
    assert stats["ETHUSDT"]["bucket_size"] == 4
    assert stats["BTCUSDT"]["bucket_avg_score"] == pytest.approx((10.0 + 18.5 + 18.5 + 5.0) / 4)


def test_compute_bucket_stats_empty():
    assert compute_bucket_stats([], {"BTCUSDT": 10.0}) == {}


def test_compute_bucket_stats_missing_score_uses_initial():
    stats = compute_bucket_stats(["NEWUSDT"], {})
    assert stats["NEWUSDT"]["bucket_rank"] == 1
    assert stats["NEWUSDT"]["bucket_size"] == 1
    assert stats["NEWUSDT"]["bucket_avg_score"] == 10.0


def test_format_pick_explanation_btc_full_example():
    breakdown = {
        "base": 10.0,
        "history_adjustment": 5.0,
        "news_adjustment": 0.5,
        "news_headline": "Bitcoin rallies as ETF inflows hit a record",
        "news_sentiment": "Bullish",
        "rsi": 22.0,
        "rsi_adjustment": 2.0,
        "macd": 1.2,
        "signal": 0.8,
        "macd_adjustment": 1.0,
        "score": 18.5,
    }
    stats = {"bucket_size": 12, "bucket_rank": 3, "bucket_avg_score": 12.4}
    text = format_pick_explanation(breakdown, stats, "Stable", 33.3, "BTC")
    assert text == (
        "BTC is in the Stable bucket (lowest ~33% of 30-day variance among tradeable pairs this run). "
        "Score 18.50 is well above the Stable average of 12.40 (rank 3 of 12 by score). "
        "Past picks, measured against BTC, added a bonus of +5.00. "
        "Bullish news (Bitcoin rallies as ETF inflows hit a record) added +0.50. "
        "RSI 22.0 is oversold; +2.0. "
        "MACD is above its signal (+1.0). "
        "It was sampled with this weight, not chosen as a guaranteed top pick."
    )


def test_format_pick_explanation_omits_zero_history_and_news():
    breakdown = {
        "base": 10.0,
        "history_adjustment": 0.0,
        "news_adjustment": 0.0,
        "news_headline": None,
        "news_sentiment": None,
        "rsi": 50.0,
        "rsi_adjustment": 0.0,
        "macd": 0.0,
        "signal": 0.0,
        "macd_adjustment": 0.0,
        "score": 10.0,
    }
    stats = {"bucket_size": 5, "bucket_rank": 3, "bucket_avg_score": 10.2}
    text = format_pick_explanation(breakdown, stats, "Volatile", 33.3, "SOL")
    assert "Past picks" not in text
    assert "news" not in text
    assert "neutral; no RSI adjustment" in text
    assert "even with its signal (no MACD adjustment)" in text
    assert "near the Volatile average of 10.20" in text
    assert "highest ~67%" in text
    assert "It was sampled with this weight, not chosen as a guaranteed top pick." in text


def test_format_pick_explanation_penalty_overbought_below_signal():
    breakdown = {
        "base": 10.0,
        "history_adjustment": -2.0,
        "news_adjustment": -0.4,
        "news_headline": "ETH dumps after hack",
        "news_sentiment": "Bearish",
        "rsi": 75.0,
        "rsi_adjustment": -2.0,
        "macd": -0.1,
        "signal": 0.0,
        "macd_adjustment": -1.0,
        "score": 5.0,
    }
    stats = {"bucket_size": 8, "bucket_rank": 7, "bucket_avg_score": 11.0}
    text = format_pick_explanation(breakdown, stats, "Volatile", 33.3, "ETH")
    assert "Past picks, measured against BTC, added a penalty of -2.00." in text
    assert "Bearish news (ETH dumps after hack) added -0.40." in text
    assert "RSI 75.0 is overbought; -2.0." in text
    assert "MACD is below its signal (-1.0)." in text
    assert "well below the Volatile average of 11.00" in text


def test_format_pick_explanation_omits_average_when_bucket_empty():
    breakdown = {
        "base": 10.0,
        "history_adjustment": 0.0,
        "news_adjustment": 0.0,
        "news_headline": None,
        "news_sentiment": None,
        "rsi": 50.0,
        "rsi_adjustment": 0.0,
        "macd": 0.0,
        "signal": 0.0,
        "macd_adjustment": 0.0,
        "score": 10.0,
    }
    text = format_pick_explanation(breakdown, {}, "Stable", 33.3, "BTC")
    assert "average" not in text
    assert "rank" not in text


def test_format_pick_explanation_truncates_headline():
    headline = "A" * 90
    breakdown = {
        "base": 10.0,
        "history_adjustment": 0.0,
        "news_adjustment": 0.5,
        "news_headline": headline,
        "news_sentiment": "Bullish",
        "rsi": 50.0,
        "rsi_adjustment": 0.0,
        "macd": 0.0,
        "signal": 0.0,
        "macd_adjustment": 0.0,
        "score": 10.5,
    }
    stats = {"bucket_size": 2, "bucket_rank": 1, "bucket_avg_score": 10.0}
    text = format_pick_explanation(breakdown, stats, "Stable", 33.3, "BTC")
    assert ("A" * 80 + "...") in text
    assert ("A" * 81) not in text


def test_format_pick_explanation_mentions_ceiling_clamp():
    breakdown = {
        "base": 10.0,
        "history_adjustment": 5.0,
        "news_adjustment": 20.0,
        "news_headline": "Huge pump",
        "news_sentiment": "Bullish",
        "rsi": 20.0,
        "rsi_adjustment": 2.0,
        "macd": 1.0,
        "signal": 0.0,
        "macd_adjustment": 1.0,
        "score": 30.0,
    }
    stats = {"bucket_size": 3, "bucket_rank": 1, "bucket_avg_score": 12.0}
    text = format_pick_explanation(breakdown, stats, "Stable", 33.3, "BTC")
    assert "The total was clamped to the 30.0 score limit." in text


def test_format_pick_explanation_mentions_floor_clamp():
    breakdown = {
        "base": 10.0,
        "history_adjustment": -5.0,
        "news_adjustment": -5.0,
        "news_headline": "Rug",
        "news_sentiment": "Bearish",
        "rsi": 80.0,
        "rsi_adjustment": -2.0,
        "macd": -1.0,
        "signal": 0.0,
        "macd_adjustment": -1.0,
        "score": 1.0,
    }
    stats = {"bucket_size": 3, "bucket_rank": 3, "bucket_avg_score": 10.0}
    text = format_pick_explanation(breakdown, stats, "Volatile", 33.3, "ETH")
    assert "The total was clamped to the 1.0 score limit." in text



def test_format_pick_explanation_formats_from_constants(monkeypatch):
    """The RSI/MACD/clamp wording follows constants.py instead of repeating literals."""
    import logic

    monkeypatch.setattr(logic, "RSI_OVERSOLD", 25.0)
    monkeypatch.setattr(logic, "RSI_ADJUSTMENT", 3.0)
    monkeypatch.setattr(logic, "MACD_ADJUSTMENT", 1.5)
    monkeypatch.setattr(logic, "SCORE_CEILING", 40.0)
    breakdown = {
        "base": 35.0,
        "history_adjustment": 5.0,
        "news_adjustment": 0.0,
        "rsi": 24.0,
        "rsi_adjustment": 3.0,
        "macd": 1.0,
        "signal": 0.5,
        "macd_adjustment": 1.5,
        "score": 40.0,
    }
    text = format_pick_explanation(breakdown, {}, "Volatile", 33.3, "SOL")
    assert "RSI 24.0 is oversold; +3.0." in text
    assert "MACD is above its signal (+1.5)." in text
    assert "clamped to the 40.0 score limit." in text


def test_learning_records_keeps_only_the_learning_window():
    from constants import LEARNING_WINDOW_SECONDS
    from logic import learning_records

    now = 10_000_000.0
    inside = {"timestamp": now - LEARNING_WINDOW_SECONDS}
    outside = {"timestamp": now - LEARNING_WINDOW_SECONDS - 1}
    assert learning_records([outside, inside, {}], now) == [inside]
