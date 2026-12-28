"""Fixed 7-day strategy score vs BTC (#86). Fixed history and klines, no network."""
import random
from unittest.mock import MagicMock, patch

import pytest
from typer.testing import CliRunner

import binance_client
from constants import STRATEGY_VERSION
from history import _new_record
from main import app, format_scores
from scoring import DAY_SECONDS, VersionScore, is_pending, score_history, verdict

runner = CliRunner()

BASE = 1_760_000_000 // DAY_SECONDS * DAY_SECONDS  # a UTC midnight
NOW = BASE + 60 * DAY_SECONDS


def _day_ms(ts):
    return int(ts // DAY_SECONDS * DAY_SECONDS) * 1000


def build(runs, version=STRATEGY_VERSION, start_day=0):
    """
    ``runs`` is a list of (portfolio_return, btc_return). Run i is saved at noon of
    day start_day + i with coin C<i>; returns history and the daily closes.
    """
    history, closes = [], {"BTCUSDT": {}}
    for i, (p, b) in enumerate(runs):
        ts = BASE + (start_day + i) * DAY_SECONDS + 12 * 3600
        exit_day = _day_ms(ts + 7 * DAY_SECONDS)
        coin = f"C{start_day + i}USDT"
        closes[coin] = {exit_day: 100 * (1 + p)}
        closes["BTCUSDT"][exit_day] = 50_000.0
        record = {
            "timestamp": ts,
            "portfolio": [coin],
            "entry_prices": {coin: 100.0, "BTCUSDT": 50_000.0 / (1 + b)},
        }
        if version:
            record["strategy_version"] = version
        history.append(record)
    return history, closes


def fetcher(closes, calls=None):
    def fetch(symbol, start_ms, end_ms):
        if calls is not None:
            calls.append(symbol)
        return {d: c for d, c in closes.get(symbol, {}).items() if start_ms <= d <= end_ms}
    return fetch


def by_version(scores, mode="quant"):
    return {s.version: s for s in scores if s.mode == mode}


def as_llm(record, **changes):
    return dict(record, selection={"mode": "llm"}, **changes)


def test_insufficient_data_with_backfill_pending_and_same_day():
    history, closes = build([(0.05, 0.01), (-0.02, 0.01), (0.03, 0.00)])
    # A run 30 minutes after the first one counts as the same run
    duplicate = dict(history[0], timestamp=history[0]["timestamp"] + 1800)
    # An old record with no version and no saved BTC price: BTC is backfilled
    # from the close of its entry day
    old_ts = BASE + 10 * DAY_SECONDS + 3600
    old = {"timestamp": old_ts, "portfolio": ["OLDUSDT"], "entry_prices": {"OLDUSDT": 10.0}}
    closes["OLDUSDT"] = {_day_ms(old_ts + 7 * DAY_SECONDS): 11.0}
    closes["BTCUSDT"][_day_ms(old_ts)] = 40_000.0
    closes["BTCUSDT"][_day_ms(old_ts + 7 * DAY_SECONDS)] = 42_000.0
    # Saved 3 days before NOW: its 7-day close is still in the future
    pending = {"timestamp": NOW - 3 * DAY_SECONDS, "portfolio": ["C0USDT"],
               "entry_prices": {"C0USDT": 1.0}, "strategy_version": STRATEGY_VERSION}
    calls = []
    scores = score_history(history + [duplicate, old, pending], fetcher(closes, calls), NOW)

    assert [(s.version, s.mode) for s in scores] == [  # current version last, with both modes
        ("unversioned", "quant"), (STRATEGY_VERSION, "quant"), (STRATEGY_VERSION, "llm"),
    ]
    current, unversioned = by_version(scores)[STRATEGY_VERSION], by_version(scores)["unversioned"]
    assert current.n == 3 and current.pending == 1
    assert current.mean_excess == pytest.approx((0.04 - 0.03 + 0.03) / 3)
    assert current.beat_rate == pytest.approx(2 / 3)
    assert current.first == history[0]["timestamp"] and current.last == history[2]["timestamp"]
    assert verdict(current) == "insufficient_data"
    assert unversioned.n == 1
    assert unversioned.mean_excess == pytest.approx(0.10 - 0.05)
    assert sorted(calls) == sorted(set(calls))  # one request per symbol


def test_pass_needs_mean_above_margin_and_half_the_runs():
    history, closes = build([(0.05, 0.01)] * 25 + [(0.0, 0.02)] * 5)
    current = by_version(score_history(history, fetcher(closes), NOW))[STRATEGY_VERSION]
    assert current.n == 30
    assert current.mean_excess == pytest.approx(0.03)
    assert 0 < current.margin < 0.03
    assert current.beat_rate == pytest.approx(5 / 6)
    assert verdict(current) == "pass"


@pytest.mark.parametrize("runs, mean_excess, beat_rate", [
    ([(0.01, 0.0)] * 15 + [(0.0, 0.03)] * 15, -0.01, 0.5),  # beats half, mean below 0
    ([(0.10, 0.0)] * 10 + [(0.0, 0.01)] * 20, 0.08 / 3, 1 / 3),  # mean above 0, beats a third
    ([(0.05, 0.01)] * 20 + [(0.0, 0.02)] * 10, 0.02, 2 / 3),  # above 0, within the margin
])
def test_flag(runs, mean_excess, beat_rate):
    history, closes = build(runs)
    current = by_version(score_history(history, fetcher(closes), NOW))[STRATEGY_VERSION]
    assert current.n == 30
    assert current.mean_excess == pytest.approx(mean_excess)
    assert current.beat_rate == pytest.approx(beat_rate)
    assert verdict(current) == "flag"


def test_margin_grows_with_overlapping_periods():
    def score(gap_days):
        return VersionScore("v", "quant", [
            (BASE + i * gap_days * DAY_SECONDS, 0.03 if i % 2 else -0.01, 0.0) for i in range(30)
        ])
    # No overlap: 2 standard errors of 30 separate runs
    assert score(8).margin == pytest.approx(2 * 0.02 / 29 ** 0.5)
    assert score(1).margin > 2 * score(8).margin
    assert VersionScore("v", "quant", [(BASE, 0.01, 0.0)]).margin is None


@pytest.mark.parametrize("days", [30, 80])
def test_no_edge_rarely_passes(days):
    """ADR 015: daily runs that fully share their moves and have no edge over BTC."""
    rng = random.Random(112)
    trials, passed = 1000, 0
    for _ in range(trials):
        moves = [rng.gauss(0, 0.02) for _ in range(days + 7)]
        passed += verdict(VersionScore("v", "quant", [
            (BASE + i * DAY_SECONDS + 12 * 3600, sum(moves[i:i + 7]), 0.0) for i in range(days)
        ])) == "pass"
    assert passed / trials < 0.07


def test_runs_on_one_utc_day_count_once():
    history, closes = build([(0.05, 0.01)] * 15)
    # Midnight, noon and 23:00 of each day; the first run of the day is the one kept
    early = [dict(r, timestamp=r["timestamp"] - 12 * 3600) for r in history]
    late = [dict(r, timestamp=r["timestamp"] + 11 * 3600) for r in history]
    current = by_version(score_history(late + history + early, fetcher(closes), NOW))[STRATEGY_VERSION]
    assert current.n == 15
    assert [t for t, _, _ in current.returns] == [r["timestamp"] for r in early]
    assert verdict(current) == "insufficient_data"


def test_record_without_prices_is_unscorable_and_empty_history_is_insufficient():
    history, closes = build([(0.05, 0.01)])
    del closes["BTCUSDT"]
    current = by_version(score_history(history, fetcher(closes), NOW))[STRATEGY_VERSION]
    assert current.n == 0 and current.unscorable == 1
    assert current.mean_excess is None and current.beat_rate is None and current.first is None

    scores = score_history([], fetcher({}), NOW)
    assert [(s.version, s.mode) for s in scores] == [(STRATEGY_VERSION, "quant"), (STRATEGY_VERSION, "llm")]
    assert [verdict(s) for s in scores] == ["insufficient_data"] * 2


def test_mixed_history_is_scored_per_mode():
    quant, closes = build([(0.05, 0.01)] * 30)
    llm, llm_closes = build([(0.0, 0.01)] * 2, start_day=30)
    old_llm, old_closes = build([(0.03, 0.01)], version="v1", start_day=40)
    for extra in (llm_closes, old_closes):
        closes["BTCUSDT"].update(extra.pop("BTCUSDT"))
        closes.update(extra)
    pending = as_llm(quant[0], timestamp=NOW - 3 * DAY_SECONDS)
    history = quant + [as_llm(r) for r in llm + old_llm] + [pending]
    scores = score_history(history, fetcher(closes), NOW)

    assert [(s.version, s.mode, s.n, s.pending) for s in scores] == [
        ("v1", "llm", 1, 0), (STRATEGY_VERSION, "quant", 30, 0), (STRATEGY_VERSION, "llm", 2, 1),
    ]
    assert scores[1].mean_excess == pytest.approx(0.04)
    assert scores[2].mean_excess == pytest.approx(-0.01)
    assert [verdict(s) for s in scores[1:]] == ["pass", "insufficient_data"]


def test_quant_and_llm_runs_on_one_day_both_count():
    history, closes = build([(0.05, 0.01)])
    ts = history[0]["timestamp"]
    llm = as_llm(history[0], timestamp=ts + 600)
    llm_again = as_llm(history[0], timestamp=ts + 1200)  # same mode, same day: one run
    scores = score_history(history + [llm, llm_again], fetcher(closes), NOW)
    assert [(s.mode, s.n, s.first) for s in scores] == [("quant", 1, ts), ("llm", 1, ts + 600)]


def test_pending_until_the_exit_day_closes():
    record = {"timestamp": BASE + 12 * 3600}
    exit_day_end = BASE + 8 * DAY_SECONDS
    assert is_pending(record, exit_day_end - 1)
    assert not is_pending(record, exit_day_end)


def test_new_records_carry_the_strategy_version():
    assert _new_record(["BTCUSDT"], {}, None)["strategy_version"] == STRATEGY_VERSION


def test_format_scores_rows_and_verdict():
    history, closes = build([(0.05, 0.01)] * 25 + [(0.0, 0.02)] * 5)
    old, old_closes = build([(0.0, 0.01)], version=None, start_day=40)
    closes["C40USDT"] = old_closes["C40USDT"]
    closes["BTCUSDT"].update(old_closes["BTCUSDT"])
    lines = format_scores(score_history(history + old, fetcher(closes), NOW))
    rows = [line for line in lines if line.startswith((f"{STRATEGY_VERSION} ", "unversioned "))]
    assert rows[0].split()[:6] == ["unversioned", "quant", "1", "-1.00%", "-", "0%"]
    cells = rows[1].split()
    assert cells[:4] == [STRATEGY_VERSION, "quant", "30", "+3.00%"]
    assert 0 < float(cells[4].rstrip("%")) < 3 and cells[5] == "83%"
    assert rows[1].endswith("pass")
    assert rows[2].split()[:3] == [STRATEGY_VERSION, "llm", "0"]
    assert lines[-2].startswith(f"Verdict ({STRATEGY_VERSION} quant): pass")
    assert lines[-1].startswith(f"Verdict ({STRATEGY_VERSION} llm): insufficient_data")


def test_format_scores_insufficient_reason():
    lines = format_scores(score_history([], fetcher({}), NOW))
    assert lines[-2:] == [
        f"Verdict ({STRATEGY_VERSION} {mode}): insufficient_data (n=0 < 30 seven-day scores, one per UTC day)"
        for mode in ("quant", "llm")
    ]
    assert "flag" in format_scores(score_history(*_flag_args()))[-2]


def _flag_args():
    history, closes = build([(0.0, 0.01)] * 30)
    return history, fetcher(closes), NOW


def test_score_command_prints_table():
    history, closes = build([(0.05, 0.01)])
    with patch("main.get_sync_client", return_value=object()), \
         patch("main.load_history", return_value=history), \
         patch("main.get_daily_closes", fetcher(closes)), \
         patch("main.time.time", return_value=NOW):
        outcome = runner.invoke(app, ["score"])
    assert outcome.exit_code == 0
    assert f"Verdict ({STRATEGY_VERSION} quant): insufficient_data (n=1 < 30" in outcome.output


def test_score_command_fails_without_binance():
    with patch("main.get_sync_client", return_value=None):
        outcome = runner.invoke(app, ["score"])
    assert outcome.exit_code == 1
    assert "Binance is unavailable" in outcome.output


def test_score_command_fails_when_a_kline_fetch_fails():
    history, closes = build([(0.05, 0.01)])

    def fetch(symbol, start_ms, end_ms):
        return None if symbol == "BTCUSDT" else fetcher(closes)(symbol, start_ms, end_ms)

    with patch("main.get_sync_client", return_value=object()), \
         patch("main.load_history", return_value=history), \
         patch("main.get_daily_closes", fetch), \
         patch("main.time.time", return_value=NOW):
        outcome = runner.invoke(app, ["score"])
    assert outcome.exit_code == 1
    assert "daily klines could not be fetched for BTCUSDT" in outcome.output
    assert "Verdict" not in outcome.output


def test_get_daily_closes_skips_the_open_candle():
    client = MagicMock()
    now_ms = 2_000_000_000_000
    client.get_klines.return_value = [
        [1000, "1", "1", "1", "10.5", "0", now_ms - 1],
        [2000, "1", "1", "1", "11.5", "0", now_ms + 1],  # today's candle, not closed
    ]
    with patch("binance_client.get_sync_client", return_value=client), \
         patch("binance_client._time.time", return_value=now_ms / 1000):
        assert binance_client.get_daily_closes("BTCUSDT", 0, 5000) == {1000: 10.5}
    assert client.get_klines.call_args.kwargs["interval"] == "1d"


def test_get_daily_closes_none_when_unavailable():
    with patch("binance_client.get_sync_client", return_value=None):
        assert binance_client.get_daily_closes("BTCUSDT", 0, 1) is None
    client = MagicMock()
    client.get_klines.side_effect = RuntimeError("boom")
    with patch("binance_client.get_sync_client", return_value=client):
        assert binance_client.get_daily_closes("BTCUSDT", 0, 1) is None
