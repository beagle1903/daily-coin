import asyncio
import json
import logging
import os
import random
import time as _time

import numpy as np
from binance import AsyncClient
from binance.client import Client

from config import BINANCE_API_KEY, BINANCE_API_SECRET
from constants import (
    BINANCE_REQUEST_TIMEOUT_SECONDS,
    KLINE_FAILURE_BREAKER_RATIO,
    KLINE_INTERVAL,
    KLINE_LIMIT,
    LEARNING_KLINE_INTERVAL,
    MACD_FAST,
    MACD_SIGNAL,
    MACD_SLOW,
    MARKET_DATA_CACHE_TTL,
    MOCK_CIRCUIT_BREAKER_SECONDS,
    RSI_NEUTRAL,
    RSI_PERIOD,
    SCORE_KLINE_INTERVAL,
    SEMAPHORE_LIMIT,
    STABLECOIN_EXCLUDED_BASES,
    SYMBOLS_CACHE_TTL,
    TRADEABLE_UNIVERSE_SIZE,
    VARIANCE_WINDOW_CANDLES,
)

_client = None
MOCK_DATA_UNTIL = 0
HOURLY_PAGE_CANDLES = 1000  # the most klines Binance returns per request

def _is_mock_mode_active():
    if os.environ.get("OFFLINE_MOCK", "").lower() in ("true", "1"):
        return True
    return _time.time() < MOCK_DATA_UNTIL

def _activate_circuit_breaker(err_msg):
    global MOCK_DATA_UNTIL
    logging.warning(f"{err_msg}. Activating Offline Mock Mode for {MOCK_CIRCUIT_BREAKER_SECONDS} seconds.")
    MOCK_DATA_UNTIL = _time.time() + MOCK_CIRCUIT_BREAKER_SECONDS

# Mock data is only a display fallback. It must never be cached (it would outlive
# the circuit breaker) or reach history; callers detect it via mock_serve_count().
_mock_serve_count = 0

def mock_serve_count():
    """How many times mock data has been returned in place of Binance data."""
    return _mock_serve_count

def _note_mock_served():
    global _mock_serve_count
    _mock_serve_count += 1

# --- TTL Cache ---
_cache = {}

def _cache_get(key, ttl_seconds):
    """Return cached value if key exists and hasn't expired, else None."""
    entry = _cache.get(key)
    if entry is not None:
        value, ts = entry
        if _time.time() - ts < ttl_seconds:
            return value
    return None

def _cache_set(key, value):
    """Store a value in the cache with the current timestamp."""
    _cache[key] = (value, _time.time())

def get_sync_client():
    global _client
    if _is_mock_mode_active():
        return None
    if _client is not None:
        return _client
    try:
        # Set a short timeout for the initial ping to avoid long hangs
        _client = Client(BINANCE_API_KEY, BINANCE_API_SECRET, requests_params={'timeout': BINANCE_REQUEST_TIMEOUT_SECONDS})
        return _client
    except Exception as e:
        _activate_circuit_breaker(f"Binance API connection failed ({type(e).__name__}: {e})")
        return None

def load_midas_allowlist():
    try:
        path = os.path.join(os.path.dirname(__file__), 'midas_coins.json')
        if os.path.exists(path):
            with open(path, 'r', encoding='utf-8') as f:
                return set(json.load(f))
    except Exception:
        pass
    return None

def _get_mock_tradeable_symbols(allowlist, limit):
    mock_symbols = [
        "BTCUSDT", "ETHUSDT", "BNBUSDT", "SOLUSDT", "ADAUSDT", 
        "XRPUSDT", "DOTUSDT", "LTCUSDT", "DOGEUSDT", "AVAXUSDT", 
        "LINKUSDT", "SHIBUSDT", "UNIUSDT", "ATOMUSDT", "SUIUSDT", 
        "PEPEUSDT", "WIFUSDT", "FLOKIUSDT", "BONKUSDT", "HYPEUSDT"
    ]
    if allowlist is not None:
        mock_symbols = [s for s in mock_symbols if s[:-4] in allowlist]
    return mock_symbols[:limit]

def get_tradeable_symbols(limit=TRADEABLE_UNIVERSE_SIZE):
    cache_key = f"tradeable_symbols_{limit}"
    cached = _cache_get(cache_key, SYMBOLS_CACHE_TTL)
    if cached is not None:
        return cached

    allowlist = load_midas_allowlist()
    
    if not _is_mock_mode_active():
        client = get_sync_client()
        if client is not None:
            try:
                # Suspended pairs keep their last price and volume in the ticker (#96)
                tickers = client.get_ticker(symbolStatus="TRADING")
                usdt_pairs = [
                    t for t in tickers 
                    if t['symbol'].endswith('USDT') and t['symbol'][:-4] not in STABLECOIN_EXCLUDED_BASES
                    and (allowlist is None or t['symbol'][:-4] in allowlist)
                ]
                usdt_pairs.sort(key=lambda x: float(x['quoteVolume']), reverse=True)
                result = [t['symbol'] for t in usdt_pairs[:limit]]
                _cache_set(cache_key, result)
                return result
            except Exception as e:
                _activate_circuit_breaker(f"Binance API get_ticker failed ({type(e).__name__}: {e})")
                
    _note_mock_served()
    return _get_mock_tradeable_symbols(allowlist, limit)

