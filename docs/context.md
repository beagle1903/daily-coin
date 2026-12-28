# Product Context (Daily Coin)

## Vision
To provide a fast way to generate a cryptocurrency portfolio (3 stable and 6 volatile coins by default) from Binance market data, with a heuristic feedback loop that "learns" from previous picks. It runs as a command-line tool (`main.py`) and as a web dashboard backed by a local FastAPI server; both use the same pipeline and history.

## Target Users
- **Crypto Traders / Hobbyists:** Need a continuously updated set of recommended coins split between high variance and low variance.

## Core Features & Rules
- **Volatility vs. Stability:** Defined mathematically via 30-day historical klines from Binance. High standard deviation = volatile, low standard deviation = stable.
- **Learning Mechanism:** A heuristic rule-based loop. The app saves the 9 selected coins in `history.json` (kept 90 days for the 7-day strategy score; only records from the last 30 days adjust scores). Each selected coin's return by a later run is compared with BTC's over the same interval: a coin that did better than BTC gets a score bonus, one that did worse a penalty, even if both rose or both fell. Records without a BTC return, and coins whose price could not be fetched, are skipped. A saved portfolio is only evaluated once it is at least `MIN_EVALUATION_AGE_SECONDS` old (1 hour by default), so quick re-runs do not add near-zero results to the loop.
- **Selection mode:** `quant` (default) samples coins by score. The opt-in `llm` mode lets a language model choose from a per-bucket shortlist (top 3 x count by score plus the quant picks), with the same counts per bucket. It picks coins only (no weights), gives a reason per pick, and fails rather than falling back. It does not run on mock data. Its picks feed the learning loop like any other.
- **Generate on request:** The dashboard never generates on page load. It shows the latest saved portfolio (or an empty state) and only runs the generator when the button is pressed.
- **Unified Workflow:** A single `run` command assesses the previous portfolio, updates heuristic scores, and prints new picks.
- **Constraints (#21):** Settings hold an exclude list, an always-include list and an optional theme cap (most picks of one theme per bucket, off by default). Themes come from a small explicit map (`COIN_THEMES`, from `crypto_coin_mental_models_and_grouping_report.md`); unlisted coins have no theme and are never capped. Excluded coins are dropped after the variance split, so the split does not move. Always-include coins go to whichever bucket their variance puts them in and count toward its size. With any constraint set, a bucket that cannot be filled is an error with a clear message (no portfolio is saved); without constraints, a small bucket still gives fewer picks. LLM mode must honour the same constraints (checked in code).
- **Hold winners (#22):** An optional mode (setting `hold_winners`, off by default; CLI `--hold-winners/--no-hold-winners` for one run) keeps the coins of the newest saved portfolio whose return was above 0% and picks only the other slots. It needs that portfolio to be evaluated, so a run within `MIN_EVALUATION_AGE_SECONDS` of the previous one picks fresh. Held coins go to the bucket today's variance split gives them, after always-include coins, within the counts and theme cap; excluded coins are not held. In LLM mode the model must keep them.
- **Daily digest (#23):** `main.py digest` is the unattended daily run for cron or Task Scheduler: saved settings, quant mode, a plain-text one-pager (previous portfolio vs BTC, new picks) and exit code 0 when a portfolio was saved, 1 on any failure (a mock-data run saves nothing, so it fails). No daemon and no email in v1; the scheduler runs it and can redirect the output to a log.
- **Strategy score (#86):** `main.py score` judges the picker against BTC at a fixed 7-day horizon (Binance daily closes), per strategy version (`strategy_version` on each record; older records are `unversioned`) and selection mode (quant or LLM), with a verdict per mode. Verdict bar, fixed in advance: `insufficient_data` below 30 scored runs, `pass` when the mean excess return is more than 2 standard errors above 0 (allowing for overlapping 7-day periods) and at least 50% of runs beat BTC, otherwise `flag`; at most one run per UTC day, version and mode counts (ADR 015). The run-to-run evaluation that feeds the learning loop is unchanged.
- **Learning replay (#107):** `main.py replay` checks offline whether the history adjustment predicted later returns, by rebuilding it for each saved run from what was known then. Use it to compare a proposed learning rule with the current one before changing the picker. It changes no picks and writes nothing.
- **Pick explanations:** Each generated coin includes a structured breakdown (history, news, RSI/MACD, bucket rank vs average) and a templated paragraph in both the CLI and the dashboard. Copy is derived from the same scoring pass used to pick.

## Proposed features (backlog)

Tracked as GitHub issues. Suggested order: explainability, then strategy vs BTC, then the rest.

1. **Explain each pick:** Shipped in #19 (CLI `run` + dashboard cards). Remaining backlog starts at strategy vs BTC.
2. **Strategy vs BTC:** Shipped in #20. Each evaluated portfolio's equal-weight return is shown next to holding BTC over the same interval (CLI `run`/`history`, dashboard). Records saved before #20, or with a missing BTC price, show BTC as unavailable.
3. **Constraints / diversification:** Shipped in #21: exclude list, always-include list and a per-bucket theme cap (see Core Features).
4. **Hold vs regenerate:** Shipped in #22: optional hold-winners mode (see Core Features).
5. **Scheduled daily digest:** Shipped in #23: `main.py digest` (see Core Features). Sending it by email is not built.
