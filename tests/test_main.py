from unittest.mock import AsyncMock, patch

import pytest
from typer.testing import CliRunner

from main import app

runner = CliRunner()

def test_run_portfolio_bounds():
    # Stable < 1 should fail
    result = runner.invoke(app, ["run", "--stable", "0", "--volatile", "3"])
    assert result.exit_code != 0

    # Volatile < 1 should fail
    result = runner.invoke(app, ["run", "--stable", "2", "--volatile", "-1"])
    assert result.exit_code != 0

def test_run_command_success():
    mock_portfolio_result = {
        "evaluation_results": [],
        "news": [
            {"title": "Bitcoin bottom is in", "link": "http://test.com", "source": "CoinDesk", "timestamp": 12345678}
        ],
        "sentiment_impacts": [
            {"coin": "BTCUSDT", "headline": "Bitcoin bottom is in", "polarity": 0.5, "adjustment": 1.0, "sentiment": "Bullish"}
        ],
        "portfolio": [
            {
                "coin": "BTCUSDT",
                "display_name": "BTC",
                "type": "Stable",
                "price": 90000.0,
                "score": 15.0,
                "rsi": 50.0,
                "variance": 0.02,
                "explanation": {
                    "summary": "BTC is in the Stable bucket (lowest ~33% of 30-day variance among tradeable pairs this run). It was sampled with this weight, not chosen as a guaranteed top pick.",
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
                    "score": 15.0,
                    "bucket_size": 2,
                    "bucket_rank": 1,
                    "bucket_avg_score": 12.5,
                },
            },
            {"coin": "ETHUSDT", "display_name": "ETH", "type": "Volatile", "price": 3000.0, "score": 10.0, "rsi": 50.0, "variance": 0.05},
        ],
    }

    with patch("main.generate_portfolio", AsyncMock(return_value=mock_portfolio_result)):
        result = runner.invoke(app, ["run", "--stable", "2", "--volatile", "2"])

        assert result.exit_code == 0
        assert "Starting Crypto Portfolio Generator" in result.output
        assert "Top Crypto Headlines" in result.output
        assert "Recommended Portfolio" in result.output
        assert "Why these picks" in result.output
        assert "BTC is in the Stable bucket" in result.output
        assert "sampled with this weight" in result.output


def test_run_command_escapes_rich_markup_in_explanation():
    mock_portfolio_result = {
        "evaluation_results": [],
        "news": [],
        "sentiment_impacts": [],
        "portfolio": [
            {
                "coin": "BTCUSDT",
                "display_name": "BTC",
                "type": "Stable",
                "price": 90000.0,
                "score": 15.0,
                "rsi": 50.0,
                "variance": 0.02,
                "explanation": {
                    "summary": "[bold red]injected[/bold red]",
                },
            },
        ],
    }

    with patch("main.generate_portfolio", AsyncMock(return_value=mock_portfolio_result)):
        result = runner.invoke(app, ["run", "--stable", "1", "--volatile", "1"])

        assert result.exit_code == 0
        assert "[bold red]injected[/bold red]" in result.output


def test_run_command_skips_why_line_when_explanation_missing():
    mock_portfolio_result = {
        "evaluation_results": [],
        "news": [],
        "sentiment_impacts": [],
        "portfolio": [
            {"coin": "BTCUSDT", "display_name": "BTC", "type": "Stable", "price": 90000.0, "score": 15.0, "rsi": 50.0, "variance": 0.02},
        ],
    }
    with patch("main.generate_portfolio", AsyncMock(return_value=mock_portfolio_result)):
        result = runner.invoke(app, ["run", "--stable", "1", "--volatile", "1"])
        assert result.exit_code == 0
        assert "Recommended Portfolio" in result.output
        assert "BTC is in the Stable bucket" not in result.output


def test_run_command_error():
    mock_error_result = {"error": "Could not fetch valid symbols from Binance."}

    with patch("main.generate_portfolio", AsyncMock(return_value=mock_error_result)):
        result = runner.invoke(app, ["run", "--stable", "2", "--volatile", "2"])

        assert result.exit_code == 0
        assert "Could not fetch valid symbols" in result.output

def test_history_command():
    mock_history = [
        {
            "timestamp": 12345678,
            "portfolio": ["BTCUSDT", "ETHUSDT"],
            "entry_prices": {"BTCUSDT": 90000.0, "ETHUSDT": 3000.0},
            "evaluated": True,
            "performance": {"BTCUSDT": 0.05, "ETHUSDT": -0.02}
        }
    ]
    with patch("main.load_history", return_value=mock_history):
        result = runner.invoke(app, ["history"])
        assert result.exit_code == 0
        assert "Portfolio from" in result.output
        assert "BTC" in result.output
        assert "ETH" in result.output


def test_history_command_compares_with_btc():
    base = {"portfolio": ["ETHUSDT"], "entry_prices": {}, "evaluated": True}
    mock_history = [
        {**base, "timestamp": 1, "performance": {"ETHUSDT": 0.03},
         "portfolio_return": 0.03, "btc_return": 0.01},
        {**base, "timestamp": 2, "performance": {"ETHUSDT": -0.02},
         "portfolio_return": -0.02, "btc_return": 0.01},
        # Older record: no saved returns, average recomputed, BTC unknown
        {**base, "timestamp": 3, "performance": {"ETHUSDT": 0.04}},
    ]
    with patch("main.load_history", return_value=mock_history):
        result = runner.invoke(app, ["history"])

    assert result.exit_code == 0
    assert "beat BTC by 2.00 pts" in result.output
    assert "trailed BTC by 3.00 pts" in result.output
    assert "+4.00%, BTC: price unavailable" in result.output
    assert "-100" not in result.output


