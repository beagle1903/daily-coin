import json
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient

from server import SettingsModel, app

TEST_API_KEY = "test-api-key"
AUTH_HEADERS = {"X-API-Key": TEST_API_KEY}

client = TestClient(app, headers=AUTH_HEADERS)


@pytest.fixture(autouse=True)
def configure_api_key(monkeypatch):
    monkeypatch.setenv("DAILY_COIN_API_KEY", TEST_API_KEY)


@pytest.fixture(autouse=True)
def reset_rate_limiter():
    from server import limiter

    limiter.reset()
    yield
    limiter.reset()


# --- Settings Endpoints ---

def test_get_settings_defaults(tmp_path, monkeypatch):
    """When no settings file exists, defaults should be returned."""
    monkeypatch.setattr("settings.SETTINGS_FILE", str(tmp_path / "settings.json"))
    response = client.get("/api/settings")
    assert response.status_code == 200
    data = response.json()
    assert data["stable_count"] == 3
    assert data["volatile_count"] == 6


def test_update_settings(tmp_path, monkeypatch):
    settings_file = str(tmp_path / "settings.json")
    monkeypatch.setattr("settings.SETTINGS_FILE", settings_file)

    response = client.post(
        "/api/settings",
        json={"stable_count": 5, "volatile_count": 10}
    )
    assert response.status_code == 200
    data = response.json()
    assert data["stable_count"] == 5
    assert data["volatile_count"] == 10

    # Verify persistence
    response = client.get("/api/settings")
    assert response.json()["stable_count"] == 5


def test_get_settings_with_existing_file(tmp_path, monkeypatch):
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(json.dumps({"stable_count": 2, "volatile_count": 4}))
    monkeypatch.setattr("settings.SETTINGS_FILE", str(settings_file))

    response = client.get("/api/settings")
    assert response.status_code == 200
    data = response.json()
    assert data["stable_count"] == 2
    assert data["volatile_count"] == 4


# --- History Endpoint ---

def test_get_history_empty():
    with patch("server.load_history", return_value=[]):
        response = client.get("/api/history")
        assert response.status_code == 200
        assert response.json() == []


def test_get_history_with_records():
    mock_history = [
        {
            "timestamp": 12345,
            "portfolio": ["BTCUSDT"],
            "entry_prices": {"BTCUSDT": 90000.0},
            "evaluated": True,
            "performance": {"BTCUSDT": 0.05}
        }
    ]
    with patch("server.load_history", return_value=mock_history):
        response = client.get("/api/history")
        assert response.status_code == 200
        data = response.json()
        assert len(data) == 1
        assert data[0]["portfolio"] == ["BTCUSDT"]


# --- Portfolio Generation Endpoint ---

def test_generate_portfolio_success():
    mock_result = {
        "evaluation_results": [],
        "news": [{"title": "BTC news", "source": "CoinDesk", "link": "http://test.com", "timestamp": 123}],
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
                    "summary": "BTC is in the Stable bucket (lowest ~33% of 30-day variance among tradeable pairs this run).",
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
                    "bucket_size": 4,
                    "bucket_rank": 1,
                    "bucket_avg_score": 12.0,
                },
            }
        ],
    }

    with patch("server.run_portfolio_generation", AsyncMock(return_value=mock_result)), \
         patch("server.load_settings", return_value=SettingsModel(stable_count=3, volatile_count=6)):
        response = client.post("/api/portfolio/generate")
        assert response.status_code == 200
        data = response.json()
        assert "portfolio" in data
        assert len(data["portfolio"]) == 1
        assert data["portfolio"][0]["coin"] == "BTCUSDT"
        # Internal fields should be stripped
        assert "scores" not in data
        assert "prices" not in data
        explanation = data["portfolio"][0]["explanation"]
        assert explanation["summary"]
        assert explanation["score"] == 15.0
        assert explanation["bucket_rank"] == 1
        assert "market_data" not in data


def test_generate_portfolio_with_params():
    mock_result = {
        "evaluation_results": [],
        "news": [],
        "sentiment_impacts": [],
        "portfolio": [
            {"coin": "ETHUSDT", "display_name": "ETH", "type": "Volatile", "price": 3000.0, "score": 10.0, "rsi": 50.0, "variance": 0.05}
        ],
    }

    with patch("server.run_portfolio_generation", AsyncMock(return_value=mock_result)) as mock_gen, \
         patch("server.load_settings", return_value=SettingsModel(stable_count=3, volatile_count=6)):
        response = client.post("/api/portfolio/generate?stable=2&volatile=4")
        assert response.status_code == 200
        # Verify the service was called with the query params
        mock_gen.assert_called_once_with(stable_count=2, volatile_count=4, variance_percentile=33.3, selection_mode="quant", llm_provider="openrouter", llm_model=None, exclude_symbols=[], include_symbols=[], max_per_theme=0, hold_winners=False)


