---
name: mp
description: Commit, push, and open or update a pull request for the current ticket branch (the old m&p shortcut). Use when asked to wrap up, commit and push, or open the PR for the current issue.
---
# Commit, push and open the pull request

End-of-session routine for ticket work. The workflow rules (branch name, `Closes #N`, CI, no merge without an explicit ask) are in [AGENTS.md](../../../AGENTS.md); these are only the steps.

1. Update `progress.md` and the docs as AGENTS.md describes.
2. If the current branch is `main`, create or switch to the issue branch first.
3. Commit the relevant changes. Stage files by name rather than `git add .`.
4. Push the branch (`git push -u origin HEAD` if it has no upstream).
5. Open a pull request if none exists (`gh pr create`), otherwise the push updates it.
