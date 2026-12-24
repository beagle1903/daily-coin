# Progress Notes

*Session-to-session handoff only. Rules and read order: [AGENTS.md](AGENTS.md).*

## Current Status
- CLI (`main.py`), shared portfolio service, FastAPI backend (`server.py`), and Vite + React dashboard (`frontend/`) are implemented.
- The 2026-08 code review (`reviews/`, removed in #44) is fully addressed; remaining work is in GitHub issues, not local task files.
- History TTL is 90 days (`HISTORY_TTL_SECONDS`); the learning loop uses only the last 30 days (`LEARNING_WINDOW_SECONDS`, #92, ADR 013). Default portfolio size is 3 stable + 6 volatile.
- GitHub Actions CI (`.github/workflows/ci.yml`) runs ruff and pytest on Python 3.12 (backend job), plus frontend lint and build on Node 22, on PRs and pushes to `main`.
- Local Docker workspace and the VS Code dev container are on `main`; the Cursor Cloud Agent config (`.cursor/`) was removed in #40.
- Portfolio query/settings counts are bounded (`gt=0`, `le=PORTFOLIO_COUNT_MAX`) from #12.
- Pick explanations (#19) are on `main`: nested `explanation` on each generate pick, CLI Why these picks, dashboard MACD + paragraph.
- Mock fallback is display-only (#28): not cached, not written to history, flagged as `mock` in the service/API result with a notice in the CLI and dashboard.
- A symbol with no kline data is skipped for that run (#29); the circuit breaker trips only on broad failure (`KLINE_FAILURE_BREAKER_RATIO`).
- Generation is on request only (#30): `POST /api/portfolio/generate`; the dashboard loads the latest saved portfolio from the newest history record's `picks`. Records younger than `MIN_EVALUATION_AGE_SECONDS` (1 hour) stay pending.
- News matching (#31): coin names match in any case; tickers need `$` or upper case (`news.find_mentioned_symbols`).
- Settings (#32): `settings.py` is shared by the CLI and the API; `POST /api/settings` is a partial update; `variance_percentile` is bounded; `settings.json` is untracked.

- LLM selection mode (#73): opt-in `selection_mode="llm"` via OpenRouter, picks only. Not yet tried with a real model call.
- Strategy vs BTC (#20): evaluated records carry `portfolio_return` and `btc_return`; each run saves the BTC entry price even if BTC is not in the universe. Older records show BTC as unavailable.
- Constraints (#21): exclude list, always-include list and per-bucket theme cap in settings, CLI options and the dashboard; both selection modes respect them (ADR 009). Not yet tried on a live Binance run.
- Hold winners (#22): opt-in `hold_winners` setting, CLI `--hold-winners/--no-hold-winners`, dashboard checkbox and "Held" tag, `/run-cli hold|fresh` (ADR 010). Not yet tried on a live Binance run.
- Daily digest (#23): `main.py digest` for cron/Task Scheduler, plain-text one-pager, exit 0/1, sample schedules in the README (ADR 011). Checked offline (mock run exits 1); a live run was not tried.
- Midas allowlist (#89): `midas_coins.json` matches the 358 coins on https://www.getmidas.com/canli-kripto/ as of 2026-12-21; it is copied by hand, so recheck it now and then.
- Strategy score (#86): `main.py score` scores each record at a fixed 7 days vs BTC (daily klines, BTC backfilled), per `strategy_version` (now `v3`, old records `unversioned`) and selection mode (#98), with the fixed verdict bar (ADR 012). Checked offline only (Binance was blocked in the session); a live run on the real history was not tried. #92 raised the history TTL to 90 days so n = 30 is reachable.
- Coverage gate (#77): CI runs `pytest --cov` and fails below `fail_under` (95) in `pyproject.toml`; measured 96% on app modules (tests excluded). Raise the threshold as coverage grows. Frontend has no tests, so no frontend coverage.

## Open work
See GitHub Issues. The #45 project audit (sub-issues #28–#44) is complete: all bugs, reductions and enhancements are merged, the last being #40 (PR 64). Product backlog: empty (email delivery for the digest is a possible follow-up). Icebox: #13 (see AGENTS.md).

## Last session
#98 on branch `issue-98-score-per-mode`: `main.py score` prints a row per version and selection mode and a verdict per mode for the current version; the one-hour rule applies inside each group. The picker is unchanged, so `STRATEGY_VERSION` stays `v3`.

#99 on branch `issue-99-price-headline-sentiment`: `VADER_CRYPTO_LEXICON` knows price moves and treats "hand" as neutral, so "XRP falls 19%... upper hand" is Bearish, not Bullish. `STRATEGY_VERSION` is now `v3`.

#96 on branch `issue-96-skip-suspended-pairs`: `get_tradeable_symbols` asks Binance for `TRADING` pairs only, so suspended ones (OMNI, PNUT, EOS) can no longer be picked. `STRATEGY_VERSION` went to `v2`. Old records that hold suspended coins are unchanged.