def _get_mock_prices(symbols):
    mock_prices = {
        "BTCUSDT": 95230.15, "ETHUSDT": 3120.45, "BNBUSDT": 652.80, "SOLUSDT": 188.90,
        "ADAUSDT": 0.68, "XRPUSDT": 1.78, "DOTUSDT": 6.42, "LTCUSDT": 89.60,
        "DOGEUSDT": 0.34, "AVAXUSDT": 31.85, "LINKUSDT": 17.95, "SHIBUSDT": 0.0000245,
        "UNIUSDT": 11.25, "ATOMUSDT": 8.12, "SUIUSDT": 3.05, "PEPEUSDT": 0.0000142,
        "WIFUSDT": 3.15, "FLOKIUSDT": 0.000175, "BONKUSDT": 0.0000272, "HYPEUSDT": 14.85
    }
    return {s: mock_prices.get(s, random.uniform(1.0, 50.0)) for s in symbols}

def get_current_prices(symbols):
    if not _is_mock_mode_active():
        client = get_sync_client()
        if client is not None:
            try:
                res = client.get_symbol_ticker(symbols=json.dumps(symbols, separators=(',', ':')))
                if isinstance(res, list):
                    return {item['symbol']: float(item['price']) for item in res}
                elif isinstance(res, dict):
                    return {res['symbol']: float(res['price'])}
                return {}
            except Exception as e:
                logging.warning(
                    "Binance batch get_symbol_ticker failed (%s: %s); using per-symbol fallback",
                    type(e).__name__,
                    e,
                )
                try:
                    # Targeted fallback instead of get_all_tickers()
                    prices = {}
                    for s in symbols:
                        res = client.get_symbol_ticker(symbol=s)
                        prices[s] = float(res['price'])
                    return prices
                except Exception as e2:
                    _activate_circuit_breaker(f"Binance API get_current_prices targeted fallback failed ({type(e2).__name__}: {e2})")

    _note_mock_served()
    return _get_mock_prices(symbols)

def get_daily_closes(symbol, start_ms, end_ms):
    """
    Close of each daily candle (keyed by its UTC open time in ms) from ``start_ms``
    to ``end_ms``, for the 7-day score (#86). None when Binance is unavailable or
    the request fails; the candle of the current day is not closed and is left out.
    """
    client = get_sync_client()
    if client is None:
        return None
    try:
        klines = client.get_klines(
            symbol=symbol, interval=SCORE_KLINE_INTERVAL,
            startTime=int(start_ms), endTime=int(end_ms), limit=1000,
        )
    except Exception as e:
        logging.warning("Binance daily klines failed for %s (%s: %s)", symbol, type(e).__name__, e)
        return None
    now_ms = _time.time() * 1000
    return {int(k[0]): float(k[4]) for k in klines if int(k[6]) < now_ms}

def calculate_rsi(closes, period=RSI_PERIOD):
    if len(closes) < period + 1:
        return RSI_NEUTRAL
    arr = np.array(closes)
    diffs = np.diff(arr)
    gains = np.where(diffs > 0, diffs, 0.0)
    losses = np.where(diffs < 0, -diffs, 0.0)

    avg_gain = np.mean(gains[:period])
    avg_loss = np.mean(losses[:period])
    
    for i in range(period, len(diffs)):
        avg_gain = (avg_gain * (period - 1) + gains[i]) / period
        avg_loss = (avg_loss * (period - 1) + losses[i]) / period
        
    if avg_loss == 0:
        return 100.0
    rs = avg_gain / avg_loss
    return 100.0 - (100.0 / (1.0 + rs))

def calculate_macd(closes):
    if len(closes) < MACD_SLOW + MACD_SIGNAL:
        return 0.0, 0.0
    
    arr = np.array(closes)
    
    def ema(data, p):
        alpha = 2 / (p + 1)
        res = np.empty_like(data)
        res[0] = data[0]
        for i in range(1, len(data)):
            res[i] = data[i] * alpha + res[i-1] * (1 - alpha)
        return res
        
    ema_fast = ema(arr, MACD_FAST)
    ema_slow = ema(arr, MACD_SLOW)
    macd_series = ema_fast - ema_slow
    
    valid_macd = macd_series[MACD_SLOW-1:]
    if len(valid_macd) < MACD_SIGNAL:
        return 0.0, 0.0
        
    signal_series = ema(valid_macd, MACD_SIGNAL)
    return float(macd_series[-1]), float(signal_series[-1])

