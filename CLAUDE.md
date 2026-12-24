@AGENTS.md

Precedence: user request > AGENTS.md > this file. This file adds only Claude Code specifics.

## Skills (`.claude/skills/`)
- `/run-cli` (optional `llm`, `hold`, `fresh`, `both` or `score` argument): run the CLI and show the results; `both` compares quant and LLM.
- `/run-fe`: start the API and the dashboard dev server, then print the dashboard link.
- `/mp`: commit, push, and open or update the pull request for the current ticket branch.

## Built-in browser
`.claude/launch.json` (untracked, local) defines preview servers: `api`, `api-mock` (`OFFLINE_MOCK=true`) and `frontend`. Prefer `api-mock` for screenshots so the local history is not written.
