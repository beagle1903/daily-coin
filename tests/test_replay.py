"""Learning replay (#107). Fixed history and klines, no network."""
import copy
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from constants import LEARNING_INTERVAL_SECONDS, REPLAY_EVALUATION_MARGIN_SECONDS
from logic import history_adjustments, learning_price_ranges, load_coin_scores
from main import app, format_replay
from replay import RULES, known_returns, plain_rule, rank_correlation, replay_history
from scoring import DAY_SECONDS, PriceFetchError, day_ms

runner = CliRunner()

BASE = 1_760_000_000 // DAY_SECONDS * DAY_SECONDS  # a UTC midnight
NOW = BASE + 60 * DAY_SECONDS
HOUR = 3600
DAY = DAY_SECONDS
COINS = [f"C{i}USDT" for i in range(12)]


def record(ts, performance=None, btc_return=0.0):
    """``performance`` is what the picks do over the learning interval (see ``hourly``)."""
    return {
        "timestamp": ts,
        "portfolio": list(performance or COINS[:1]),
        "entry_prices": dict.fromkeys([*COINS, "BTCUSDT"], 100.0),
        "evaluated": False,
        "test_returns": {**(performance or {}), "BTCUSDT": btc_return},
    }


def exit_hour_ms(ts):
    return (ts + LEARNING_INTERVAL_SECONDS) // HOUR * HOUR * 1000


def hourly(records, missing=()):
    """Hourly closes that give each record the returns it was built with."""
    def fetch(ranges):
        closes = {symbol: {} for symbol in ranges}
        for r in records:
            for coin, change in r["test_returns"].items():
                if coin in closes:
                    closes[coin][exit_hour_ms(r["timestamp"])] = 100.0 * (1 + change)
        return {s: None if s in missing else c for s, c in closes.items()}
    return fetch


def learned(records, timestamp):
    """Timestamps of the records that the run saved at ``timestamp`` could learn from."""
    closes = hourly(records)(learning_price_ranges(records, NOW))
    return [r["timestamp"] for r in known_returns(records, closes, timestamp)]


def two_runs(sign=1):
    """Run 1 can learn from run 0; coin i then moves by i% (times ``sign``)."""
    start = BASE + 12 * HOUR
    first = record(start, {c: (i - 6) / 200 for i, c in enumerate(COINS)})
    second = record(start + 8 * DAY)
    exit_day = day_ms(second["timestamp"] + DAY)
    closes = {c: {exit_day: 100.0 + sign * i} for i, c in enumerate(COINS)}
    return [first, second], closes


def fetcher(closes, missing=()):
    def fetch(symbol, start_ms, end_ms):
        if symbol in missing:
            return None
        return {d: c for d, c in closes.get(symbol, {}).items() if start_ms <= d <= end_ms}
    return fetch


@pytest.mark.parametrize("a, b, expected", [
    ([1, 2, 3], [10, 20, 90], 1.0),
    ([1, 2, 3], [3, 2, 1], -1.0),
    ([1, 1, 2, 3], [1, 2, 3, 4], 0.9486833),  # ties share a rank
])
def test_rank_correlation(a, b, expected):
    assert rank_correlation(a, b) == pytest.approx(expected)


def test_rank_correlation_needs_spread():
    assert rank_correlation([1, 1, 1], [1, 2, 3]) is None


@pytest.mark.parametrize("sign", [1, -1])
def test_replay_correlates_the_adjustment_with_later_returns(sign):
    history, closes = two_runs(sign)
    before = copy.deepcopy(history)
    scores, failed = replay_history(history, fetcher(closes), hourly(history), NOW, horizons=(DAY,))
    assert [s.rule for s in scores] == ["current", "plain"]
    for score in scores:
        assert score.n == score.independent == 1
        assert score.mean_correlation == pytest.approx(sign)
        assert score.positive_rate == (sign > 0)
        assert score.mean_coins == len(COINS)
        assert score.skipped == 1  # the first run had nothing to learn from
    assert failed == []
    assert history == before


def test_no_look_ahead():
    """A run never learns from itself, nor from a record still inside the interval."""
    first, second = record(BASE), record(BASE + DAY)
    run = record(BASE + LEARNING_INTERVAL_SECONDS + 2 * HOUR)
    records = [first, second, run]
    assert learned(records, second["timestamp"]) == []
    assert learned(records, run["timestamp"]) == [BASE]
    assert learned(records, run["timestamp"] + DAY) == [BASE, BASE + DAY]


def test_a_candle_that_closed_during_the_run_is_not_known_yet():
    records = [record(BASE)]
    closed = BASE + LEARNING_INTERVAL_SECONDS + HOUR
    assert learned(records, closed + REPLAY_EVALUATION_MARGIN_SECONDS - 1) == []
    assert learned(records, closed + REPLAY_EVALUATION_MARGIN_SECONDS) == [BASE]


def test_records_past_the_learning_window_are_not_used():
    assert learned([record(BASE)], BASE + 30 * DAY) == [BASE]
    assert learned([record(BASE)], BASE + 31 * DAY) == []


def test_current_rule_is_the_adjustment_the_picker_uses():
    returns = [
        {"timestamp": BASE, "performance": {COINS[0]: 0.03, COINS[1]: 0.2}, "btc_return": 0.01},
        {"timestamp": BASE + 60, "performance": {COINS[0]: 0.04}, "btc_return": 0.01},
        {"timestamp": BASE + DAY, "performance": {COINS[0]: -0.02}, "btc_return": 0.01},
    ]
    _, breakdowns = load_coin_scores(COINS, returns)
    rule = RULES["current"](COINS, returns)
    assert set(rule) == {COINS[0], COINS[1]}
    for coin in COINS:
        assert rule.get(coin, 0.0) == pytest.approx(breakdowns[coin]["history_adjustment"])


