# Daily Coin

A Python CLI and web dashboard that generate a cryptocurrency portfolio of 9 coins by default (6 volatile, 3 stable) and learns from past performance.

## Features
- **Heuristic Feedback Loop**: Learns from previous portfolio performance. Coins that did better than BTC in the 7 days after they were picked are rewarded in future selections; coins that did worse are penalized. A coin with few past results is adjusted less.
- **News Sentiment Analysis**: Pulls the latest crypto headlines via RSS, processes them using VADER NLP, and dynamically bumps or drops a coin's heuristic score based on bullish/bearish news.
- **State Rotation**: Keeps 90 days of past portfolios (enough for the 7-day strategy score to reach a verdict); only the last 30 days feed the learning loop.
- **Web dashboard**: FastAPI backend plus a Vite + React UI in `frontend/`.

## Screenshots

The dashboard shows the recommended allocation (score, RSI, MACD and a plain-language explanation for each pick) next to the latest crypto headlines:

![Daily Coin dashboard](docs/screenshots/dashboard.png)

<details>
<summary>Full page: all picks and historical portfolio evaluation</summary>

![Daily Coin dashboard, full page](docs/screenshots/dashboard-full.png)

</details>

## Local Docker (Windows 11 + Docker Desktop)

One Linux container with the same ports as the cloud workspace (Vite `5173`, API `8000`):

```powershell
docker compose up --build
```

