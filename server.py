import asyncio
import hmac
from typing import Literal

from fastapi import Depends, FastAPI, HTTPException, Query, Request, Security, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from fastapi.security import APIKeyHeader
from pydantic import ValidationError
from slowapi import Limiter, _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from slowapi.middleware import SlowAPIASGIMiddleware
from slowapi.util import get_remote_address

from config import get_daily_coin_api_key
from constants import (
    LLM_MODEL_MAX_LENGTH,
    LLM_MODEL_PATTERN,
    PORTFOLIO_COUNT_MAX,
    PORTFOLIO_GENERATE_RATE_LIMIT,
)
from history import load_history
from llm_client import LLM_KEY_MISSING, LLMError
from logic import ConstraintError
from portfolio_service import generate_portfolio as run_portfolio_generation
from schemas import GenerateResponse, HistoryRecord
from settings import SettingsModel, SettingsUpdate, load_settings
from settings import update_settings as apply_settings_update

app = FastAPI(title="Daily Coin API", description="API server for the Daily Coin portfolio selection and tracking system")
limiter = Limiter(key_func=get_remote_address, storage_uri="memory://")
app.state.limiter = limiter
app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)
app.add_middleware(SlowAPIASGIMiddleware)

# Enable CORS for frontend development. Auth is the X-API-Key header, not cookies,
# so credentials are not allowed.
app.add_middleware(
    CORSMiddleware,
    allow_origins=["http://localhost:5173", "http://127.0.0.1:5173"],
    allow_methods=["GET", "POST"],
    allow_headers=["Authorization", "Content-Type", "Accept", "X-API-Key"],
)

@app.exception_handler(LLMError)
async def llm_error_handler(request: Request, error: LLMError) -> JSONResponse:
    code = (
        status.HTTP_503_SERVICE_UNAVAILABLE
        if error.code == LLM_KEY_MISSING
        else status.HTTP_502_BAD_GATEWAY
    )
    return JSONResponse(status_code=code, content={"detail": error.message, "code": error.code})


@app.exception_handler(ConstraintError)
async def constraint_error_handler(request: Request, error: ConstraintError) -> JSONResponse:
    """The saved constraints cannot be met this run (for example too many exclusions)."""
    return JSONResponse(
        status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, content={"detail": str(error)}
    )


api_key_header = APIKeyHeader(name="X-API-Key", auto_error=False)


async def require_api_key(api_key: str | None = Security(api_key_header)) -> None:
    expected = get_daily_coin_api_key()
    if not expected or not api_key or not hmac.compare_digest(api_key, expected):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
        )

@app.get("/api/settings", response_model=SettingsModel, dependencies=[Depends(require_api_key)])
async def get_settings():
    """
    Returns current persistent settings.
    """
    return await asyncio.to_thread(load_settings)

@app.post("/api/settings", response_model=SettingsModel, dependencies=[Depends(require_api_key)])
async def update_settings(update: SettingsUpdate):
    """
    Updates and persists settings. Only the fields that are sent change; the rest
    keep their stored value. Returns the full settings after the update.
    """
    try:
        return await asyncio.to_thread(apply_settings_update, update)
    except ValidationError as e:
        # The update is valid alone but not with the stored values (a coin both
        # excluded and always included)
        detail = "; ".join(
            f"{'.'.join(map(str, err['loc']))}: {err['msg'].removeprefix('Value error, ')}"
            for err in e.errors()
        )
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=detail) from None

@app.get("/api/history", response_model=list[HistoryRecord], dependencies=[Depends(require_api_key)])
async def get_portfolio_history():
    """
    Returns the complete list of past portfolios and their evaluation results.
    """
    return await asyncio.to_thread(load_history)

@app.post(
    "/api/portfolio/generate",
    response_model=GenerateResponse,
    responses={
        422: {"description": "Invalid query, or the saved constraints cannot be met this run"},
        502: {"description": "Binance or the LLM failed; `detail` says what (LLM adds `code`)"},
        503: {"description": "LLM selection was asked for but no provider key is configured"},
    },
    dependencies=[Depends(require_api_key)],
)
@limiter.limit(PORTFOLIO_GENERATE_RATE_LIMIT)
async def generate_portfolio(
    request: Request,
    stable: int | None = Query(
        default=None, gt=0, le=PORTFOLIO_COUNT_MAX, description="Number of stable coins to pick"
    ),
    volatile: int | None = Query(
        default=None, gt=0, le=PORTFOLIO_COUNT_MAX, description="Number of volatile coins to pick"
    ),
    selection_mode: Literal["quant", "llm"] = Query(
        default="quant", description="Who picks the coins"
    ),
    llm_provider: Literal["openrouter"] = Query(default="openrouter"),
    llm_model: str | None = Query(
        default=None, min_length=1, max_length=LLM_MODEL_MAX_LENGTH, pattern=LLM_MODEL_PATTERN,
        description="Model id that overrides the default (LLM mode only)",
    ),
):
    """
    Evaluates past portfolios, fetches latest news/sentiment, calculates heuristic scores,
    and returns a newly recommended portfolio.

    POST because it has side effects: it evaluates pending records and appends a new
    one to history. The latest saved portfolio can be read from GET /api/history.
    """
    # 0. Resolve parameters with persistent settings fallback
    persistent_settings = await asyncio.to_thread(load_settings)
    stable_val = stable if stable is not None else persistent_settings.stable_count
    volatile_val = volatile if volatile is not None else persistent_settings.volatile_count

    # Delegate to the shared portfolio service
    result = await run_portfolio_generation(
        stable_count=stable_val, 
        volatile_count=volatile_val,
        variance_percentile=persistent_settings.variance_percentile,
        selection_mode=selection_mode,
        llm_provider=llm_provider,
        llm_model=llm_model,
        exclude_symbols=persistent_settings.exclude_symbols,
        include_symbols=persistent_settings.include_symbols,
        max_per_theme=persistent_settings.max_per_theme,
        hold_winners=persistent_settings.hold_winners,
    )

    if "error" in result:
        # The pipeline could not get usable market data from Binance
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=result["error"])

    # Return only the API-relevant fields (strip internal data like 'scores', 'prices')
    response = {
        "evaluation_results": result.get("evaluation_results", []),
        "held_evaluations": result.get("held_evaluations", 0),
        "news": result.get("news", []),
        "sentiment_impacts": result.get("sentiment_impacts", []),
        "portfolio": result.get("portfolio", []),
        "mock": result.get("mock", False),
    }
    for key in ("selection", "held_winners"):
        if key in result:
            response[key] = result[key]
    return response