def test_plain_rule_ignores_how_many_samples_there_are():
    returns = [
        {"timestamp": BASE + i * DAY, "performance": {COINS[0]: 0.03}, "btc_return": 0.0}
        for i in range(8)
    ]
    assert plain_rule(COINS, returns[:1]) == {COINS[0]: pytest.approx(3.0)}
    assert plain_rule(COINS, returns) == {COINS[0]: pytest.approx(3.0)}


def test_a_proposed_rule_is_replayed_on_the_same_runs():
    history, closes = two_runs()
    rules = {
        "current": history_adjustments,
        "inverted": lambda universe, returns: {
            c: -a for c, a in history_adjustments(universe, returns).items()
        },
    }
    scores, _ = replay_history(history, fetcher(closes), hourly(history), NOW, rules, (DAY,))
    assert {s.rule: round(s.mean_correlation, 6) for s in scores} == {"current": 1, "inverted": -1}


def test_pending_horizon_and_same_hour_runs():
    history, closes = two_runs()
    history.append(record(history[1]["timestamp"] + 60))  # a repeat of the second run
    now = history[1]["timestamp"] + 3 * DAY
    day, week = (
        next(s for s in replay_history(history, fetcher(closes), hourly(history), now)[0]
             if s.rule == "current" and s.horizon_seconds == h)
        for h in (DAY, 7 * DAY)
    )
    assert (day.n, day.pending, day.skipped) == (1, 0, 1)
    assert (week.n, week.pending, week.skipped) == (0, 1, 1)
    assert week.mean_correlation is week.positive_rate is None


@pytest.mark.parametrize("hours, separate", [
    (6, 1),
    (24, 1),  # the 1-day return of a noon run ends at midnight, 36 hours later
    (36, 2),
])
def test_overlapping_runs_are_not_counted_as_separate(hours, separate):
    history, closes = two_runs()
    third = record(history[1]["timestamp"] + hours * HOUR)
    history.append(third)
    for i, coin in enumerate(COINS):
        closes[coin][day_ms(third["timestamp"] + DAY)] = 100.0 + i
    score = replay_history(history, fetcher(closes), hourly(history), NOW, horizons=(DAY,))[0][0]
    assert (score.n, score.independent) == (2, separate)


def test_failed_symbol_is_left_out_but_an_outage_raises():
    history, closes = two_runs()
    scores, failed = replay_history(history, fetcher(closes, COINS[:1]), hourly(history), NOW, horizons=(DAY,))
    assert failed == [COINS[0]]
    assert scores[0].mean_coins == len(COINS) - 1
    assert "Left out, klines failed: C0" in format_replay(scores, failed)
    # Scattered failures are not an outage, however many
    replay_history(history, fetcher(closes, COINS[::2]), hourly(history), NOW, horizons=(DAY,))
    requested = []

    def outage(symbol, start_ms, end_ms):
        requested.append(symbol)

    with pytest.raises(PriceFetchError, match="5 coins in a row"):
        replay_history(history, outage, hourly(history), NOW, horizons=(DAY,))
    assert len(requested) == 5  # it does not wait for the rest to time out


def test_failed_hourly_klines_leave_the_coin_out_but_btc_is_needed():
    history, closes = two_runs()
    scores, failed = replay_history(
        history, fetcher(closes), hourly(history, COINS[:1]), NOW, horizons=(DAY,)
    )
    assert failed == [COINS[0]]
    assert scores[0].mean_coins == len(COINS) - 1
    with pytest.raises(PriceFetchError, match="hourly klines could not be fetched for BTC"):
        replay_history(history, fetcher(closes), hourly(history, ["BTCUSDT"]), NOW)


def test_too_few_coins_are_skipped():
    history, closes = two_runs()
    few = {c: closes[c] for c in COINS[:9]}
    score = replay_history(history, fetcher(few), hourly(history), NOW, horizons=(DAY,))[0][0]
    assert (score.n, score.skipped) == (0, 2)


def run_command(history, fetch, client=True):
    async def fetch_hourly(ranges):
        return hourly(history)(ranges)

    with patch("main.get_sync_client", return_value=object() if client else None), \
         patch("main.load_history", return_value=history), \
         patch("main.get_daily_closes", fetch), \
         patch("main.get_hourly_closes", fetch_hourly), \
         patch("main.time.time", return_value=NOW):
        return runner.invoke(app, ["replay"])


def test_replay_command_prints_a_row_per_horizon_and_rule():
    history, closes = two_runs()
    outcome = run_command(history, fetcher(closes))
    assert outcome.exit_code == 0
    rows = [line.split() for line in outcome.output.splitlines() if " d  " in line]
    assert [row[:4] for row in rows] == [
        ["1", "d", "current", "1"], ["1", "d", "plain", "1"],
        ["7", "d", "current", "0"], ["7", "d", "plain", "0"],
    ]
    assert "+1.000" in outcome.output
    assert "not independent samples" in outcome.output


def test_replay_command_with_empty_history():
    assert run_command([], fetcher({})).exit_code == 0


def test_replay_command_fails_without_prices():
    history, closes = two_runs()
    outcome = run_command(history, fetcher(closes), client=False)
    assert outcome.exit_code == 1
    assert "Binance is unavailable" in outcome.output
    outcome = run_command(history, fetcher(closes, COINS))
    assert outcome.exit_code == 1
    assert "Replay failed: daily klines could not be fetched for 5 coins in a row" in outcome.output