def test_generate_portfolio_error():
    mock_result = {"error": "Could not fetch valid symbols from Binance."}

    with patch("server.run_portfolio_generation", AsyncMock(return_value=mock_result)), \
         patch("server.load_settings", return_value=SettingsModel(stable_count=3, volatile_count=6)):
        response = client.post("/api/portfolio/generate")
        assert response.status_code == 502
        assert "Could not fetch valid symbols" in response.json()["detail"]


def test_generate_portfolio_uses_settings_fallback():
    """When no query params are given, should use persistent settings."""
    mock_result = {
        "evaluation_results": [],
        "news": [],
        "sentiment_impacts": [],
        "portfolio": [
            {"coin": "BTCUSDT", "display_name": "BTC", "type": "Stable", "price": 90000.0, "score": 15.0, "rsi": 50.0, "variance": 0.02}
        ],
    }

    with patch("server.run_portfolio_generation", AsyncMock(return_value=mock_result)) as mock_gen, \
         patch("server.load_settings", return_value=SettingsModel(stable_count=5, volatile_count=8)):
        response = client.post("/api/portfolio/generate")
        assert response.status_code == 200
        # Should use the settings values
        mock_gen.assert_called_once_with(stable_count=5, volatile_count=8, variance_percentile=33.3, selection_mode="quant", llm_provider="openrouter", llm_model=None, exclude_symbols=[], include_symbols=[], max_per_theme=0, hold_winners=False)


def test_generate_portfolio_rejects_zero_stable():
    response = client.post("/api/portfolio/generate?stable=0&volatile=4")
    assert response.status_code == 422


def test_generate_portfolio_rejects_negative_volatile():
    response = client.post("/api/portfolio/generate?stable=2&volatile=-1")
    assert response.status_code == 422


def test_generate_portfolio_rejects_stable_above_max():
    response = client.post("/api/portfolio/generate?stable=51&volatile=4")
    assert response.status_code == 422


def test_generate_portfolio_rejects_volatile_above_max():
    response = client.post("/api/portfolio/generate?stable=2&volatile=51")
    assert response.status_code == 422


def test_update_settings_rejects_out_of_range_counts():
    response = client.post(
        "/api/settings",
        json={"stable_count": 0, "volatile_count": 51},
    )
    assert response.status_code == 422


def test_cors_allows_only_get_and_post():
    from server import app as fastapi_app

    cors = next(
        m for m in fastapi_app.user_middleware
        if m.cls.__name__ == "CORSMiddleware"
    )
    assert set(cors.kwargs["allow_methods"]) == {"GET", "POST"}
    assert "*" not in cors.kwargs["allow_headers"]
    assert "X-API-Key" in cors.kwargs["allow_headers"]


# --- API key authentication ---

def test_settings_rejects_missing_api_key():
    bare = TestClient(app)
    response = bare.get("/api/settings")
    assert response.status_code == 401


def test_settings_rejects_wrong_api_key():
    response = TestClient(app).get("/api/settings", headers={"X-API-Key": "wrong-key"})
    assert response.status_code == 401


def test_generate_rejects_missing_api_key():
    bare = TestClient(app)
    response = bare.post("/api/portfolio/generate")
    assert response.status_code == 401


def test_rejects_when_api_key_not_configured(monkeypatch):
    monkeypatch.delenv("DAILY_COIN_API_KEY", raising=False)
    response = TestClient(app).get("/api/settings", headers=AUTH_HEADERS)
    assert response.status_code == 401


# --- Rate limiting ---

def test_generate_portfolio_rate_limited():
    mock_result = {
        "evaluation_results": [],
        "news": [],
        "sentiment_impacts": [],
        "portfolio": [],
    }
    with patch("server.run_portfolio_generation", AsyncMock(return_value=mock_result)), \
         patch("server.load_settings", return_value=SettingsModel(stable_count=3, volatile_count=6)):
        statuses = [
            client.post("/api/portfolio/generate").status_code
            for _ in range(11)
        ]
    assert statuses[-1] == 429
    assert 200 in statuses


