---
name: run-cli
description: Run the daily-coin CLI (`main.py run`) and show the results. Optional arguments: `llm` runs LLM selection mode (no argument means quant); `hold` keeps the last portfolio's winners, `fresh` forces a full new pick. Use when asked to run the CLI, generate or print the portfolio, or check the current picks.
---
# Run the CLI and show the results

Run the portfolio generator for real and report what it printed. Do not run pytest or import functions instead.

## Argument

Arguments can be combined in any order (for example `llm hold`).

- No argument: quant mode (the default), `main.py run`. Hold winners follows the saved setting (off unless turned on).
- `hold`: add `--hold-winners`: keep the coins of the last portfolio that gained and pick only the other slots.
- `fresh`: add `--no-hold-winners`: pick a full new portfolio even if the saved setting holds winners.
- `llm`: LLM selection mode, `main.py run --selection-mode llm`. Needs `OPENROUTER_API_KEY` in `.env` or the environment; without it the CLI prints an error code and exits with code 2, so report that and stop.
- Optional extras after `llm`: `--llm-model <id>` overrides the default model. Pass through any other `main.py run` flags the user gives (`--stable`, `--volatile`, `--variance-percentile`).
- Any other argument: say it is not recognized (only `llm`, `hold`, `fresh` or nothing) and ask what they meant.

Below, `main.py run` stands for the command with the flags chosen here.

## Steps

1. Run from the repo root with the venv interpreter (a bare `python` can hit import errors on Windows). This skill is Windows-only by choice: it assumes the `venv\Scripts\` layout. On Linux or macOS the interpreter is `venv/bin/python`, so adjust the path.
   - PowerShell: `.\venv\Scripts\python.exe main.py run`
   - Git Bash on Windows: `./venv/Scripts/python.exe main.py run`
2. Wait for it to exit. It fetches news and market data, so it can take a while. Check the exit code.
3. Show the results in your reply, not just "it worked":
   - Past portfolio performance (if one was evaluated): coin and change %.
   - News sentiment rows (coin, bullish/bearish, score adjustment).
   - The new portfolio table: coin, Stable/Volatile, entry price, score.
   - Hold winners (when on): the "Held from the last portfolio" line (coin and gain), or that nothing was held and why (the last portfolio is less than an hour old and not evaluated yet, or none of its coins gained).
   - LLM mode only: the "LLM selection" section: model and provider, shortlist size, attempts, which quant picks were replaced, what was added instead, and each added pick's reason. The score column is still the quant heuristic score, so say that.
   - Any pick whose score is low and why (past-pick penalty, bearish news), taken from "Why these picks".

## Data source (say which one was used)

- With no Binance keys the CLI still tries Binance public data. If it prints "Binance is unavailable", the picks are mock placeholders, were not saved to history, and past picks are not evaluated. Say so clearly.
- `OFFLINE_MOCK=true` forces mock data (set it for a safe, offline run): `$env:OFFLINE_MOCK = "true"` in PowerShell, `OFFLINE_MOCK=true` prefix in Bash.
- A normal live run writes the new portfolio to `history.json`. That file is gitignored, so it will not show up in `git status`, but tell the user the run was recorded.

## Variants

- LLM mode makes a paid OpenRouter call.
- Past results only: `main.py history`.
- Other commands: `main.py --help` (`run`, `history`, `serve`).
