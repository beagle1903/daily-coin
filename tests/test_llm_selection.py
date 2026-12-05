import json
from unittest.mock import patch

import pytest

from llm_client import LLM_UNAVAILABLE, LLMError
from llm_selection import (
    build_shortlist,
    build_user_prompt,
    check_answer,
    choose_with_llm,
    parse_reply,
    validate_options,
)

SHORTLISTS = {"Stable": ["BTCUSDT", "ETHUSDT"], "Volatile": ["SOLUSDT", "XRPUSDT"]}
COUNTS = {"Stable": 1, "Volatile": 1}


def _answer(*ids, reason="Good."):
    return {"picks": [{"id": coin, "reason": reason} for coin in ids]}


def test_valid_answer_normalises_ids_and_cleans_reasons():
    answer = _answer(" btc usdt ", "SolUsdt", reason="a\x1b[31m\n" + "b" * 400)
    reasons, problems = check_answer(answer, SHORTLISTS, COUNTS)
    assert problems == []
    assert list(reasons) == ["BTCUSDT", "SOLUSDT"]
    assert len(reasons["BTCUSDT"]) == 300
    assert "\x1b" not in reasons["BTCUSDT"] and "\n" not in reasons["BTCUSDT"]


@pytest.mark.parametrize(
    ("answer", "expected"),
    [
        (None, "not a readable JSON"),
        ({"picks": "BTC"}, '"picks" list'),
        ({"picks": [1, 2]}, 'text "id"'),
        (_answer("BTCUSDT", "DOGEUSDT"), "not on the shortlist"),
        (_answer("BTCUSDT", "btcusdt"), "more than once"),
        (_answer("BTCUSDT"), "Expected exactly 2 picks, got 1"),
        (_answer("BTCUSDT", "ETHUSDT"), "from the Stable bucket, got 2"),
        (_answer("BTCUSDT", "SOLUSDT", reason="  "), "needs a reason"),
    ],
    ids=["unreadable", "no-list", "no-id", "unknown", "duplicate", "count", "bucket", "reason"],
)
def test_each_rule_is_checked(answer, expected):
    problems = check_answer(answer, SHORTLISTS, COUNTS)[1]
    assert any(expected in problem for problem in problems), problems


@pytest.mark.parametrize(
    "text",
    ['{"picks": []}', '```json\n{"picks": []}\n```', 'Here you go: {"picks": []} Enjoy.'],
    ids=["plain", "fenced", "prose"],
)
def test_parse_reply_is_lenient(text):
    assert parse_reply(text) == {"picks": []}


@pytest.mark.parametrize("text", ["", "no json here", "[1, 2]", "{broken"])
def test_parse_reply_rejects_unreadable_text(text):
    assert parse_reply(text) is None


def _choose(*replies):
    with patch("llm_selection.chat_completion", side_effect=list(replies)) as chat:
        return choose_with_llm("m", "prompt", SHORTLISTS, COUNTS), chat


def test_retry_sends_the_reply_and_the_problems():
    good = json.dumps(_answer("ETHUSDT", "XRPUSDT"))
    (reasons, attempts), chat = _choose("nonsense", good)

    assert attempts == 2 and set(reasons) == {"ETHUSDT", "XRPUSDT"}
    messages = chat.call_args_list[1].args[1]
    assert messages[2] == {"role": "assistant", "content": "nonsense"}
    assert "- The reply was not a readable JSON object." in messages[3]["content"]


def test_fails_closed_after_two_attempts():
    with patch("llm_selection.chat_completion", return_value="") as chat, \
         pytest.raises(LLMError) as error:
        choose_with_llm("m", "prompt", SHORTLISTS, COUNTS)
    assert error.value.code == "LLM_INVALID_RESPONSE"
    assert chat.call_count == 2


def test_transport_errors_are_not_retried():
    failure = LLMError(LLM_UNAVAILABLE, "down")
    with patch("llm_selection.chat_completion", side_effect=failure) as chat, \
         pytest.raises(LLMError):
        choose_with_llm("m", "prompt", SHORTLISTS, COUNTS)
    assert chat.call_count == 1


def test_shortlist_is_top_priced_candidates_plus_quant_picks():
    coins = ["A", "B", "C", "D", "E", "F"]
    scores = dict(zip(coins, [6, 5, 4, 3, 2, 1], strict=True))
    prices = {coin: 1.0 for coin in coins}
    prices["B"] = 0.0

    assert build_shortlist(coins, ["F"], prices, scores) == ["A", "C", "D", "F"]
    assert build_shortlist(coins, [], prices, scores) == []


def test_prompt_sends_non_finite_numbers_as_null():
    breakdown = {
        "base": 10.0, "history_adjustment": 0.0, "news_adjustment": 0.0, "rsi_adjustment": 0.0,
        "macd_adjustment": 0.0, "news_headline": None, "news_sentiment": None,
        "rsi": float("nan"), "macd": float("inf"), "signal": 0.0, "score": 10.0,
    }
    prompt = build_user_prompt(
        {"Stable": ["BTCUSDT"]}, {"Stable": 1}, {"BTCUSDT": breakdown},
        {"BTCUSDT": {"variance": 0.01}}, {"BTCUSDT": 1.0}, {"stable_count": 1},
    )
    data = json.loads(prompt)
    assert data["required_picks_per_bucket"] == {"Stable": 1}
    assert data["shortlist"][0]["rsi"] is None and data["shortlist"][0]["macd"] is None


@pytest.mark.parametrize(
    "options",
    [("ai", "openrouter", None), ("llm", "other", None), ("llm", "openrouter", ""),
     ("llm", "openrouter", "a b"), ("llm", "openrouter", "x" * 121),
     ("llm", "openrouter", "model\n")],
)
def test_validate_options_rejects(options):
    with pytest.raises(ValueError):
        validate_options(*options)


def test_validate_options_accepts_model_ids():
    validate_options("llm", "openrouter", "vendor/model-1.5:free@x")
