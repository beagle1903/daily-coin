"""Minimal OpenRouter chat client for the LLM selection mode (standard library only)."""
import http.client
import json
import time
import urllib.error
import urllib.request

from config import get_openrouter_api_key
from constants import (
    LLM_HTTP_RETRY_DELAY_SECONDS,
    LLM_MAX_RESPONSE_BYTES,
    LLM_TEMPERATURE,
    LLM_TIMEOUT_SECONDS,
    OPENROUTER_APP_TITLE,
    OPENROUTER_URL,
)

LLM_KEY_MISSING = "LLM_KEY_MISSING"
LLM_UNAVAILABLE = "LLM_UNAVAILABLE"
LLM_INVALID_RESPONSE = "LLM_INVALID_RESPONSE"


class LLMError(Exception):
    """A failed LLM selection. ``code`` is one of the LLM_* constants above."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    # urllib would resend the Authorization header to the redirect target
    def redirect_request(self, *args, **kwargs):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


def require_api_key() -> str:
    key = get_openrouter_api_key()
    if not key:
        raise LLMError(
            LLM_KEY_MISSING,
            "LLM selection needs OPENROUTER_API_KEY. Add it to .env, or use the quant mode.",
        )
    return key


def _send(request: urllib.request.Request) -> bytes:
    """One POST, repeated once on 429 or 5xx."""
    attempt = 0
    while True:
        attempt += 1
        try:
            with _opener.open(request, timeout=LLM_TIMEOUT_SECONDS) as response:
                return response.read(LLM_MAX_RESPONSE_BYTES + 1)
        except urllib.error.HTTPError as e:
            if attempt == 1 and (e.code == 429 or e.code >= 500):
                time.sleep(LLM_HTTP_RETRY_DELAY_SECONDS)
                continue
            raise LLMError(LLM_UNAVAILABLE, f"OpenRouter returned HTTP {e.code}.") from None
        except (OSError, http.client.HTTPException, ValueError) as e:
            # Only the type: a ValueError about a bad header would echo the API key
            raise LLMError(
                LLM_UNAVAILABLE, f"Could not reach OpenRouter ({type(e).__name__})."
            ) from None


def chat_completion(model: str, messages: list[dict], schema: dict) -> str:
    """
    Send one chat request and return the reply text ("" if the model sent none).

    :raises LLMError: missing key, transport failure or an unusable response envelope.
    """
    key = require_api_key()
    body = {
        "model": model,
        "messages": messages,
        "temperature": LLM_TEMPERATURE,
        "response_format": {
            "type": "json_schema",
            "json_schema": {"name": "portfolio_selection", "strict": True, "schema": schema},
        },
    }
    request = urllib.request.Request(
        OPENROUTER_URL,
        data=json.dumps(body, allow_nan=False).encode("utf-8"),
        headers={
            "Authorization": f"Bearer {key}",
            "Content-Type": "application/json",
            "X-Title": OPENROUTER_APP_TITLE,
        },
        method="POST",
    )
    raw = _send(request)
    if len(raw) > LLM_MAX_RESPONSE_BYTES:
        raise LLMError(LLM_INVALID_RESPONSE, "The OpenRouter response was too large.")
    try:
        data = json.loads(raw)
    except (ValueError, RecursionError):
        raise LLMError(LLM_INVALID_RESPONSE, "OpenRouter did not return JSON.") from None
    try:
        content = data["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError):
        # OpenRouter can report an upstream failure in a 200 body without choices
        raise LLMError(LLM_UNAVAILABLE, "OpenRouter returned no choices.") from None
    return content if isinstance(content, str) else ""
