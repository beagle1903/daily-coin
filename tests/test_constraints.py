"""Portfolio constraints (#21): exclude, always include, theme cap."""
import asyncio
import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError
from typer.testing import CliRunner

import settings
from constants import CONSTRAINT_SYMBOLS_MAX
from llm_selection import build_user_prompt, check_answer
from logic import (
    ConstraintError,
    Constraints,
    base_symbol,
    pick_portfolio,
    plan_constraints,
    theme_of,
)
from main import app as cli_app
from portfolio_service import INCLUDED_NOTE, _fill_bucket, generate_portfolio
from server import SettingsModel
from server import app as api_app
from settings import SettingsUpdate, load_settings, normalize_symbols, update_settings

MEMES = ["DOGEUSDT", "SHIBUSDT", "PEPEUSDT", "FLOKIUSDT", "BONKUSDT", "WIFUSDT"]
STABLE = ["BTCUSDT", "ETHUSDT", "LTCUSDT", "XRPUSDT"]
VOLATILE = MEMES + ["SOLUSDT", "LINKUSDT", "AAAUSDT"]
SCORES = {coin: 10.0 for coin in STABLE + VOLATILE}


def constraints(exclude=(), include=(), cap=0):
    return Constraints.from_bases(exclude, include, cap)


# --- logic ---

def test_symbols_and_themes():
    assert base_symbol("BTCUSDT") == "BTC"
    assert base_symbol("USDT") == "USDT"
    assert base_symbol("BTC") == "BTC"
    assert theme_of("DOGEUSDT") == "Meme"
    assert theme_of("AAAUSDT") is None
    assert not Constraints().active
    assert constraints(cap=2).active


def test_excluded_coins_are_never_picked():
    for _ in range(30):
        stable, volatile = pick_portfolio(
            STABLE, VOLATILE, SCORES, 2, 4, constraints(exclude=["BTC", "DOGE", "SHIB"])
        )
        assert len(stable) == 2 and len(volatile) == 4
        assert not {"BTCUSDT", "DOGEUSDT", "SHIBUSDT"} & set(stable + volatile)


def test_always_include_coins_are_picked_in_their_bucket():
    for _ in range(30):
        stable, volatile = pick_portfolio(
            STABLE, VOLATILE, SCORES, 2, 3, constraints(include=["BTC", "AAA"])
        )
        assert "BTCUSDT" in stable and "AAAUSDT" in volatile
        assert len(stable) == 2 and len(volatile) == 3


def test_theme_cap_stops_a_one_theme_volatile_sleeve():
    # Memes dominate the scores; without the cap they would usually fill the sleeve
    scores = dict(SCORES, **{coin: 30.0 for coin in MEMES})
    for _ in range(30):
        _, volatile = pick_portfolio(STABLE, VOLATILE, scores, 1, 4, constraints(cap=1))
        assert len(volatile) == 4
        assert sum(theme_of(coin) == "Meme" for coin in volatile) <= 1


@pytest.mark.parametrize(
    ("kwargs", "message"),
    [
        ({"include": ["NOPE"]}, "not in this run's tradeable universe: NOPE"),
        ({"include": ["BTC", "ETH", "LTC"]}, "3 always-include coins fall in the Stable bucket"),
        ({"include": ["DOGE", "SHIB"], "cap": 1}, "2 Meme coins in the Volatile bucket"),
        ({"exclude": ["BTC", "ETH", "LTC"]}, "Stable bucket can fill only 1 of 2"),
        ({"exclude": ["SOL", "LINK", "AAA"], "cap": 2}, "Volatile bucket can fill only 2 of 3"),
    ],
)
def test_infeasible_constraints_raise_a_clear_error(kwargs, message):
    with pytest.raises(ConstraintError, match=message):
        pick_portfolio(STABLE, VOLATILE, SCORES, 2, 3, constraints(**kwargs))


