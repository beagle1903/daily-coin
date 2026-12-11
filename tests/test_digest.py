"""Scheduled daily digest (#23): the unattended `digest` command."""
from unittest.mock import AsyncMock, patch

import pytest
from typer.testing import CliRunner

from logic import ConstraintError
from main import app, format_digest
from settings import SettingsModel

runner = CliRunner()

PICKS = [
    {"coin": "BTCUSDT", "display_name": "BTC", "type": "Stable", "price": 90000.0, "score": 12.5,
     "held_return": 0.02},
    {"coin": "DOGEUSDT", "display_name": "DOGE", "type": "Volatile", "price": 0.1234, "score": 9.0},
]
RESULT = {
    "evaluation_results": [{
        "timestamp": 1_700_000_000.0,
        "performance": {"BTCUSDT": 0.02, "SOLUSDT": -0.01},
        "portfolio_return": 0.005,
        "btc_return": 0.002,
    }],
    "held_evaluations": 0,
    "news": [],
    "sentiment_impacts": [],
    "portfolio": PICKS,
    "mock": False,
    "held_winners": ["BTCUSDT"],
}


def _digest(result=None, error=None, saved=None):
    generate = AsyncMock(return_value=result, side_effect=error)
    with patch("main.load_settings", return_value=saved or SettingsModel()), \
         patch("main.generate_portfolio", generate):
        outcome = runner.invoke(app, ["digest"])
    return outcome, generate


def test_digest_prints_the_one_pager_and_exits_0():
    outcome, generate = _digest(RESULT, saved=SettingsModel(stable_count=1, hold_winners=True))
    assert outcome.exit_code == 0, outcome.output
    assert "Daily Coin digest, " in outcome.output
    assert "+0.50% vs BTC +0.20% (beat BTC by 0.30 pts)" in outcome.output
    assert "BTC +2.00% | SOL -1.00%" in outcome.output
    assert "New portfolio (1 stable, 1 volatile), saved to history:" in outcome.output
    assert "held (+2.00%)" in outcome.output
    # Saved settings drive the run
    kwargs = generate.call_args.kwargs
    assert kwargs["stable_count"] == 1 and kwargs["hold_winners"] is True


@pytest.mark.parametrize(
    ("result", "error", "message"),
    [
        ({"error": "Could not fetch valid symbols from Binance."}, None, "valid symbols"),
        (dict(RESULT, mock=True), None, "mock data and saved nothing"),
        (None, ConstraintError("The Stable bucket can fill only 1 of 3 picks."), "fill only 1 of 3"),
        (None, RuntimeError("disk full"), "disk full"),
    ],
)
def test_digest_failures_exit_1(result, error, message):
    outcome, _ = _digest(result, error)
    assert outcome.exit_code == 1
    assert "Daily Coin digest failed" in outcome.output
    assert message in outcome.output


def test_format_digest_without_an_evaluated_portfolio():
    pending = dict(RESULT, evaluation_results=[], held_evaluations=1, held_winners=[])
    lines = format_digest(pending, 1_700_000_000.0)
    assert "Previous portfolio: not evaluated yet (1 less than 60 minutes old)." in lines
    assert "Hold winners: nothing held, so all picks are new." in lines

    empty = dict(RESULT, evaluation_results=[], held_evaluations=0)
    del empty["held_winners"]
    lines = format_digest(empty, 1_700_000_000.0)
    assert "Previous portfolio: none to evaluate." in lines
    assert not any(line.startswith("Hold winners") for line in lines)


def test_format_digest_handles_older_records_and_a_missing_btc_price():
    old = {"timestamp": 1_700_000_000.0, "performance": {"ETHUSDT": -0.04}, "btc_return": None}
    lines = format_digest(dict(RESULT, evaluation_results=[old]), 1_700_000_000.0)
    assert any(line.endswith("-4.00%, BTC price unavailable") for line in lines)
    trailed = dict(RESULT["evaluation_results"][0], btc_return=0.01)
    lines = format_digest(dict(RESULT, evaluation_results=[trailed]), 1_700_000_000.0)
    assert any("trailed BTC by 0.50 pts" in line for line in lines)
