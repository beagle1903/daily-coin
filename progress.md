# Progress Notes

*Session-to-session handoff only. Rules and read order: [AGENTS.md](AGENTS.md).*

## Current Status
- CLI (`main.py`), shared portfolio service, FastAPI backend (`server.py`), and Vite + React dashboard (`frontend/`) are implemented.
- The 2026-08 code review (`reviews/`, removed in #44) is fully addressed; remaining work is in GitHub issues, not local task files.
- History TTL in code is 30 days (`history.py`). Default portfolio size is 3 stable + 6 volatile.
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
- Coverage gate (#77): CI runs `pytest --cov` and fails below `fail_under` (95) in `pyproject.toml`; measured 96% on app modules (tests excluded). Raise the threshold as coverage grows. Frontend has no tests, so no frontend coverage.

## Open work
See GitHub Issues. The #45 project audit (sub-issues #28–#44) is complete: all bugs, reductions and enhancements are merged, the last being #40 (PR 64). Product backlog: empty (email delivery for the digest is a possible follow-up). Icebox: #13 (see AGENTS.md).

## Last session
#89 on branch `issue-89-midas-coin-list`: refreshed `midas_coins.json` from the Midas live crypto table (80 added, 9 removed or renamed: RONIN→RON, MANTRA→OM, AI16Z→ELIZAOS; RONIN and MANTRA kept as Binance aliases) and described the allowlist in `docs/architecture.md`.

#23 on branch `issue-23-daily-digest`: `digest` command and `format_digest` in `main.py`, tests in `tests/test_digest.py`, README "Daily digest" with Task Scheduler/cron/Compose samples, `digest.log` gitignored.

#22 on branch `issue-22-hold-winners`: `logic.last_portfolio_winners` and `pick_portfolio(held=...)`, `hold_winners` setting, CLI flag and held line, API `held_winners`/`held_return`, dashboard checkbox and tag, `/run-cli hold|fresh`. Tests in `tests/test_hold_winners.py`. Dashboard checked with lint and build only; a live run was not tried.

#21 on branch `issue-21-constraints`: `logic.Constraints`/`plan_constraints`/`sample_bucket`, `COIN_THEMES` in `constants.py`, new settings fields, `ConstraintError` (API 422, CLI exit 2), LLM prompt and checks, dashboard inputs and theme tag. Tests in `tests/test_constraints.py`. The dashboard header was checked without an API; a live run with constraints and the LLM path with a real model were not tried.
