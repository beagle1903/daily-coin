"""LLM selection mode end to end: pipeline, history, API and CLI. No network."""
import asyncio
import json
import random
from unittest.mock import AsyncMock, patch

import pytest
from fastapi.testclient import TestClient
from typer.testing import CliRunner

import portfolio_service
from history import JsonHistoryRepository
from llm_client import LLM_INVALID_RESPONSE, LLM_UNAVAILABLE, LLMError
from main import app as cli
from server import app, limiter
from settings import SettingsModel

# Two stable and two volatile coins at a 50% variance percentile
MARKET = {
    "BTCUSDT": {"variance": 0.01, "rsi": 25.0, "macd": 0.1, "signal": 0.0},
    "ETHUSDT": {"variance": 0.02, "rsi": 50.0, "macd": 0.0, "signal": 0.0},
    "SOLUSDT": {"variance": 0.10, "rsi": 50.0, "macd": 0.0, "signal": 0.0},
    "XRPUSDT": {"variance": 0.12, "rsi": 40.0, "macd": 0.0, "signal": 0.05},
}
PRICES = {coin: 2.0 for coin in MARKET}
REPLY = json.dumps({"picks": [
    {"id": "ethusdt", "reason": "Steady."},
    {"id": "XRPUSDT", "reason": "Cheap momentum."},
]})
# What the seeded quant sampler picks is replaced or kept relative to this answer
LLM_COINS = ["ETHUSDT", "XRPUSDT"]