@pytest.mark.parametrize("service_result, expected", [({"mock": True}, True), ({}, False)])
def test_generate_portfolio_reports_mock_flag(service_result, expected):
    mock_result = {"evaluation_results": [], "news": [], "sentiment_impacts": [], "portfolio": [], **service_result}

    with patch("server.run_portfolio_generation", AsyncMock(return_value=mock_result)), \
         patch("server.load_settings", return_value=SettingsModel(stable_count=3, volatile_count=6)):
        response = client.post("/api/portfolio/generate")

    assert response.status_code == 200
    assert response.json()["mock"] is expected


def test_generate_portfolio_rejects_get():
    """Generation has side effects (history writes), so it is POST only."""
    with patch("server.run_portfolio_generation", AsyncMock()) as mock_gen:
        response = client.get("/api/portfolio/generate")

    assert response.status_code == 405
    mock_gen.assert_not_called()


def test_generate_portfolio_reports_held_evaluations():
    mock_result = {
        "evaluation_results": [], "held_evaluations": 2,
        "news": [], "sentiment_impacts": [], "portfolio": [],
    }

    with patch("server.run_portfolio_generation", AsyncMock(return_value=mock_result)), \
         patch("server.load_settings", return_value=SettingsModel(stable_count=3, volatile_count=6)):
        response = client.post("/api/portfolio/generate")

    assert response.json()["held_evaluations"] == 2


def test_update_settings_keeps_variance_percentile_when_only_counts_are_sent(tmp_path, monkeypatch):
    """The dashboard posts only the two counts; a custom percentile must survive."""
    settings_file = tmp_path / "settings.json"
    settings_file.write_text(json.dumps(
        {"stable_count": 3, "volatile_count": 6, "variance_percentile": 45.0}
    ))
    monkeypatch.setattr("settings.SETTINGS_FILE", str(settings_file))

    response = client.post("/api/settings", json={"stable_count": 5, "volatile_count": 10})

    assert response.status_code == 200
    assert response.json() == {
        "stable_count": 5, "volatile_count": 10, "variance_percentile": 45.0,
        "exclude_symbols": [], "include_symbols": [], "max_per_theme": 0, "hold_winners": False,
    }
    assert json.loads(settings_file.read_text())["variance_percentile"] == 45.0


@pytest.mark.parametrize("value", [0, -1, 100, 150])
def test_update_settings_rejects_out_of_range_variance_percentile(tmp_path, monkeypatch, value):
    settings_file = tmp_path / "settings.json"
    monkeypatch.setattr("settings.SETTINGS_FILE", str(settings_file))

    response = client.post("/api/settings", json={"variance_percentile": value})

    assert response.status_code == 422
    assert not settings_file.exists()


def test_generate_portfolio_uses_stored_variance_percentile():
    mock_result = {"evaluation_results": [], "news": [], "sentiment_impacts": [], "portfolio": []}
    stored = SettingsModel(stable_count=3, volatile_count=6, variance_percentile=45.0)

    with patch("server.run_portfolio_generation", AsyncMock(return_value=mock_result)) as mock_gen, \
         patch("server.load_settings", return_value=stored):
        client.post("/api/portfolio/generate")

    mock_gen.assert_called_once_with(stable_count=3, volatile_count=6, variance_percentile=45.0, selection_mode="quant", llm_provider="openrouter", llm_model=None, exclude_symbols=[], include_symbols=[], max_per_theme=0, hold_winners=False)


def test_history_keeps_old_records_without_picks_or_performance():
    old = {"timestamp": 1.0, "portfolio": ["BTCUSDT"], "entry_prices": {"BTCUSDT": 10.0}, "evaluated": False}
    with patch("server.load_history", return_value=[old]):
        response = client.get("/api/history")
    assert response.status_code == 200
    assert response.json()[0]["portfolio"] == ["BTCUSDT"]


def test_openapi_describes_generate_and_history_payloads():
    schema = client.get("/openapi.json").json()
    generate = schema["paths"]["/api/portfolio/generate"]["post"]["responses"]
    assert "GenerateResponse" in str(generate["200"])
    assert "502" in generate
    assert "HistoryRecord" in str(schema["paths"]["/api/history"]["get"]["responses"]["200"])


def test_cors_does_not_allow_credentials():
    cors = next(m for m in app.user_middleware if m.cls.__name__ == "CORSMiddleware")
    assert not cors.kwargs.get("allow_credentials", False)