Open [http://localhost:5173](http://localhost:5173). Full steps: [docs/local-docker.md](docs/local-docker.md).

## Setup
Create a virtual environment and install the dependencies:
```bash
python -m venv venv
venv\Scripts\activate        # Windows; on macOS/Linux: source venv/bin/activate
pip install -r requirements-dev.txt   # dev set: runtime + pytest, ruff; runtime only: requirements.txt
```

Ensure you have a `.env` file in the root directory with your Binance API keys and the dashboard API key (same value in both `DAILY_COIN_API_KEY` and `VITE_DAILY_COIN_API_KEY`):
```
BINANCE_API_KEY=your_key
BINANCE_API_SECRET=your_secret
DAILY_COIN_API_KEY=your_local_api_key
VITE_DAILY_COIN_API_KEY=your_local_api_key
```

The FastAPI server requires the `X-API-Key` header on `/api/*` routes. `POST /api/portfolio/generate` is limited to 10 requests per minute. The dashboard only calls it when you press the button; on load it shows the latest saved portfolio. The CLI (`python main.py run`) does not use this key.

`VITE_DAILY_COIN_API_KEY` is compiled into the dashboard JavaScript, so anyone who can load the UI can also call the API with that key. The key is meant to block callers who do not have the dashboard (for example a raw request to port 8000). It is not a per-user login.

## Running the CLI
```bash
# On Windows:
venv\Scripts\activate
# On Unix:
source venv/bin/activate

# Generate a portfolio and evaluate previous picks
python main.py run

# Override the saved settings for one run (not saved)
python main.py run --stable 2 --volatile 4 --variance-percentile 40

# Constraints for one run: never DOGE or PEPE, always BTC, at most 2 coins of one theme per bucket
python main.py run --exclude DOGE,PEPE --include BTC --max-per-theme 2
# Keep the last portfolio's winners and replace only the losers (--no-hold-winners for a fresh pick)
python main.py run --hold-winners

# Show past portfolio performance
python main.py history

# Unattended daily run: plain-text one-pager, exit code 0 or 1 (see Daily digest)
python main.py digest

# Score every saved portfolio against BTC at a fixed 7 days (see Strategy score)
python main.py score

# Check whether the learning loop's adjustments predicted later returns (see Learning replay)
python main.py replay
```

Without options, `run` uses the settings saved in `settings.json` (the same ones the dashboard edits). The file is created the first time settings are saved from the dashboard; until then the defaults apply (3 stable, 6 volatile, lowest 33.3% of coins by variance count as stable).

### Constraints
Settings can also hold an exclude list (never pick), an always-include list and a theme cap (the most picks of one theme, such as Meme or Layer-1, in each bucket; 0 = off). The dashboard edits them next to the counts; `--exclude`, `--include` and `--max-per-theme` override them for one run (`--exclude ""` clears the saved list for that run). Themes come from a small map in `constants.py` (`COIN_THEMES`); coins that are not in it are never capped. If the constraints cannot be met (an always-include coin is not tradeable, or too few coins are left to fill a bucket), the run stops with a message and no new portfolio is saved. Both selection modes respect the constraints.

### Hold winners
By default every run picks a fresh portfolio. With hold winners on (the `hold_winners` setting, the dashboard's "Hold winners" box, or `--hold-winners` for one run), the coins of the last portfolio that gained are kept and only the other slots are picked fresh. Kept coins go to the bucket today's variance puts them in, after any always-include coins, within the counts and the theme cap; an excluded coin is not kept. The last portfolio must be evaluated first, so a run less than an hour after the previous one picks fresh. The CLI prints which coins were held; the dashboard tags them "Held".

### Daily digest
`python main.py digest` is meant for a scheduler. It takes no options: it uses the saved settings (including hold winners) and quant selection. It evaluates the previous portfolio, saves a new one to `history.json` and prints a plain-text one-pager: the previous portfolio's return vs BTC, each coin's change, and the new picks. It exits with **0** when a portfolio was saved and **1** on any failure, with the reason on stderr. A run on mock data (Binance unreachable, or `OFFLINE_MOCK=true`) saves nothing, so it counts as a failure. Nothing runs in the background: schedule the command once a day. Start it in the repo folder, because `settings.json`, `history.json` and `.env` are read from the working directory.

Windows Task Scheduler (PowerShell; runs daily at 08:00 and appends to `digest.log`):
```powershell
schtasks /Create /TN "DailyCoinDigest" /SC DAILY /ST 08:00 /TR "cmd /c cd /d C:\path\to\daily-coin && venv\Scripts\python.exe main.py digest >> digest.log 2>&1"
```

cron on Linux or macOS (`crontab -e`):
```cron
0 8 * * * cd /path/to/daily-coin && venv/bin/python main.py digest >> digest.log 2>&1
```

With Docker Compose, schedule `docker compose run --rm workspace python main.py digest` from the repo folder in the same way (see [docs/local-docker.md](docs/local-docker.md)).

A run less than an hour after the previous one cannot evaluate it yet (see `MIN_EVALUATION_AGE_SECONDS`), so keep runs at least an hour apart; once a day is the intended rhythm.

### Strategy score
`python main.py score` scores each saved portfolio against holding BTC at a fixed 7-day horizon: the close of the UTC day that contains the save time + 7 days, from Binance daily klines, whenever you run it. Coins use their saved entry price; BTC uses its saved price, or for older records without one, the close of the entry day. It prints one row per strategy version and selection mode (`quant` or `llm`; `n`, mean excess return vs BTC, the margin it must clear, share of runs that beat BTC, date range, records still inside their 7 days, records with no price) and a verdict per mode for the current version: `insufficient_data` below 30 scored runs, `pass` when the mean excess is above the margin and at least 50% of runs beat BTC, otherwise `flag`. The margin is 2 standard errors, widened because the 7-day periods of daily runs overlap, so `flag` can also mean that the result is too close to luck to tell. Only the first scored run of each UTC day counts per version and mode, so a quant run and an LLM run on the same day both count. With one run a day a verdict takes about 38 days; history keeps 90 days, so about 80 records can be scored at a time. New records carry `strategy_version` (`STRATEGY_VERSION` in `constants.py`); ones saved before versions existed count as `unversioned`. It reads `history.json` and writes nothing; it needs Binance (exit 1 when Binance is unavailable, `OFFLINE_MOCK=true`, or any daily-kline request fails).

### Learning replay
`python main.py replay` checks whether the learning loop's history adjustment predicted what coins did next. For every saved run it rebuilds the adjustment from only the records whose 7-day learning interval had ended by then, and compares the ranking of the coins with their returns 1 and 7 days later (Binance daily closes). It prints one row per horizon and learning rule: `current` is the rule the picker uses, `plain` is a variant that uses the plain average, however few samples a coin has. `mean corr` is the average rank correlation (1 = perfect, 0 = no relation, negative = wrong way round). Overlapping runs are not independent samples: `separate` shows how many runs are left when their return periods may not overlap. It reads `history.json`, writes nothing, makes no LLM call and needs Binance (exit 1 without it). A coin whose request fails is left out and named; 5 failures in a row, or a failure for BTC's hourly prices, stop the command.

To test another learning rule, add a function to `RULES` in `replay.py`; it is replayed on the same runs.

## LLM selection mode (opt-in)
By default the app picks coins itself (`quant` mode). In `llm` mode a language model picks them instead, from a shortlist the scorer built: the top 3 x count priced coins of each bucket plus that run's quant picks. The model picks coins only, no weights, and every answer is checked in code (shortlisted ids, no repeats, exact count per bucket). One retry, then the run fails; it never falls back to the quant picks.

Add `OPENROUTER_API_KEY=your_key` to `.env`, then:
```bash
python main.py run --selection-mode llm
python main.py run --selection-mode llm --llm-model vendor/model-id
```
The dashboard has the same choice in its **Selection** control. The API takes `selection_mode`, `llm_provider` (`openrouter`) and `llm_model` query parameters on `POST /api/portfolio/generate`; errors carry `code`: `LLM_KEY_MISSING` (503), `LLM_UNAVAILABLE` or `LLM_INVALID_RESPONSE` (502). The CLI exits with code 2.

The default model is `DEFAULT_LLM_MODEL` in `constants.py`. Free (`:free`) models are rate-limited and can be withdrawn at any time; pass another id if the default stops working. Coin data, your count settings and news headlines are sent to OpenRouter and the model provider; API keys for Binance are not.

## Running the web app
```bash
# API (http://127.0.0.1:8000)
python main.py serve          # add --reload for development

# Frontend (http://localhost:5173) — from the frontend/ directory
npm install
npm run dev
```

## Tests and lint
```bash
python -m pytest                              # all tests
python -m pytest --cov                        # with coverage; fails below fail_under in pyproject.toml (CI does this)
python -m pytest tests/test_logic.py::test_x  # one test
python -m ruff check .                        # lint (CI runs ruff + pytest with coverage)
cd frontend && npm run lint                   # frontend lint (oxlint)
```

On Windows without an activated venv, call the venv interpreter directly, for example `.\venv\Scripts\python.exe -m pytest` or `.\venv\Scripts\python.exe main.py run`. Do not run a bare `pytest`: it can pick up a different Python and fail on imports.
