"""Hold winners, replace losers (#22)."""
import asyncio
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import settings
from logic import Constraints, last_portfolio_winners, pick_portfolio
from main import app as cli_app
from portfolio_service import generate_portfolio, held_note
from server import app as api_app
from settings import SettingsModel, SettingsUpdate, load_settings, update_settings

STABLE = ["BTCUSDT", "ETHUSDT", "LTCUSDT", "XRPUSDT"]
VOLATILE = ["DOGEUSDT", "SHIBUSDT", "PEPEUSDT", "SOLUSDT", "LINKUSDT"]
SCORES = {coin: 10.0 for coin in STABLE + VOLATILE}


def record(timestamp, performance=None):
    """A saved portfolio; evaluated when ``performance`` is given."""
    data = {"timestamp": timestamp, "portfolio": list(performance or {}), "entry_prices": {}}
    data["evaluated"] = performance is not None
    if performance is not None:
        data["performance"] = performance
    return data


# --- logic: which coins are winners ---

def test_winners_are_the_gainers_of_the_newest_portfolio_best_first():
    history = [
        record(1.0, {"XRPUSDT": 0.5}),
        record(2.0, {"BTCUSDT": 0.01, "SOLUSDT": -0.02, "DOGEUSDT": 0.03, "ETHUSDT": 0.0}),
    ]
    assert last_portfolio_winners(history) == {"DOGEUSDT": 0.03, "BTCUSDT": 0.01}


def test_no_winners_without_an_evaluated_newest_portfolio():
    assert last_portfolio_winners([]) == {}
    # The newest record is too young to be evaluated: pick fresh, not from an older one
    assert last_portfolio_winners([record(1.0, {"BTCUSDT": 0.2}), record(2.0)]) == {}


# --- logic: picking with held coins ---

def test_all_winners_are_kept_and_nothing_is_sampled():
    held = ["BTCUSDT", "ETHUSDT", "DOGEUSDT", "SOLUSDT"]
    for _ in range(20):
        stable, volatile = pick_portfolio(STABLE, VOLATILE, SCORES, 2, 2, held=held)
        assert sorted(stable) == ["BTCUSDT", "ETHUSDT"]
        assert sorted(volatile) == ["DOGEUSDT", "SOLUSDT"]


def test_mixed_winners_are_kept_and_the_other_slots_filled():
    for _ in range(20):
        stable, volatile = pick_portfolio(STABLE, VOLATILE, SCORES, 2, 3, held=["DOGEUSDT"])
        assert len(stable) == 2 and len(volatile) == 3
        assert "DOGEUSDT" in volatile


def test_held_coins_follow_todays_bucket_and_keep_the_counts():
    # Best first: ETH and BTC fill the stable bucket; LTC does not fit
    held = ["ETHUSDT", "BTCUSDT", "LTCUSDT", "SOLUSDT"]
    stable, volatile = pick_portfolio(STABLE, VOLATILE, SCORES, 2, 2, held=held)
    assert sorted(stable) == ["BTCUSDT", "ETHUSDT"]
    assert "SOLUSDT" in volatile and len(volatile) == 2


def test_held_coins_respect_constraints():
    rules = Constraints.from_bases(exclude=["ETH"], include=["XRP"], max_per_theme=1)
    held = ["ETHUSDT", "BTCUSDT", "LTCUSDT", "DOGEUSDT", "SHIBUSDT"]
    for _ in range(20):
        stable, volatile = pick_portfolio(STABLE, VOLATILE, SCORES, 2, 3, rules, held=held)
        # Always-include first, then the best winner that fits; ETH is excluded
        assert sorted(stable) == ["BTCUSDT", "XRPUSDT"]
        # The theme cap keeps only one of the two Meme winners
        assert "DOGEUSDT" in volatile and "SHIBUSDT" not in volatile
        assert len(volatile) == 3


# --- service ---

MARKET = {
    coin: {"variance": 0.01 * (index + 1), "rsi": 50.0, "macd": 0.0, "signal": 0.0}
    for index, coin in enumerate(["BTCUSDT", "ETHUSDT", "LTCUSDT", "DOGEUSDT", "SHIBUSDT", "SOLUSDT"])
}


def _run(history, **kwargs):
    prices = {symbol: 1.0 for symbol in MARKET}
    with patch("portfolio_service.load_history", return_value=history), \
         patch("portfolio_service.get_unevaluated_records", return_value=[]), \
         patch("portfolio_service.get_tradeable_symbols", return_value=list(MARKET)), \
         patch("portfolio_service.get_latest_news", AsyncMock(return_value=[])), \
         patch("portfolio_service.fetch_all_market_data", AsyncMock(return_value=MARKET)), \
         patch("portfolio_service.analyze_news_impact", return_value=[]), \
         patch("portfolio_service.get_current_prices", return_value=prices), \
         patch("portfolio_service.record_run"):
        return asyncio.run(generate_portfolio(
            stable_count=2, volatile_count=2, variance_percentile=50.0, **kwargs
        ))


