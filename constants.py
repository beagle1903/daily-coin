# constants.py

# Binance API Limits
SEMAPHORE_LIMIT = 15
SYMBOLS_CACHE_TTL = 3600  # 1 hour
MARKET_DATA_CACHE_TTL = 900  # 15 minutes
MOCK_CIRCUIT_BREAKER_SECONDS = 60
# Share of symbols that must lack kline data before a market-data fetch counts as
# an outage (circuit breaker + mock fallback). Below it, those symbols are skipped.
KLINE_FAILURE_BREAKER_RATIO = 0.5
# Timeout for one Binance request (the startup ping and each kline fetch)
BINANCE_REQUEST_TIMEOUT_SECONDS = 5.0

# Market data: the universe is the TRADEABLE_UNIVERSE_SIZE USDT pairs with the most
# volume. Each symbol fetches KLINE_LIMIT candles of KLINE_INTERVAL (360 x 4h ~ 60
# days, enough for MACD); variance uses the last VARIANCE_WINDOW_CANDLES (~30 days).
TRADEABLE_UNIVERSE_SIZE = 100
KLINE_INTERVAL = "4h"
KLINE_LIMIT = 360
VARIANCE_WINDOW_CANDLES = 180

# Technical Indicators
RSI_PERIOD = 14
MACD_FAST = 12
MACD_SLOW = 26
MACD_SIGNAL = 9
# RSI below RSI_OVERSOLD adds RSI_ADJUSTMENT to the score, above RSI_OVERBOUGHT
# subtracts it. RSI_NEUTRAL is used when a coin has no RSI.
RSI_OVERSOLD = 30.0
RSI_OVERBOUGHT = 70.0
RSI_NEUTRAL = 50.0
RSI_ADJUSTMENT = 2.0
# MACD above its signal line adds MACD_ADJUSTMENT, below it subtracts it.
MACD_ADJUSTMENT = 1.0

# Portfolio size bounds (API query params and settings)
PORTFOLIO_COUNT_MAX = 50
DEFAULT_STABLE_COUNT = 3
DEFAULT_VOLATILE_COUNT = 6
DEFAULT_VARIANCE_PERCENTILE = 33.3
# News: sentiment is scored over the newest NEWS_ANALYZE_LIMIT headlines (per feed
# and in total); only the newest NEWS_DISPLAY_LIMIT are returned for display.
NEWS_ANALYZE_LIMIT = 50
NEWS_DISPLAY_LIMIT = 5

# News headline matching (see news.find_mentioned_symbols)
# A bare ticker shorter than this only counts when written as "$TICKER".
NEWS_TICKER_MIN_LENGTH = 3
# Tickers that are everyday words or common acronyms. Even in upper case they are
# too likely to mean something else, so they also need the "$" prefix.
NEWS_AMBIGUOUS_TICKERS = {
    "ACT", "AMP", "APE", "ARK", "BAR", "BIO", "CAT", "COW", "GMT", "GPS", "HOT",
    "LIT", "MET", "NOT", "ONE", "RAD", "RAY", "RED", "SKY", "SUN", "WET",
    "CITY", "CORE", "HOME", "MOVE", "OPEN", "ORDER", "SUPER",
}

# Quote-stable pairs excluded from the tradeable USDT universe
STABLECOIN_EXCLUDED_BASES = {
    "USDC", "FDUSD", "TUSD", "BUSD", "USD1", "EUR", "DAI", "USDD", "PYUSD", "USDP", "AEUR",
}

# API rate limits
PORTFOLIO_GENERATE_RATE_LIMIT = "10/minute"