def test_plan_constraints_returns_required_coins_per_bucket():
    required = plan_constraints(
        {"Stable": STABLE, "Volatile": VOLATILE}, {"Stable": 2, "Volatile": 2},
        constraints(include=["ETH"]),
    )
    assert required == {"Stable": ["ETHUSDT"], "Volatile": []}


def test_without_constraints_a_small_bucket_gives_fewer_picks():
    stable, volatile = pick_portfolio(["BTCUSDT"], [], SCORES, 3, 2)
    assert stable == ["BTCUSDT"] and volatile == []


# --- settings ---

def test_normalize_symbols():
    assert normalize_symbols(["dogeusdt", " pepe, shib ", "DOGE", ""]) == ["DOGE", "PEPE", "SHIB"]
    assert normalize_symbols("btc,eth") == ["BTC", "ETH"]


@pytest.mark.parametrize(
    "value", [["B-C"], 5, [f"C{i}" for i in range(CONSTRAINT_SYMBOLS_MAX + 1)]]
)
def test_normalize_symbols_rejects(value):
    with pytest.raises(ValueError):
        normalize_symbols(value)


def test_settings_reject_a_coin_both_excluded_and_included():
    with pytest.raises(ValidationError, match="cannot both exclude and always include: BTC"):
        SettingsModel(exclude_symbols=["BTC"], include_symbols=["btcusdt"])


@pytest.fixture
def settings_file(tmp_path, monkeypatch):
    path = tmp_path / "settings.json"
    monkeypatch.setattr(settings, "SETTINGS_FILE", str(path))
    return path


def test_constraints_persist_through_partial_updates(settings_file):
    update_settings(SettingsUpdate(exclude_symbols=["doge"], max_per_theme=2))
    update_settings(SettingsUpdate(stable_count=4))
    loaded = load_settings()
    assert loaded.exclude_symbols == ["DOGE"] and loaded.max_per_theme == 2

    update_settings(SettingsUpdate(exclude_symbols=[], max_per_theme=0))
    assert load_settings().exclude_symbols == [] and load_settings().max_per_theme == 0


def test_an_overlap_in_the_file_drops_the_include_list(settings_file):
    settings_file.write_text(json.dumps({"exclude_symbols": ["BTC"], "include_symbols": ["BTC"]}))
    loaded = load_settings()
    assert loaded.exclude_symbols == ["BTC"] and loaded.include_symbols == []


# --- service ---

def test_fill_bucket_keeps_the_theme_cap_and_needs_a_price_for_includes():
    prices = {coin: 1.0 for coin in VOLATILE}
    prices["SOLUSDT"] = 0.0
    scores = dict(SCORES, PEPEUSDT=20.0, LINKUSDT=15.0)
    filled = _fill_bucket(["DOGEUSDT", "SOLUSDT"], VOLATILE, 2, prices, scores, max_per_theme=1)
    assert filled == ["LINKUSDT", "DOGEUSDT"]

    with pytest.raises(ConstraintError, match="No current price for always-include coin"):
        _fill_bucket(["SOLUSDT"], VOLATILE, 1, prices, scores, required=["SOLUSDT"])


def _run(market_data, **kwargs):
    prices = {symbol: 1.0 for symbol in market_data}
    with patch("portfolio_service.load_history", return_value=[]), \
         patch("portfolio_service.get_unevaluated_records", return_value=[]), \
         patch("portfolio_service.get_tradeable_symbols", return_value=list(market_data)), \
         patch("portfolio_service.get_latest_news", AsyncMock(return_value=[])), \
         patch("portfolio_service.fetch_all_market_data", AsyncMock(return_value=market_data)), \
         patch("portfolio_service.analyze_news_impact", return_value=[]), \
         patch("portfolio_service.get_current_prices", return_value=prices), \
         patch("portfolio_service.record_run") as record_run:
        result = asyncio.run(generate_portfolio(variance_percentile=50.0, **kwargs))
    return result, record_run


