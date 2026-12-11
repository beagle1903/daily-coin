"""
User-adjustable settings shared by the CLI (main.py) and the API (server.py).

They are stored in settings.json in the working directory. The file is not in
version control: it is created on the first save, and until then (or for any value
that is missing or out of range) the defaults from constants.py apply.
"""
import json
import logging
import os
import re

from filelock import FileLock
from pydantic import BaseModel, Field, ValidationError, ValidationInfo, field_validator

from constants import (
    CONSTRAINT_SYMBOL_PATTERN,
    CONSTRAINT_SYMBOLS_MAX,
    DEFAULT_HOLD_WINNERS,
    DEFAULT_MAX_PER_THEME,
    DEFAULT_STABLE_COUNT,
    DEFAULT_VARIANCE_PERCENTILE,
    DEFAULT_VOLATILE_COUNT,
    PORTFOLIO_COUNT_MAX,
    QUOTE_ASSET,
)

SETTINGS_FILE = "settings.json"


def normalize_symbols(symbols) -> list[str]:
    """
    Base tickers in upper case, without a trailing quote asset ("btcusdt" -> "BTC"),
    duplicates dropped, order kept. Items may also be comma-separated.

    :raises ValueError: for a malformed ticker or a list longer than CONSTRAINT_SYMBOLS_MAX.
    """
    if isinstance(symbols, str):
        symbols = [symbols]
    if not isinstance(symbols, (list, tuple)):
        raise ValueError("must be a list of coin tickers")
    result: list[str] = []
    for item in symbols:
        for part in str(item).split(","):
            symbol = part.strip().upper()
            if not symbol:
                continue
            if symbol.endswith(QUOTE_ASSET) and len(symbol) > len(QUOTE_ASSET):
                symbol = symbol[:-len(QUOTE_ASSET)]
            if not re.fullmatch(CONSTRAINT_SYMBOL_PATTERN, symbol):
                raise ValueError(f"{symbol[:30]!r} is not a coin ticker (letters and digits only)")
            if symbol not in result:
                result.append(symbol)
    if len(result) > CONSTRAINT_SYMBOLS_MAX:
        raise ValueError(f"at most {CONSTRAINT_SYMBOLS_MAX} coins")
    return result


class SettingsModel(BaseModel):
    stable_count: int = Field(default=DEFAULT_STABLE_COUNT, gt=0, le=PORTFOLIO_COUNT_MAX)
    volatile_count: int = Field(default=DEFAULT_VOLATILE_COUNT, gt=0, le=PORTFOLIO_COUNT_MAX)
    # Share of the universe (lowest variance first) that forms the stable bucket
    variance_percentile: float = Field(default=DEFAULT_VARIANCE_PERCENTILE, gt=0, lt=100)
    # Constraints (#21): base tickers never picked / always picked, and the most
    # picks one theme may have per bucket (0 = no cap)
    exclude_symbols: list[str] = Field(default_factory=list)
    include_symbols: list[str] = Field(default_factory=list)
    max_per_theme: int = Field(default=DEFAULT_MAX_PER_THEME, ge=0, le=PORTFOLIO_COUNT_MAX)
    # Hold winners (#22): keep the last portfolio's gainers, replace only the rest
    hold_winners: bool = DEFAULT_HOLD_WINNERS

    @field_validator("exclude_symbols", "include_symbols", mode="before")
    @classmethod
    def _normalize(cls, value):
        return None if value is None else normalize_symbols(value)

    @field_validator("include_symbols")
    @classmethod
    def _not_excluded(cls, value: list[str], info: ValidationInfo) -> list[str]:
        overlap = [symbol for symbol in value if symbol in info.data.get("exclude_symbols", [])]
        if overlap:
            raise ValueError(f"cannot both exclude and always include: {', '.join(overlap)}")
        return value


class SettingsUpdate(BaseModel):
    """A partial update: fields that are left out keep their stored value."""
    stable_count: int | None = Field(default=None, gt=0, le=PORTFOLIO_COUNT_MAX)
    volatile_count: int | None = Field(default=None, gt=0, le=PORTFOLIO_COUNT_MAX)
    variance_percentile: float | None = Field(default=None, gt=0, lt=100)
    # An empty list clears a list; 0 turns the theme cap off
    exclude_symbols: list[str] | None = None
    include_symbols: list[str] | None = None
    max_per_theme: int | None = Field(default=None, ge=0, le=PORTFOLIO_COUNT_MAX)
    hold_winners: bool | None = None

    @field_validator("exclude_symbols", "include_symbols", mode="before")
    @classmethod
    def _normalize(cls, value):
        return None if value is None else normalize_symbols(value)


def _lock() -> FileLock:
    return FileLock(f"{SETTINGS_FILE}.lock")


def _read() -> SettingsModel:
    """Read the file without locking. Unusable values fall back to their defaults."""
    if not os.path.exists(SETTINGS_FILE):
        return SettingsModel()
    try:
        with open(SETTINGS_FILE, "r") as f:
            data = json.load(f)
    except (OSError, json.JSONDecodeError) as e:
        logging.warning("Could not read %s (%s); using default settings", SETTINGS_FILE, e)
        return SettingsModel()
    if not isinstance(data, dict):
        logging.warning("%s does not contain an object; using default settings", SETTINGS_FILE)
        return SettingsModel()
    try:
        return SettingsModel(**data)
    except ValidationError as e:
        invalid = {error["loc"][0] for error in e.errors() if error["loc"]}
        logging.warning(
            "Ignoring invalid value(s) in %s for: %s", SETTINGS_FILE, ", ".join(sorted(map(str, invalid)))
        )
        return SettingsModel(**{key: value for key, value in data.items() if key not in invalid})


def _write(settings: SettingsModel) -> None:
    temp_path = f"{SETTINGS_FILE}.tmp"
    with open(temp_path, "w") as f:
        json.dump(settings.model_dump(), f, indent=2)
    os.replace(temp_path, SETTINGS_FILE)


def load_settings() -> SettingsModel:
    with _lock():
        return _read()


def update_settings(update: SettingsUpdate) -> SettingsModel:
    """Apply a partial update on top of the stored settings and persist the result."""
    changes = update.model_dump(exclude_none=True)
    with _lock():
        merged = SettingsModel(**{**_read().model_dump(), **changes})
        _write(merged)
    return merged
