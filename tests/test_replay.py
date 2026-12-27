"""Learning replay (#107). Fixed history and klines, no network."""
import copy
from unittest.mock import patch

import pytest
from typer.testing import CliRunner

from logic import load_coin_scores
from main import app, format_replay
from replay import current_rule, known_records, rank_correlation, replay_history, shrunk_rule
from scoring import DAY_SECONDS, PriceFetchError, day_ms

runner = CliRunner()

BASE = 1_760_000_000 // DAY_SECONDS * DAY_SECONDS  # a UTC midnight
NOW = BASE + 60 * DAY_SECONDS
HOUR = 3600
DAY = DAY_SECONDS
COINS = [f"C{i}USDT" for i in range(12)]


def record(ts, performance=None, btc_return=0.0, **extra):
    evaluated = performance is not None
    return {
        "timestamp": ts,
        "portfolio": list(performance or COINS[:1]),
        "entry_prices": dict.fromkeys(COINS, 100.0),
        "evaluated": evaluated,
        **({"performance": performance, "btc_return": btc_return} if evaluated else {}),
        **extra,
    }


def two_runs(sign=1):
    """Run 0 is evaluated by run 1; coin i then moves by i% (times ``sign``)."""
    start = BASE + 12 * HOUR
    first = record(start, {c: (i - 6) / 200 for i, c in enumerate(COINS)})
    second = record(start + DAY)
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
    scores, failed = replay_history(history, fetcher(closes), NOW, horizons=(DAY,))
    assert [s.rule for s in scores] == ["current", "shrunk"]
    for score in scores:
        assert score.n == score.independent == 1
        assert score.mean_correlation == pytest.approx(sign)
        assert score.positive_rate == (sign > 0)
        assert score.mean_coins == len(COINS)
        assert score.skipped == 1  # the first run had nothing to learn from
    assert failed == []
    assert history == before


def test_no_look_ahead():
    """A run never learns from itself, nor from a record that a later run evaluated."""
    start = BASE
    old = record(start, {COINS[0]: 0.01})
    young = record(start + 5 * HOUR, {COINS[1]: 0.02})
    run = record(start + 5.5 * HOUR, {COINS[2]: 0.03})
    later = record(start + 9 * HOUR, {COINS[3]: 0.04})
    records = [old, young, run, later]
    assert known_records(records, old["timestamp"]) == []
    assert known_records(records, run["timestamp"]) == [old]
    assert known_records(records, later["timestamp"]) == [old, young, run]


def test_borderline_age_counts_as_known_one_run_late():
    # Saved 62 minutes later, but that run may have started at 58 minutes
    records = [record(BASE, {COINS[0]: 0.01}), record(BASE + 62 * 60), record(BASE + 3 * HOUR)]
    assert known_records(records, records[1]["timestamp"]) == []
    assert known_records(records, records[2]["timestamp"])[0] is records[0]


def test_records_past_the_learning_window_are_not_used():
    records = [record(BASE, {COINS[0]: 0.01}), record(BASE + DAY), record(BASE + 31 * DAY)]
    assert records[0] not in known_records(records, records[2]["timestamp"])


def test_current_rule_is_the_adjustment_the_picker_uses():
    records = [
        record(BASE, {COINS[0]: 0.03, COINS[1]: 0.2, COINS[2]: 0.0}, 0.01, unpriced=[COINS[2]]),
        record(BASE + DAY, {COINS[0]: -0.02}, 0.01),
        record(BASE + 2 * DAY, {COINS[3]: 0.02}, None),
    ]
    _, breakdowns = load_coin_scores(COINS, records)
    rule = current_rule(COINS, records)
    assert set(rule) == {COINS[0], COINS[1]}
    for coin in COINS:
        assert rule.get(coin, 0.0) == pytest.approx(breakdowns[coin]["history_adjustment"])


def test_shrunk_rule_trusts_many_samples_more():
    one = shrunk_rule(COINS, [record(BASE, {COINS[0]: 0.03})])
    many = shrunk_rule(COINS, [record(BASE + i, {COINS[0]: 0.03}) for i in range(8)])
    assert one[COINS[0]] == pytest.approx(1.0)
    assert many[COINS[0]] == pytest.approx(2.4)


def test_a_proposed_rule_is_replayed_on_the_same_runs():
    history, closes = two_runs()
    rules = {
        "current": current_rule,
        "inverted": lambda universe, records: {
            c: -a for c, a in current_rule(universe, records).items()
        },
    }
    scores, _ = replay_history(history, fetcher(closes), NOW, rules, (DAY,))
    assert {s.rule: round(s.mean_correlation, 6) for s in scores} == {"current": 1, "inverted": -1}


def test_pending_horizon_and_same_hour_runs():
    history, closes = two_runs()
    history.append(record(history[1]["timestamp"] + 60))  # a repeat of the second run
    now = history[1]["timestamp"] + 3 * DAY
    day, week = (
        next(s for s in replay_history(history, fetcher(closes), now)[0]
             if s.rule == "current" and s.horizon_seconds == h)
        for h in (DAY, 7 * DAY)
    )
    assert (day.n, day.pending, day.skipped) == (1, 0, 1)
    assert (week.n, week.pending, week.mean_correlation, week.positive_rate) == (0, 2, None, None)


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
    score = replay_history(history, fetcher(closes), NOW, horizons=(DAY,))[0][0]
    assert (score.n, score.independent) == (2, separate)


def test_failed_symbol_is_left_out_but_an_outage_raises():
    history, closes = two_runs()
    scores, failed = replay_history(history, fetcher(closes, COINS[:1]), NOW, horizons=(DAY,))
    assert failed == [COINS[0]]
    assert scores[0].mean_coins == len(COINS) - 1
    assert "Left out, no daily klines: C0" in format_replay(scores, failed)
    # Scattered failures are not an outage, however many
    replay_history(history, fetcher(closes, COINS[::2]), NOW, horizons=(DAY,))
    requested = []

    def outage(symbol, start_ms, end_ms):
        requested.append(symbol)

    with pytest.raises(PriceFetchError, match="5 coins in a row"):
        replay_history(history, outage, NOW, horizons=(DAY,))
    assert len(requested) == 5  # it does not wait for the rest to time out


def test_too_few_coins_are_skipped():
    history, closes = two_runs()
    few = {c: closes[c] for c in COINS[:9]}
    score = replay_history(history, fetcher(few), NOW, horizons=(DAY,))[0][0]
    assert (score.n, score.skipped) == (0, 2)


def run_command(history, fetch, client=True):
    with patch("main.get_sync_client", return_value=object() if client else None), \
         patch("main.load_history", return_value=history), \
         patch("main.get_daily_closes", fetch), \
         patch("main.time.time", return_value=NOW):
        return runner.invoke(app, ["replay"])


def test_replay_command_prints_a_row_per_horizon_and_rule():
    history, closes = two_runs()
    outcome = run_command(history, fetcher(closes))
    assert outcome.exit_code == 0
    rows = [line.split() for line in outcome.output.splitlines() if " d  " in line]
    assert [row[:4] for row in rows] == [
        ["1", "d", "current", "1"], ["1", "d", "shrunk", "1"],
        ["7", "d", "current", "0"], ["7", "d", "shrunk", "0"],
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