MARKET = {
    coin: {"variance": 0.01 * (index + 1), "rsi": 50.0, "macd": 0.0, "signal": 0.0}
    for index, coin in enumerate(["BTCUSDT", "ETHUSDT", "LTCUSDT", "DOGEUSDT", "SHIBUSDT", "SOLUSDT"])
}


def test_generate_applies_constraints_and_marks_included_picks():
    result, record_run = _run(
        MARKET, stable_count=2, volatile_count=2,
        exclude_symbols=["ETH"], include_symbols=["BTC"], max_per_theme=1,
    )
    coins = {item["coin"]: item for item in result["portfolio"]}
    assert set(coins) >= {"BTCUSDT", "LTCUSDT", "SOLUSDT"}
    assert "ETHUSDT" not in coins
    assert sum(item["theme"] == "Meme" for item in coins.values()) == 1
    assert coins["BTCUSDT"]["explanation"]["summary"].endswith(INCLUDED_NOTE)
    assert INCLUDED_NOTE not in coins["SOLUSDT"]["explanation"]["summary"]
    assert record_run.call_args.args[1] is not None  # the new portfolio was saved


def test_generate_raises_when_constraints_cannot_be_met_and_saves_no_portfolio():
    with pytest.raises(ConstraintError):
        _run(MARKET, stable_count=3, volatile_count=1, exclude_symbols=["BTC"])


def test_generate_raises_when_unpriced_coins_leave_a_constrained_bucket_short():
    prices = {symbol: 1.0 for symbol in MARKET}
    prices["LTCUSDT"] = 0.0
    with patch("portfolio_service.load_history", return_value=[]), \
         patch("portfolio_service.get_unevaluated_records", return_value=[]), \
         patch("portfolio_service.get_tradeable_symbols", return_value=list(MARKET)), \
         patch("portfolio_service.get_latest_news", AsyncMock(return_value=[])), \
         patch("portfolio_service.fetch_all_market_data", AsyncMock(return_value=MARKET)), \
         patch("portfolio_service.analyze_news_impact", return_value=[]), \
         patch("portfolio_service.get_current_prices", return_value=prices), \
         patch("portfolio_service.record_run") as record_run:
        with pytest.raises(ConstraintError, match="Stable bucket can fill only 1 of 2"):
            asyncio.run(generate_portfolio(
                stable_count=2, volatile_count=1, variance_percentile=50.0,
                exclude_symbols=["ETH"],
            ))
    record_run.assert_not_called()  # nothing to evaluate, and no portfolio saved


# --- LLM checks ---

def test_llm_answer_must_keep_includes_and_theme_cap():
    shortlists = {"Volatile": ["DOGEUSDT", "SHIBUSDT", "SOLUSDT"]}
    answer = {"picks": [{"id": "DOGEUSDT", "reason": "a"}, {"id": "SHIBUSDT", "reason": "b"}]}
    _, problems = check_answer(
        answer, shortlists, {"Volatile": 2}, constraints(include=["SOL"], cap=1)
    )
    assert "SOLUSDT must be picked (always include)." in problems
    assert "2 Meme coins picked from the Volatile bucket; at most 1 allowed." in problems

    good = {"picks": [{"id": "DOGEUSDT", "reason": "a"}, {"id": "SOLUSDT", "reason": "b"}]}
    _, problems = check_answer(good, shortlists, {"Volatile": 2}, constraints(include=["SOL"], cap=1))
    assert problems == []


def test_llm_prompt_carries_themes_and_constraints():
    breakdown = {
        "base": 10.0, "history_adjustment": 0.0, "news_adjustment": 0.0, "rsi_adjustment": 0.0,
        "macd_adjustment": 0.0, "news_headline": None, "news_sentiment": None,
        "rsi": 50.0, "macd": 0.0, "signal": 0.0, "score": 10.0,
    }
    args = (
        {"Volatile": ["DOGEUSDT"]}, {"Volatile": 1}, {"DOGEUSDT": breakdown},
        {"DOGEUSDT": {"variance": 0.1}}, {"DOGEUSDT": 1.0}, {},
    )
    data = json.loads(build_user_prompt(*args, constraints(include=["DOGE"], cap=2)))
    assert data["shortlist"][0]["theme"] == "Meme"
    assert data["constraints"] == {"always_include": ["DOGEUSDT"], "max_per_theme_per_bucket": 2}
    assert "constraints" not in json.loads(build_user_prompt(*args))