def test_run_command_prints_btc_comparison_for_evaluations():
    result_payload = {
        "evaluation_results": [
            {"timestamp": 1, "performance": {"ETHUSDT": 0.05},
             "portfolio_return": 0.05, "btc_return": None},
        ],
        "held_evaluations": 0,
        "news": [],
        "sentiment_impacts": [],
        "portfolio": [],
        "mock": False,
    }
    with patch("main.generate_portfolio", AsyncMock(return_value=result_payload)):
        result = runner.invoke(app, ["run"])

    assert result.exit_code == 0
    assert "BTC: price unavailable" in result.output


def test_run_command_shows_mock_notice():
    mock_portfolio_result = {
        "evaluation_results": [],
        "news": [],
        "sentiment_impacts": [],
        "portfolio": [
            {"coin": "BTCUSDT", "display_name": "BTC", "type": "Stable", "price": 95230.15, "score": 10.0, "rsi": 50.0, "variance": 0.02},
        ],
        "mock": True,
    }

    with patch("main.generate_portfolio", AsyncMock(return_value=mock_portfolio_result)):
        result = runner.invoke(app, ["run"])

    assert result.exit_code == 0
    assert "mock market data" in result.output
    assert "not saved to history" in result.output
    assert "Run again later to evaluate these picks" not in result.output


def test_run_command_reports_held_evaluations():
    mock_portfolio_result = {
        "evaluation_results": [],
        "held_evaluations": 2,
        "news": [],
        "sentiment_impacts": [],
        "portfolio": [
            {"coin": "BTCUSDT", "display_name": "BTC", "type": "Stable", "price": 90000.0, "score": 10.0, "rsi": 50.0, "variance": 0.02},
        ],
        "mock": False,
    }

    with patch("main.generate_portfolio", AsyncMock(return_value=mock_portfolio_result)):
        result = runner.invoke(app, ["run"])

    assert result.exit_code == 0
    output = " ".join(result.output.split())  # undo terminal line wrapping
    assert "2 recent portfolio(s)" in output
    assert "evaluated on a later run" in output
    assert "No unevaluated past portfolios found" not in output


MINIMAL_RUN_RESULT = {
    "evaluation_results": [],
    "news": [],
    "sentiment_impacts": [],
    "portfolio": [
        {"coin": "BTCUSDT", "display_name": "BTC", "type": "Stable", "price": 90000.0, "score": 10.0, "rsi": 50.0, "variance": 0.02},
    ],
}


def _stored_settings():
    from settings import SettingsModel

    return SettingsModel(stable_count=4, volatile_count=7, variance_percentile=45.0)


def test_run_command_shows_sub_cent_entry_price():
    result_with_shib = dict(MINIMAL_RUN_RESULT, portfolio=[
        {"coin": "SHIBUSDT", "display_name": "SHIB", "type": "Volatile", "price": 0.0000245, "score": 10.0, "rsi": 50.0, "variance": 0.05},
    ])
    with patch("main.load_settings", return_value=_stored_settings()), \
         patch("main.generate_portfolio", AsyncMock(return_value=result_with_shib)):
        result = runner.invoke(app, ["run"])

    assert result.exit_code == 0
    assert "$0.00002450" in result.output
    assert "$0.0000 " not in result.output


def test_run_command_uses_saved_settings_by_default():
    with patch("main.load_settings", return_value=_stored_settings()), \
         patch("main.generate_portfolio", AsyncMock(return_value=MINIMAL_RUN_RESULT)) as mock_gen:
        result = runner.invoke(app, ["run"])

    assert result.exit_code == 0
    mock_gen.assert_called_once_with(stable_count=4, volatile_count=7, variance_percentile=45.0, selection_mode="quant", llm_provider="openrouter", llm_model=None, exclude_symbols=[], include_symbols=[], max_per_theme=0, hold_winners=False)


def test_run_command_options_override_saved_settings():
    with patch("main.load_settings", return_value=_stored_settings()), \
         patch("main.generate_portfolio", AsyncMock(return_value=MINIMAL_RUN_RESULT)) as mock_gen:
        result = runner.invoke(app, ["run", "--stable", "2", "--variance-percentile", "20"])

    assert result.exit_code == 0
    mock_gen.assert_called_once_with(stable_count=2, volatile_count=7, variance_percentile=20.0, selection_mode="quant", llm_provider="openrouter", llm_model=None, exclude_symbols=[], include_symbols=[], max_per_theme=0, hold_winners=False)


def test_run_command_rejects_out_of_range_options():
    with patch("main.load_settings", return_value=_stored_settings()), \
         patch("main.generate_portfolio", AsyncMock(return_value=MINIMAL_RUN_RESULT)) as mock_gen:
        for args in (
            ["run", "--variance-percentile", "0"],
            ["run", "--variance-percentile", "100"],
            ["run", "--stable", "51"],
        ):
            assert runner.invoke(app, args).exit_code != 0

    mock_gen.assert_not_called()


@pytest.mark.parametrize(
    "args, expected",
    [([], False), (["--reload"], True), (["--no-reload"], False)],
)
def test_serve_reload_is_opt_in(args, expected):
    with patch("uvicorn.run") as mock_run:
        result = runner.invoke(app, ["serve", *args])
    assert result.exit_code == 0
    assert mock_run.call_args.kwargs["reload"] is expected