def test_generate_keeps_winners_and_marks_them():
    history = [record(1.0, {"BTCUSDT": 0.05, "LTCUSDT": -0.1, "DOGEUSDT": 0.02, "SOLUSDT": -0.03})]
    result = _run(history, hold_winners=True)
    coins = {item["coin"]: item for item in result["portfolio"]}
    assert len(coins) == 4
    assert sorted(result["held_winners"]) == ["BTCUSDT", "DOGEUSDT"]
    assert coins["BTCUSDT"]["held_return"] == 0.05
    assert coins["BTCUSDT"]["explanation"]["summary"].endswith(held_note(0.05))
    for coin, item in coins.items():
        if coin not in ("BTCUSDT", "DOGEUSDT"):
            assert "held_return" not in item


def test_generate_with_all_winners_keeps_the_whole_portfolio():
    history = [record(1.0, {"BTCUSDT": 0.05, "ETHUSDT": 0.01, "DOGEUSDT": 0.02, "SOLUSDT": 0.03})]
    result = _run(history, hold_winners=True)
    assert sorted(result["held_winners"]) == ["BTCUSDT", "DOGEUSDT", "ETHUSDT", "SOLUSDT"]


def test_generate_with_all_losers_holds_nothing():
    history = [record(1.0, {"BTCUSDT": -0.05, "DOGEUSDT": -0.02})]
    result = _run(history, hold_winners=True)
    assert result["held_winners"] == []
    assert all("held_return" not in item for item in result["portfolio"])


def test_generate_without_the_mode_holds_nothing():
    result = _run([record(1.0, {"BTCUSDT": 0.05})])
    assert "held_winners" not in result
    assert all("held_return" not in item for item in result["portfolio"])


def test_llm_mode_must_keep_the_held_coins():
    history = [record(1.0, {"BTCUSDT": 0.05})]

    async def fake_llm(**kwargs):
        assert "BTCUSDT" in kwargs["constraints"].include
        quant = kwargs["quant"]
        reasons = {coin: "kept" for coins in quant.values() for coin in coins}
        selection = {"reasons": reasons}
        return quant, selection

    with patch("portfolio_service.require_api_key"), \
         patch("portfolio_service._select_with_llm", side_effect=fake_llm):
        result = _run(history, hold_winners=True, selection_mode="llm")
    assert "BTCUSDT" in result["held_winners"]


# --- settings, API and CLI ---

@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(path))
    return path


def test_hold_winners_setting_is_off_by_default_and_persists(settings_file):
    assert load_settings().hold_winners is False
    update_settings(SettingsUpdate(hold_winners=True))
    update_settings(SettingsUpdate(stable_count=4))
    assert load_settings().hold_winners is True


client = TestClient(api_app, headers={"X-API-Key": "test-api-key"})
API_RESULT = {
    "evaluation_results": [], "held_evaluations": 0, "news": [], "sentiment_impacts": [],
    "portfolio": [], "mock": False, "held_winners": ["BTCUSDT"],
}


def test_api_generate_uses_the_saved_setting(monkeypatch):
    monkeypatch.setenv("DAILY_COIN_API_KEY", "test-api-key")
    from server import limiter

    limiter.reset()
    with patch("server.load_settings", return_value=SettingsModel(hold_winners=True)), \
         patch("server.run_portfolio_generation", AsyncMock(return_value=API_RESULT)) as gen:
        response = client.post("/api/portfolio/generate")
    assert response.status_code == 200
    assert gen.call_args.kwargs["hold_winners"] is True
    assert response.json()["held_winners"] == ["BTCUSDT"]


runner = CliRunner()
PICK = {
    "coin": "BTCUSDT", "display_name": "BTC", "type": "Stable", "price": 1.0, "score": 10.0,
    "held_return": 0.05,
}


def _cli(saved, args, held):
    result_data = {
        "evaluation_results": [], "news": [], "sentiment_impacts": [], "portfolio": [PICK],
        "held_winners": held,
    }
    with patch("main.load_settings", return_value=saved), \
         patch("main.generate_portfolio", AsyncMock(return_value=result_data)) as gen:
        result = runner.invoke(cli_app, ["run", *args])
    assert result.exit_code == 0, result.output
    return result.output, gen.call_args.kwargs["hold_winners"]


def test_cli_flag_overrides_the_saved_setting():
    output, hold = _cli(SettingsModel(), ["--hold-winners"], ["BTCUSDT"])
    assert hold is True
    assert "Held from the last portfolio: BTC (+5.00%)" in output

    _, hold = _cli(SettingsModel(hold_winners=True), ["--no-hold-winners"], [])
    assert hold is False
    _, hold = _cli(SettingsModel(hold_winners=True), [], [])
    assert hold is True


def test_cli_says_when_nothing_was_held():
    output, _ = _cli(SettingsModel(), ["--hold-winners"], [])
    assert "Hold winners: nothing held" in output