# --- API ---

client = TestClient(api_app, headers={"X-API-Key": "test-api-key"})


@pytest.fixture
def api_key(monkeypatch):
    monkeypatch.setenv("DAILY_COIN_API_KEY", "test-api-key")
    from server import limiter

    limiter.reset()


def test_api_generate_uses_saved_constraints_and_reports_infeasible_ones(api_key):
    saved = SettingsModel(exclude_symbols=["DOGE"], include_symbols=["BTC"], max_per_theme=2)
    error = AsyncMock(side_effect=ConstraintError("The Volatile bucket can fill only 2 of 6 picks."))
    with patch("server.load_settings", return_value=saved), \
         patch("server.run_portfolio_generation", error) as mock_gen:
        response = client.post("/api/portfolio/generate")

    assert response.status_code == 422
    assert response.json() == {"detail": "The Volatile bucket can fill only 2 of 6 picks."}
    kwargs = mock_gen.call_args.kwargs
    assert kwargs["exclude_symbols"] == ["DOGE"] and kwargs["include_symbols"] == ["BTC"]
    assert kwargs["max_per_theme"] == 2


def test_api_settings_reject_an_overlap_with_stored_values(api_key, settings_file):
    assert client.post("/api/settings", json={"exclude_symbols": ["btc"]}).status_code == 200

    response = client.post("/api/settings", json={"include_symbols": ["BTC"]})
    assert response.status_code == 422
    assert "cannot both exclude and always include: BTC" in response.json()["detail"]

    assert client.post("/api/settings", json={"include_symbols": ["B-C"]}).status_code == 422
    assert client.post("/api/settings", json={"max_per_theme": -1}).status_code == 422


# --- CLI ---

runner = CliRunner()
RUN_RESULT = {"evaluation_results": [], "news": [], "sentiment_impacts": [], "portfolio": []}


def test_cli_constraint_options_override_saved_settings():
    saved = SettingsModel(exclude_symbols=["PEPE"], max_per_theme=1)
    with patch("main.load_settings", return_value=saved), \
         patch("main.generate_portfolio", AsyncMock(return_value=RUN_RESULT)) as mock_gen:
        result = runner.invoke(cli_app, ["run", "--include", "btc,eth", "--max-per-theme", "2"])

    assert result.exit_code == 0, result.output
    kwargs = mock_gen.call_args.kwargs
    assert kwargs["exclude_symbols"] == ["PEPE"]
    assert kwargs["include_symbols"] == ["BTC", "ETH"]
    assert kwargs["max_per_theme"] == 2
    assert "Constraints: never PEPE; always BTC, ETH; at most 2 per theme" in result.output


@pytest.mark.parametrize(
    "args", [["--exclude", "btc", "--include", "BTC"], ["--exclude", "B-C"]]
)
def test_cli_rejects_bad_constraint_options(args):
    with patch("main.load_settings", return_value=SettingsModel()), \
         patch("main.generate_portfolio", AsyncMock(return_value=RUN_RESULT)) as mock_gen:
        result = runner.invoke(cli_app, ["run", *args])
    assert result.exit_code == 2
    mock_gen.assert_not_called()


def test_cli_prints_infeasible_constraints():
    error = AsyncMock(side_effect=ConstraintError("The Stable bucket can fill only 1 of 3 picks."))
    with patch("main.load_settings", return_value=SettingsModel()), \
         patch("main.generate_portfolio", error):
        result = runner.invoke(cli_app, ["run", "--exclude", "BTC"])
    assert result.exit_code == 2
    assert "Constraints cannot be met" in result.output
    assert "fill only 1 of 3" in result.output
