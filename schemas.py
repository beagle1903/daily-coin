"""Pydantic response models for the API, so the OpenAPI schema describes the payloads."""

from pydantic import BaseModel, ConfigDict, Field


def _optional():
    """A field only some runs have (LLM or hold-winners); left out otherwise, so other
    payloads are unchanged."""
    return Field(default=None, exclude_if=lambda value: value is None)


class Selection(BaseModel):
    """How an LLM run chose its coins."""

    mode: str
    provider: str
    model: str
    attempts: int
    shortlist_size: int
    replaced: list[str]
    added: list[str]
    reasons: dict[str, str]


class Explanation(BaseModel):
    """Why a coin was picked: score breakdown plus its rank inside its bucket."""

    model_config = ConfigDict(extra="allow")

    summary: str
    base: float
    history_adjustment: float
    news_adjustment: float
    news_headline: str | None = None
    news_sentiment: str | None = None
    rsi: float
    rsi_adjustment: float
    macd: float
    signal: float
    macd_adjustment: float
    score: float
    bucket_size: int
    bucket_rank: int
    bucket_avg_score: float


class Pick(BaseModel):
    coin: str
    display_name: str
    type: str
    theme: str | None = None
    price: float
    score: float
    rsi: float
    variance: float
    explanation: Explanation | None = None
    reason: str | None = _optional()
    # Hold-winners mode: the gain in the last portfolio that kept this coin
    held_return: float | None = _optional()


class NewsItem(BaseModel):
    title: str
    link: str
    source: str
    timestamp: float


class SentimentImpact(BaseModel):
    coin: str
    headline: str
    polarity: float
    adjustment: float
    sentiment: str


class EvaluationResult(BaseModel):
    """
    One evaluated portfolio. ``portfolio_return`` is the equal-weight average;
    ``btc_return`` is holding BTC over the same interval, None when a BTC price
    was missing.
    """

    timestamp: float
    performance: dict[str, float]
    portfolio_return: float | None = None
    btc_return: float | None = None


class HistoryRecord(BaseModel):
    """One saved portfolio. Older records have no ``picks`` or ``performance``."""

    model_config = ConfigDict(extra="allow")

    timestamp: float
    portfolio: list[str]
    entry_prices: dict[str, float] = {}
    evaluated: bool = False
    performance: dict[str, float] | None = None
    portfolio_return: float | None = None
    btc_return: float | None = None
    picks: list[Pick] | None = None
    selection: Selection | None = _optional()


class GenerateResponse(BaseModel):
    evaluation_results: list[EvaluationResult]
    held_evaluations: int
    news: list[NewsItem]
    sentiment_impacts: list[SentimentImpact]
    portfolio: list[Pick]
    mock: bool
    selection: Selection | None = _optional()
    # Hold-winners mode only: coins kept from the last portfolio (may be empty)
    held_winners: list[str] | None = _optional()