@pytest.fixture(autouse=True)
def environment(tmp_path, monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setenv("DAILY_COIN_API_KEY", "local")
    history_file = tmp_path / "history.json"
    monkeypatch.setattr("history._default_repo", JsonHistoryRepository(str(history_file)))
    monkeypatch.setattr("main.load_settings", lambda: SettingsModel(stable_count=1, volatile_count=1))
    monkeypatch.setattr("server.load_settings", lambda: SettingsModel(stable_count=1, volatile_count=1))
    monkeypatch.setattr(portfolio_service, "get_tradeable_symbols", lambda limit: list(MARKET))
    monkeypatch.setattr(portfolio_service, "get_current_prices", lambda symbols: PRICES)
    monkeypatch.setattr(portfolio_service, "get_latest_news", AsyncMock(return_value=[]))
    monkeypatch.setattr(portfolio_service, "fetch_all_market_data", AsyncMock(return_value=MARKET))
    limiter.reset()
    return history_file


def _run(**options):
    random.seed(1)
    return asyncio.run(
        portfolio_service.generate_portfolio(1, 1, variance_percentile=50.0, **options)
    )


def _stub(reply=REPLY):
    return patch("llm_selection.chat_completion", return_value=reply)


def test_llm_run_returns_and_saves_selection(environment):
    quant = [item["coin"] for item in _run()["portfolio"]]
    with _stub() as chat:
        result = _run(selection_mode="llm", llm_model="vendor/model")

    assert [item["coin"] for item in result["portfolio"]] == LLM_COINS
    assert result["portfolio"][0]["reason"] == "Steady."
    summary = result["portfolio"][0]["explanation"]["summary"]
    assert "chosen by the model vendor/model" in summary and "sampled" not in summary
    selection = result["selection"]
    assert selection["model"] == "vendor/model" and selection["attempts"] == 1
    assert selection["shortlist_size"] == 4
    assert selection["replaced"] == [c for c in quant if c not in LLM_COINS]
    assert selection["added"] == [c for c in LLM_COINS if c not in quant]
    assert chat.call_args.args[0] == "vendor/model"

    record = json.loads(environment.read_text())[-1]
    assert record["portfolio"] == LLM_COINS
    assert record["selection"] == selection
    assert record["picks"][1]["reason"] == "Cheap momentum."


def test_quant_run_has_no_llm_fields_and_makes_no_call(environment):
    with patch("llm_selection.chat_completion") as chat:
        result = _run()

    chat.assert_not_called()
    assert "selection" not in result
    assert all("reason" not in item for item in result["portfolio"])
    assert "sampled with this weight" in result["portfolio"][0]["explanation"]["summary"]
    assert "selection" not in json.loads(environment.read_text())[-1]


def test_missing_key_fails_before_any_work(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    with patch("portfolio_service.load_history") as load, pytest.raises(LLMError) as error:
        _run(selection_mode="llm")
    assert error.value.code == "LLM_KEY_MISSING"
    load.assert_not_called()


def test_failure_saves_evaluations_but_no_new_portfolio(environment):
    old = {"timestamp": 1_000.0, "portfolio": ["BTCUSDT"], "entry_prices": {"BTCUSDT": 1.0},
           "evaluated": False}
    environment.write_text(json.dumps([old]))
    with patch("history._default_repo.ttl_seconds", 10**12), \
         _stub("not json"), pytest.raises(LLMError):
        _run(selection_mode="llm")

    records = json.loads(environment.read_text())
    assert len(records) == 1 and records[0]["evaluated"] is True


def test_mock_data_is_never_sent_to_the_model():
    with patch("portfolio_service.mock_serve_count", side_effect=[0] + [1] * 20), \
         _stub() as chat, pytest.raises(LLMError) as error:
        _run(selection_mode="llm")
    assert error.value.code == "LLM_UNAVAILABLE"
    chat.assert_not_called()


def test_no_priced_coins_makes_no_call(monkeypatch):
    monkeypatch.setattr(portfolio_service, "get_current_prices", lambda symbols: {})
    with _stub() as chat:
        assert "error" in _run(selection_mode="llm")
    chat.assert_not_called()


def _post(query):
    # variance_percentile comes from settings (33.3), so only BTC is stable here
    return TestClient(app).post(
        f"/api/portfolio/generate{query}", headers={"X-API-Key": "local"}
    )


API_REPLY = json.dumps({"picks": [
    {"id": "BTCUSDT", "reason": "One."}, {"id": "XRPUSDT", "reason": "Two."},
]})


def test_api_llm_success_and_history():
    with _stub(API_REPLY):
        response = _post("?selection_mode=llm")
    assert response.status_code == 200
    body = response.json()
    assert body["selection"]["mode"] == "llm"
    assert [item["reason"] for item in body["portfolio"]] == ["One.", "Two."]

    history = TestClient(app).get("/api/history", headers={"X-API-Key": "local"}).json()
    assert history[-1]["selection"] == body["selection"]


def test_api_quant_payload_has_no_new_fields():
    body = _post("").json()
    assert set(body) == {
        "evaluation_results", "held_evaluations", "news", "sentiment_impacts", "portfolio", "mock"
    }
    assert all("reason" not in item for item in body["portfolio"])
    history = TestClient(app).get("/api/history", headers={"X-API-Key": "local"}).json()
    assert "selection" not in history[-1]
    assert all("reason" not in pick for pick in history[-1]["picks"])


def test_openapi_describes_the_llm_fields():
    schemas = app.openapi()["components"]["schemas"]
    for name, field in (("GenerateResponse", "selection"), ("Pick", "reason")):
        matches = [v for k, v in schemas.items() if k.startswith(name)]
        assert any(field in schema["properties"] for schema in matches), name


def test_api_missing_key_is_503_before_refresh(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    with patch("portfolio_service.get_tradeable_symbols") as refresh:
        response = _post("?selection_mode=llm")
    assert response.status_code == 503
    assert response.json()["code"] == "LLM_KEY_MISSING"
    refresh.assert_not_called()


@pytest.mark.parametrize("code", [LLM_UNAVAILABLE, LLM_INVALID_RESPONSE])
def test_api_llm_failures_are_502(code):
    with patch("llm_selection.chat_completion", side_effect=LLMError(code, "failed")):
        response = _post("?selection_mode=llm")
    assert response.status_code == 502
    assert response.json() == {"detail": "failed", "code": code}


@pytest.mark.parametrize(
    "query",
    ["?selection_mode=ai", "?llm_provider=other", "?llm_model=a%20b", "?llm_model=",
     "?llm_model=" + "x" * 121],
)
def test_api_invalid_options_are_422(query):
    assert _post(query).status_code == 422


def test_cli_llm_run_and_history_show_model_and_reasons(environment):
    reply = API_REPLY
    with _stub(reply):
        run = CliRunner().invoke(
            cli, ["run", "--selection-mode", "llm", "--llm-model", "vendor/model"],
            env={"COLUMNS": "200"},
        )
    assert run.exit_code == 0, run.output
    for text in ("Picked by vendor/model", "Quant picks replaced", "One.", "Two."):
        assert text in run.output

    records = json.loads(environment.read_text())
    records[-1].update(evaluated=True, performance={"BTCUSDT": 0.1})
    environment.write_text(json.dumps(records))
    history = CliRunner().invoke(cli, ["history"], env={"COLUMNS": "200"})
    assert "Picked by vendor/model" in history.output and "One." in history.output


def test_cli_llm_error_exits_2(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "")
    result = CliRunner().invoke(cli, ["run", "--selection-mode", "llm"])
    assert result.exit_code == 2
    assert "LLM_KEY_MISSING" in result.output


def test_cli_rejects_a_bad_model_id():
    with patch("main.generate_portfolio") as generate:
        result = CliRunner().invoke(cli, ["run", "--llm-model", "bad model"])
    assert result.exit_code == 2
    generate.assert_not_called()
