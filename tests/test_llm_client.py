import io
import json
import urllib.error
from unittest.mock import patch

import pytest

import llm_client
from constants import LLM_MAX_RESPONSE_BYTES, OPENROUTER_URL
from llm_client import LLMError, chat_completion

MESSAGES = [{"role": "system", "content": "s"}, {"role": "user", "content": "u"}]


@pytest.fixture(autouse=True)
def api_key(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "test-key")
    monkeypatch.setattr(llm_client.time, "sleep", lambda seconds: None)


def _envelope(content):
    return io.BytesIO(json.dumps({"choices": [{"message": {"content": content}}]}).encode())


def _http_error(code):
    return urllib.error.HTTPError(OPENROUTER_URL, code, "error", {}, None)


def _call(*responses):
    with patch.object(llm_client._opener, "open", side_effect=list(responses)) as opened:
        return chat_completion("vendor/model:free", MESSAGES, {"type": "object"}), opened


def test_request_body_and_headers():
    reply, opened = _call(_envelope("hello"))

    assert reply == "hello"
    request = opened.call_args.args[0]
    assert request.full_url == OPENROUTER_URL and request.full_url.startswith("https://")
    assert request.get_method() == "POST"
    assert request.get_header("Authorization") == "Bearer test-key"
    assert request.get_header("X-title") == "Daily Coin"
    assert opened.call_args.kwargs["timeout"] == 120
    body = json.loads(request.data)
    assert body["model"] == "vendor/model:free"
    assert body["messages"] == MESSAGES
    assert body["temperature"] == 0.2
    assert body["response_format"] == {
        "type": "json_schema",
        "json_schema": {
            "name": "portfolio_selection", "strict": True, "schema": {"type": "object"}
        },
    }


def test_missing_key_raises_before_any_request(monkeypatch):
    monkeypatch.setenv("OPENROUTER_API_KEY", "  ")
    with patch.object(llm_client._opener, "open") as opened, pytest.raises(LLMError) as error:
        chat_completion("m", MESSAGES, {})
    assert error.value.code == "LLM_KEY_MISSING"
    opened.assert_not_called()


def test_null_content_is_an_empty_reply():
    assert _call(_envelope(None))[0] == ""


@pytest.mark.parametrize(
    ("body", "code"),
    [
        (b"<html>", "LLM_INVALID_RESPONSE"),
        (b'{"choices": []}', "LLM_UNAVAILABLE"),
        (b'{"error": {"message": "upstream"}}', "LLM_UNAVAILABLE"),
        (b"x" * (LLM_MAX_RESPONSE_BYTES + 1), "LLM_INVALID_RESPONSE"),
    ],
    ids=["non-json", "empty-choices", "no-choices", "oversized"],
)
def test_bad_responses(body, code):
    with pytest.raises(LLMError) as error:
        _call(io.BytesIO(body))
    assert error.value.code == code


@pytest.mark.parametrize(
    "failure",
    [_http_error(401), urllib.error.URLError("down"), TimeoutError(), ValueError("Bearer test-key")],
    ids=["http", "url", "timeout", "bad-header"],
)
def test_transport_failures_are_unavailable_and_not_retried(failure):
    with patch.object(llm_client._opener, "open", side_effect=failure) as opened, \
         pytest.raises(LLMError) as error:
        chat_completion("m", MESSAGES, {})
    assert error.value.code == "LLM_UNAVAILABLE"
    assert "test-key" not in error.value.message
    assert opened.call_count == 1


@pytest.mark.parametrize("status", [429, 503])
def test_retries_once_on_rate_limit_and_server_errors(status):
    reply, opened = _call(_http_error(status), _envelope("ok"))
    assert reply == "ok" and opened.call_count == 2

    with pytest.raises(LLMError) as error:
        _call(_http_error(status), _http_error(status))
    assert error.value.code == "LLM_UNAVAILABLE"


def test_redirects_are_not_followed():
    assert llm_client._NoRedirect().redirect_request(None, None, 302, "", {}, "http://x") is None
