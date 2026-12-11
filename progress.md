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
- Coverage gate (#77): CI runs `pytest --cov` and fails below `fail_under` (95) in `pyproject.toml`; measured 96% on app modules (tests excluded). Raise the threshold as coverage grows. Frontend has no tests, so no frontend coverage.

## Open work
See GitHub Issues. The #45 project audit (sub-issues #28–#44) is complete: all bugs, reductions and enhancements are merged, the last being #40 (PR 64). Product backlog: #23 daily digest. Icebox: #13 (see AGENTS.md).

## Last session
#22 on branch `issue-22-hold-winners`: `logic.last_portfolio_winners` and `pick_portfolio(held=...)`, `hold_winners` setting, CLI flag and held line, API `held_winners`/`held_return`, dashboard checkbox and tag, `/run-cli hold|fresh`. Tests in `tests/test_hold_winners.py`. Dashboard checked with lint and build only; a live run was not tried.

Branch `docs/single-agent-source`: AGENTS.md is the single source of agent rules (read order, workflow, tests and data, subagent policy); CLAUDE.md imports it and keeps only skills and browser notes; the `mp` skill and this file link to it. Docs only.

#21 on branch `issue-21-constraints`: `logic.Constraints`/`plan_constraints`/`sample_bucket`, `COIN_THEMES` in `constants.py`, new settings fields, `ConstraintError` (API 422, CLI exit 2), LLM prompt and checks, dashboard inputs and theme tag. Tests in `tests/test_constraints.py`. The dashboard header was checked without an API; a live run with constraints and the LLM path with a real model were not tried.

#20 on branch `issue-20-vs-btc`: past portfolios compared with holding BTC (logic `portfolio_return`/`benchmark_return`, `record_run` stores the evaluation dict, CLI line, dashboard `BtcComparison`). The comparison with a live BTC return was not checked in the dashboard (it would write to the local history); unit tests cover it.

#75 on branch `issue-75-run-cli-llm-arg`: `/run-cli` skill takes an optional `llm` argument (`--selection-mode llm`, needs `OPENROUTER_API_KEY`); no argument stays quant. Skill file only.

#28–#34 and #42–#44 merged via PRs #46–#55. #39 (CI for the frontend, consistent Python version) on branch `issue-39-ci-frontend-python`: new frontend CI job, Python job as a 3.10/3.12 matrix, pip and npm caching, ruff `I` and `B` rules enabled (imports re-sorted, no `B` findings). Docs state 3.10+ as the supported minimum.

#38 on branch `issue-38-frontend-api-url`: frontend calls relative `/api` (Vite proxy, target `DAILY_COIN_API_TARGET`; `VITE_API_BASE` override), fetches live in `frontend/src/api.js`, inline styles moved to `App.css`. `oxlint` is clean. CORS in `server.py` is kept (tested, needed for `VITE_API_BASE`).

#35 on branch `issue-35-api-errors-response-models`: generate returns 502 with `detail` on Binance failures, Pydantic response models in `schemas.py`, `serve --reload/--no-reload` (default off; Docker passes `--reload`), `allow_credentials` removed. Dashboard shows the 502 `detail`. Same PR raises the Python minimum to 3.12: single `Backend` CI job (was a 3.10/3.12 matrix), ruff `target-version = "py312"`.

#37 on branch `issue-37-dashboard-sentiment-evaluations`: dashboard shows sentiment impacts, a Just Evaluated panel (average per portfolio), the score breakdown on pick cards, and settings/history load failures as warnings. Frontend only.

#36 on branch `issue-36-sentiment-all-headlines`: sentiment scored over `NEWS_ANALYZE_LIMIT` (50) headlines, `NEWS_DISPLAY_LIMIT` (5) shown; UTC timestamps via `calendar.timegm`; feed failures logged. Live check: averaging over more headlines dilutes single strong ones (neutral 0.0 headlines count), so impacts can drop; whether to skip neutral headlines is an open question.

#41 on branch `issue-41-tunables-to-constants`: history TTL, universe size, kline interval/limit, variance window, Binance timeout, RSI thresholds/neutral, RSI and MACD adjustments moved to `constants.py`; explanation text formats from them; dashboard default counts named. No behaviour change.

#40 merged via PR 64: `requirements.txt` is runtime only and fully pinned (`rich`, `python-dotenv`, `vaderSentiment` pinned to the venv versions); `requirements-dev.txt` adds pytest, ruff and `httpx2` (TestClient). CI, Dockerfile (a dev workspace, so it installs the dev set) and devcontainer install the dev file; `.cursor/` (Cursor Cloud Agent config) removed; the Antigravity skills in `.agents/skills/` moved to `.claude/skills/` (`/run-fe`, `/mp`; `/run` dropped, `/run-cli` covers it); README and `docs/architecture.md` updated. New `.github/dependabot.yml` for pip, npm and Actions (weekly, grouped).