# A saved portfolio is only evaluated once it is at least this old. Younger records
# stay pending, so quick re-runs do not feed ~0% changes into the history adjustment.
MIN_EVALUATION_AGE_SECONDS = 3600  # 1 hour
# Evaluated portfolios are compared with holding this coin over the same interval
BENCHMARK_SYMBOL = "BTCUSDT"
# Saved portfolios older than this are dropped from history.json. It is longer than
# the learning window so `main.py score` can reach SCORE_MIN_RUNS with one run a day (#92).
HISTORY_TTL_SECONDS = 90 * 24 * 60 * 60  # 90 days
# Only records saved within this window feed the history adjustment.
LEARNING_WINDOW_SECONDS = 30 * 24 * 60 * 60  # 30 days
# The history adjustment uses each record's returns over this fixed time from its save,
# whenever the next run happens: the close of the hourly candle that contains
# timestamp + LEARNING_INTERVAL_SECONDS (#108, ADR 016).
LEARNING_INTERVAL_SECONDS = 7 * 24 * 60 * 60  # 7 days
LEARNING_KLINE_INTERVAL = "1h"
# Runs less than this apart (for example a quant and an LLM run) are repeats: a coin's
# samples from them count as one, and the replay leaves the later run out.
SAME_RUN_SECONDS = 3600
# The history adjustment is a coin's summed samples divided by their count plus this, so
# few samples pull it towards 0: one sample counts for a third, ten for 83% (#109, ADR 017).
LEARNING_SHRINK_SAMPLES = 2

# Strategy scoring (#86). New history records carry STRATEGY_VERSION; records saved
# before the tag existed count as UNVERSIONED_STRATEGY. Bump the version whenever the
# picker changes, so `main.py score` judges each strategy on its own runs.
# v2: suspended pairs are left out of the universe (#96).
# v3: news sentiment knows price words such as "falls" (#99).
# v4: past picks adjust scores by their return relative to BTC, not the raw change (#104).
# v5: past picks are compared with BTC over a fixed 7 days, not until the next run (#108);
#     news sentiment knows hack and shutdown words (#122).
# v6: few past results adjust a score less, and same-hour runs count once (#109).
STRATEGY_VERSION = "v6"
UNVERSIONED_STRATEGY = "unversioned"
# Each portfolio is scored at a fixed horizon from daily klines: the close of the
# UTC day that contains timestamp + SCORE_HORIZON_SECONDS.
SCORE_HORIZON_SECONDS = 7 * 24 * 60 * 60  # 7 days
SCORE_KLINE_INTERVAL = "1d"
# Verdict bar, fixed in advance (ADR 015): fewer scored runs than this (at most one
# per UTC day) is insufficient_data; otherwise pass needs a mean excess return more
# than SCORE_MARGIN_ERRORS standard errors above 0 and a beat rate of at least
# SCORE_MIN_BEAT_RATE, else flag.
SCORE_MIN_RUNS = 30
SCORE_MIN_BEAT_RATE = 0.5
SCORE_MARGIN_ERRORS = 2.0

# Learning replay (#107): `main.py replay` checks how well the history adjustment
# predicted the returns over each of these horizons.
REPLAY_HORIZONS_SECONDS = (24 * 60 * 60, 7 * 24 * 60 * 60)  # 1 day, 7 days
# A run needs this many coins with an adjustment and a later price to be correlated.
REPLAY_MIN_COINS = 10
# Longest expected time from the start of a run to its save (an LLM call with retries).
REPLAY_EVALUATION_MARGIN_SECONDS = 10 * 60
# This many failed price requests in a row count as an outage and stop the replay.
REPLAY_MAX_CONSECUTIVE_FAILURES = 5

# Scoring Parameters
SCORE_FLOOR = 1.0
SCORE_CEILING = 30.0
# Cap on one past result, before the average is shrunk (LEARNING_SHRINK_SAMPLES)
MAX_PER_RECORD_ADJUSTMENT = 5.0
INITIAL_SCORE = 10.0