async def _connect(max_retries):
    """An async client. Opening one pings Binance, so a dropped connection is retried (#124)."""
    for attempt in range(max_retries):
        try:
            return await AsyncClient.create(api_key=BINANCE_API_KEY, api_secret=BINANCE_API_SECRET)
        except Exception:
            if attempt == max_retries - 1:
                raise
            await asyncio.sleep(1)

async def _get_klines(client, sem, symbol, max_retries, **params):
    """Klines of one symbol, or None when every attempt failed (logged)."""
    for attempt in range(max_retries):
        try:
            async with sem:
                return await asyncio.wait_for(
                    client.get_klines(symbol=symbol, **params),
                    timeout=BINANCE_REQUEST_TIMEOUT_SECONDS,
                )
        except Exception as e:
            if attempt == max_retries - 1:
                # One symbol failing is not an outage: log it and leave the circuit
                # breaker alone. Callers handle broad failure.
                logging.warning(
                    "Binance kline fetch failed for %s after %d attempts (%s: %s); "
                    "leaving it out of this run",
                    symbol, max_retries, type(e).__name__, e,
                )
                return None
            await asyncio.sleep(1)

async def get_hourly_closes(ranges, max_retries=3):
    """
    Closes of the hourly candles for the learning interval (#108).

    :param ranges: {symbol: (start_ms, end_ms)}, both hourly candle open times.
    :return: {symbol: {open time in ms: close}}. The value is None when Binance is
             unavailable or the symbol's request failed. The candle of the current
             hour is not closed and is left out.
    """
    failed = dict.fromkeys(ranges)
    if not ranges or _is_mock_mode_active():
        return failed
    page_ms = HOURLY_PAGE_CANDLES * 3600 * 1000
    client = None
    try:
        client = await _connect(max_retries)
        sem = asyncio.Semaphore(SEMAPHORE_LIMIT)

        async def fetch(symbol, start_ms, end_ms):
            closes = {}
            for start in range(int(start_ms), int(end_ms) + 1, page_ms):
                klines = await _get_klines(
                    client, sem, symbol, max_retries, interval=LEARNING_KLINE_INTERVAL,
                    startTime=start, endTime=min(start + page_ms - 1, int(end_ms)),
                    limit=HOURLY_PAGE_CANDLES,
                )
                if klines is None:
                    return symbol, None
                now_ms = _time.time() * 1000
                closes.update({int(k[0]): float(k[4]) for k in klines if int(k[6]) < now_ms})
            return symbol, closes

        return dict(await asyncio.gather(*(fetch(s, *r) for s, r in ranges.items())))
    except Exception as e:
        logging.warning("Binance hourly klines failed (%s: %s)", type(e).__name__, e)
        return failed
    finally:
        if client:
            await client.close_connection()

async def fetch_all_market_data(symbols, max_retries=3):
    cache_key = f"market_data_{hash(tuple(sorted(symbols)))}"
    cached = _cache_get(cache_key, MARKET_DATA_CACHE_TTL)
    if cached is not None:
        return cached

    def get_mock_data():
        return {
            s: {"rsi": random.uniform(30.0, 70.0), "variance": random.uniform(0.01, 0.15), "macd": 0.0, "signal": 0.0}
            for s in symbols
        }

    if not _is_mock_mode_active():
        client = None
        try:
            client = await _connect(max_retries)
            sem = asyncio.Semaphore(SEMAPHORE_LIMIT)

            async def fetch_with_semaphore(symbol):
                return symbol, await _get_klines(
                    client, sem, symbol, max_retries, interval=KLINE_INTERVAL, limit=KLINE_LIMIT
                )

            tasks = [fetch_with_semaphore(s) for s in symbols]
            results = await asyncio.gather(*tasks)
            
            data_map = {}
            for symbol, klines in results:
                closes = [float(k[4]) for k in klines] if klines else []
                if len(closes) < 2:
                    # No usable history. Leave the symbol out: a placeholder variance
                    # of 0.0 would rank it as the most stable coin in the universe.
                    continue

                closes_30d = closes[-VARIANCE_WINDOW_CANDLES:]
                variance = 0.0
                arr = np.array(closes_30d)
                valid_idx = arr[:-1] > 0
                if np.any(valid_idx):
                    returns = (arr[1:][valid_idx] - arr[:-1][valid_idx]) / arr[:-1][valid_idx]
                    variance = float(np.std(returns))

                rsi = calculate_rsi(closes)
                macd, signal = calculate_macd(closes)
                data_map[symbol] = {"variance": variance, "rsi": rsi, "macd": macd, "signal": signal}

            missing = len(symbols) - len(data_map)
            if missing > len(symbols) * KLINE_FAILURE_BREAKER_RATIO:
                raise RuntimeError(f"no kline data for {missing} of {len(symbols)} symbols")

            _cache_set(cache_key, data_map)
            return data_map
        except Exception as e:
            _activate_circuit_breaker(f"Binance API fetch_all_market_data gather failed ({type(e).__name__}: {e})")
        finally:
            if client:
                await client.close_connection()

    _note_mock_served()
    return get_mock_data()
