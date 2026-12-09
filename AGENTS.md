# Agent Instructions

This is the single source of truth for every coding agent in this repo (Claude Code, Cursor, Codex). Harness-specific files only add tooling notes and never restate these rules. Precedence: the user's request > this file > a harness file.

`daily-coin` is a Python CLI, a FastAPI backend and a React dashboard that suggest a daily crypto portfolio. Keep this file a short map: implementation details belong in `docs/`.

## Read order
1. `docs/context.md`: domain rules and user flows.
2. `docs/architecture.md`: modules, data flow and data models.
3. `docs/decisions.md`: past architectural decisions.
4. `progress.md`: the last session handoff.
5. `gh issue list --state open`: pick **one** issue. Markdown in `docs/` is the source of truth; issues are brief tickets that link it.

## Delivery workflow
- One GitHub issue per branch, named `issue-N-short-slug`, cut from `main`. Never commit ticket work to `main`.
- Open a pull request whose body includes `Closes #N`. CI (ruff, pytest with the coverage gate, frontend lint and build) must pass.
- Do not merge a pull request unless the user explicitly asks to merge it.
- Prefer the smallest change that meets the issue. Do not add features the issue does not ask for.
- After code changes, remove dead code and keep the docs in `docs/` and the README in step with the change.
- At session end, update `progress.md` with short handoff notes (current status only; prune old session logs).
- Work is tracked in GitHub Issues, not in `tasks.json`.
- Icebox: #13 (database storage). Do not implement it until `docs/context.md` states a multi-user requirement.

## Tests and data
- Commands are in the [README](README.md); it is the only command reference.
- On Windows call the venv interpreter: `.\venv\Scripts\python.exe -m pytest` (a bare `pytest` causes import errors).
- The coverage gate is `fail_under` in `pyproject.toml`. Add tests with behaviour changes; do not lower the threshold.
- Never commit `.env`, `settings.json` or `history.json`. A live run writes to `history.json`; set `OFFLINE_MOCK=true` for a run that must not touch live data.

## Subagents
Use helper agents only when the harness offers them and the task is large enough to pay for the extra context.
- **Explorer** (read-only): broad searches across many files when only the conclusion is needed.
- **Implementer**: a well-scoped change with a clear done condition, in files no other agent is editing.
- **Reviewer** (read-only): checks a finished diff for correctness and for the rules in this file before the PR.
For small tasks, work directly. The model each role runs on is set in the harness's own agent files, not here.