# VADER Sentiment Analysis
VADER_THRESHOLD = 0.25
VADER_MULTIPLIER = 2.0
VADER_CRYPTO_LEXICON = {
    "moon": 2.0,
    "pump": 1.5,
    "bull": 1.5,
    "bullish": 2.0,
    "dump": -2.0,
    "bear": -1.5,
    "bearish": -2.0,
    "rug": -3.0,
    "hack": -2.5,
    "scam": -3.0,
    "rekt": -2.5,
    # "the upper hand" is not good news for the coin; VADER rates "hand" +2.2 (#99)
    "hand": 0.0,
    # Price moves, which VADER mostly does not know (#99)
    **dict.fromkeys(
        "fall falls fell falling drop drops dropped dropping slip slips slipped slipping "
        "slide slides slid sliding sink sinks sank sinking slump slumps slumped "
        "tumble tumbles tumbled".split(),
        -1.5,
    ),
    **dict.fromkeys(
        "plunge plunges plunged plunging crash crashes crashed crashing".split(), -2.5
    ),
    **dict.fromkeys(
        "rise rises rose rising jump jumps jumped jumping climb climbs climbed climbing "
        "rally rallies rallied rallying".split(),
        1.5,
    ),
    **dict.fromkeys("surge surges surged surging soar soars soared soaring".split(), 2.0),
    # Hacks and shutdowns (#122). "breaches" and "breached" are left out: they are also
    # used for price levels ("Bitcoin breaches $50K").
    **dict.fromkeys(
        "exploit exploits exploited exploiting hacks hacked hacker hackers hacking "
        "breach theft thefts stolen".split(),
        -2.5,
    ),
    **dict.fromkeys(
        "shut shuts shutting shutdown shutter shutters shuttered halt halts halted halting "
        "delist delists delisted delisting".split(),
        -1.5,
    ),
    # "security risks" is not good news; VADER rates "security" +1.4 (#122)
    "security": 0.0,
}

# LLM selection mode (opt-in; the default mode is "quant")
SELECTION_MODES = ("quant", "llm")
LLM_PROVIDERS = ("openrouter",)
# Free models are rate-limited and can be withdrawn at any time. Keep in step
# with DEFAULT_LLM_MODEL in frontend/src/App.jsx.
DEFAULT_LLM_MODEL = "nvidia/nemotron-3.5-super-vl:free"
LLM_MODEL_PATTERN = r"^[A-Za-z0-9._:/@-]+$"
LLM_MODEL_MAX_LENGTH = 120
LLM_SHORTLIST_MULTIPLIER = 3  # candidates per bucket = this x the bucket's pick count
LLM_MAX_ATTEMPTS = 2
LLM_TEMPERATURE = 0.2
LLM_TIMEOUT_SECONDS = 120
LLM_MAX_RESPONSE_BYTES = 2 * 1024 * 1024
LLM_HTTP_RETRY_DELAY_SECONDS = 2.0
LLM_REASON_MAX_CHARS = 300
OPENROUTER_URL = "https://openrouter.ai/api/v1/chat/completions"
OPENROUTER_APP_TITLE = "Daily Coin"

# Portfolio constraints (#21). Users can exclude coins, always include coins, and cap
# how many picks one theme may have per bucket. Symbols are base tickers ("BTC").
CONSTRAINT_SYMBOLS_MAX = 50  # longest exclude or always-include list
CONSTRAINT_SYMBOL_PATTERN = r"^[A-Z0-9]{1,20}$"
QUOTE_ASSET = "USDT"
# Theme cap per bucket; 0 means no cap
DEFAULT_MAX_PER_THEME = 0

# Hold winners (#22): with the mode on, coins of the last evaluated portfolio whose
# return is above this are kept; the other slots are picked fresh. Off by default.
DEFAULT_HOLD_WINNERS = False
HOLD_WINNER_MIN_RETURN = 0.0

# A small explicit theme map, from docs/crypto_coin_mental_models_and_grouping_report.md
# plus a few well-known meme coins. Coins that are not listed have no theme and are
# never capped.
COIN_THEMES = {
    "BTC": "Macro / reserve",
    "ETH": "Macro / reserve",
    "BNB": "Exchange / trading",
    "HYPE": "Exchange / trading",
    "UNI": "Exchange / trading",
    "SOL": "Layer-1",
    "AVAX": "Layer-1",
    "SUI": "Layer-1",
    "ADA": "Layer-1",
    "DOT": "Layer-1",
    "LINK": "Infrastructure",
    "TRX": "Infrastructure",
    "XRP": "Payments",
    "LTC": "Payments",
    "DOGE": "Meme",
    "SHIB": "Meme",
    "PEPE": "Meme",
    "FLOKI": "Meme",
    "BONK": "Meme",
    "WIF": "Meme",
    "TON": "Consumer",
}
