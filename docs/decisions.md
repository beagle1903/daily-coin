# Architecture Decision Records (ADR)

## 001 - Use of Explicit File Memory over Plugins
**Context:** We need a way for the AI agent to maintain long-term context across sessions.
**Decision:** We will use a deterministic, explicitly version-controlled file approach (`AGENTS.md`, `progress.md`, and the docs in `docs/`) instead of relying on implicit vector-database memory plugins.
**Consequences:** The agent will reliably orient itself on every initialization, but we must be disciplined in pruning `progress.md` to avoid context bloat. Work tracking moved from `tasks.json` to GitHub Issues in ADR 006.

## 002 - CLI Framework
**Context:** Need a fast, typed CLI framework.
**Decision:** Selected `Typer` over `argparse` or `Click`.
**Consequences:** Leverages Python type hints, saving boilerplate and generating automatic help menus.

## 003 - News Aggregation Approach
**Context:** Needed a way to aggregate crypto news without relying on discontinued or paid APIs.
**Decision:** Selected `feedparser` to directly read RSS feeds from major outlets (CoinDesk, Cointelegraph).
**Consequences:** 100% free and zero API keys required, but sources are hardcoded.

## 004 - Sentiment Analysis
**Context:** Needed to derive bullish/bearish intent from headlines to dynamically alter coin selection.
**Decision:** Selected `vaderSentiment` over `TextBlob` or heavier LLM integrations.
**Consequences:** VADER is perfectly tuned for short, social-media-style texts, requires zero external corporas/downloads, and keeps the CLI lightweight and offline-friendly.

## 005 - Local Docker workspace
**Context:** Cloud agents run the stack in a Linux VM with ports 8000/5173. Developers on Windows 11 need the same layout without duplicating cloud-only tooling.
**Decision:** Ship a single Compose service (`workspace`) built from a Python 3.12 + Node 22 image, bind-mount the repo, and publish both ports to the host. Optional Dev Containers reuse that service with `overrideCommand`.
**Consequences:** `docker compose up` on Docker Desktop matches the cloud `/run-fe` ports. File watching needs polling on Windows bind mounts.

## 006 - GitHub Issues and PRs over local task files
**Context:** The Antigravity `tasks.json` queue went stale (including leftover work from an unrelated CLI) and did not give humans a shared backlog or review gate.
**Decision:** Track work in GitHub Issues. Each ticket is a brief summary plus links to markdown docs (the source of truth). Land each ticket on a branch via a pull request. Keep `AGENTS.md` and `docs/` as the agent/product source of truth; keep `progress.md` as a short last-session handoff only.
**Consequences:** Agents pick one open issue (`gh issue list --state open`), branch as `issue-N-short-slug`, and open a PR that says `Closes #N`. CI (pytest + ruff) must pass before merge. Do not commit ticket work directly to `main`.

## 007 - Pick explanations come from the scoring pass
**Context:** Users could not see why a coin was picked. Shipped in #19; the long design spec and implementation plan were removed in #44 (they remain in git history).
**Decision:** `load_coin_scores` returns a per-coin breakdown (base, history, news, RSI, MACD) from the same pass that produces the scores, and `compute_bucket_stats` adds rank and average within the coin's variance bucket. `format_pick_explanation` turns that into a templated paragraph; there is no second ranking path and no LLM. `pick_portfolio` still samples by weight, so the text says a pick was sampled, not that it was the top score.
**Consequences:** CLI and dashboard show the same fields and wording. The spec kept explanations out of `history.json`; since #30 the newest history record stores the full picks (including explanations) so the dashboard can show the last saved portfolio without generating a new one.

## 008 - Opt-in LLM selection mode
**Context:** Selection is score-weighted random sampling. A language model can weigh score, momentum and news together and explain its choice (#73). This narrows ADR 007's "no LLM": that still holds for scoring, explanations' score text and the default mode.
**Decision:** `selection_mode="llm"` runs the same pipeline and quant selection, then asks a model (OpenRouter) to choose from a shortlist. Code checks every answer; one retry, then a typed error with no fallback to quant picks. No weights, because history evaluation does not use them. No SDK: the client uses the standard library.
**Consequences:** Runs need a third-party key and can fail on rate limits or withdrawn free models. LLM picks influence later quant scores through history. The run lock is held during the model call.

## 009 - Portfolio constraints and theme cap
**Context:** The variance split can give a clustered basket (for example a volatile sleeve of only meme coins), and users want to rule coins out or always hold one (#21). The issue left open the scope of the cap, how themes are sourced and what happens when constraints cannot be met.
**Decision:** Settings get `exclude_symbols`, `include_symbols` (base tickers) and `max_per_theme` (0 = off, the default, so existing output is unchanged). Themes come from a small explicit map in `constants.py` (`COIN_THEMES`), seeded from the grouping report; no data vendor. The cap applies per bucket, and unlisted coins have no theme and are never capped. Excluded coins are dropped after the variance split, so the threshold does not move; an always-include coin goes to the bucket its variance gives it and counts toward that bucket. With any constraint set, a bucket that cannot be filled raises `ConstraintError` (API 422, CLI exit 2), past evaluations are still saved and no portfolio is; without constraints the old "fewer picks" behaviour stays. LLM mode gets the same constraints in the prompt and code checks them.
**Consequences:** Coins outside the map are not diversified by the cap; extend `COIN_THEMES` as needed. An always-include coin that lands in a full bucket, or that has no price, is an error rather than a silent swap.

## 010 - Hold winners, replace losers
**Context:** Every run picked a fresh portfolio. Users want to keep the coins that are working and only replace the rest (#22). The issue left open what counts as a winner, which bucket a kept coin goes in and what happens before the last portfolio is evaluated.
**Decision:** An opt-in `hold_winners` setting (off by default; CLI `--hold-winners/--no-hold-winners` for one run; `/run-cli hold` or `fresh`). A winner is a coin of the newest saved portfolio with a return above `HOLD_WINNER_MIN_RETURN` (0%). If the newest record is not evaluated yet, nothing is held and the run picks fresh; an older record is never used instead. Kept coins are re-split by today's variance, come after always-include coins, and must fit the count and theme cap (best return first); excluded or unavailable coins are dropped. In LLM mode held coins are passed as always-include, so the model must keep them.
**Consequences:** A quick re-run (within `MIN_EVALUATION_AGE_SECONDS`) holds nothing. A held coin that moved to the other bucket is kept there and counts toward that bucket. No new error cases: a winner that does not fit is simply replaced.

## 011 - Daily digest is a command, not a daemon
**Context:** An unattended daily run should write history and leave a readable summary (#23). Options were a long-running scheduler inside the app or a command that the OS scheduler runs.
**Decision:** A `digest` command that runs once with the saved settings (quant mode), prints a plain-text one-pager and exits 0 when a portfolio was saved, 1 otherwise. Mock data counts as a failure because nothing is saved. Scheduling is left to Task Scheduler, cron or Compose, documented in the README; email is left for later.
**Consequences:** No process to keep alive and no new dependency. The scheduler must start the command in the repo folder. `run` keeps its interactive output and exit codes.

## 012 - Fixed 7-day score per strategy version
*The verdict bar and the one-hour rule are superseded by ADR 015.*

**Context:** Run-to-run evaluation holds a portfolio from 1 hour to many days, so returns cannot be compared or averaged, and older records have no BTC entry price (#86).
**Decision:** `main.py score` scores every record at the close of the UTC day that contains save time + 7 days, from Binance daily klines, and backfills a missing BTC entry price with the close of the entry day. It is computed on demand and not stored. Each new record carries `strategy_version`; bump `STRATEGY_VERSION` whenever the picker changes. The verdict bar (n >= 30, mean excess > 0, beat rate >= 50%, runs within one hour count as one) is fixed in `constants.py` before any data is seen.
**Consequences:** Daily candles make the real horizon 7 to 8 days for coins (exact entry, day-close exit) and exactly 7 days for a backfilled BTC. Quant and LLM runs share a version but are scored separately since #98: one row and verdict per version and selection mode, with the one-hour rule applied inside each. Records without `selection` are quant, so no migration was needed. Both modes still learn from the same history, so their scores are not fully independent. A 30-day history TTL would leave only about 23 scorable daily runs, so ADR 013 raises it.

## 013 - 90-day history, 30-day learning window
**Context:** With a 30-day history TTL and one run a day, only about 23 records are ever old enough for the 7-day score, so the verdict (n >= 30, ADR 012) stays `insufficient_data` forever (#92).
**Decision:** `HISTORY_TTL_SECONDS` is 90 days. A separate `LEARNING_WINDOW_SECONDS` (30 days) limits which evaluated records feed the history adjustment (`logic.learning_records`), so the longer history does not change the picks. Full records are kept rather than slim ones past the TTL, so `history.json` keeps one record shape.
**Consequences:** About 80 daily runs can be scored at any time; the score is a rolling 90-day view, not all-time. `history.json` and `GET /api/history` grow about threefold (one run a day stays under a few hundred KB).

## 014 - Past picks are scored relative to BTC
*The interval is superseded by ADR 016: `btc_return` and `unpriced` no longer feed the adjustment. The plain average is superseded by ADR 017.*

**Context:** The history adjustment used each past pick's raw price change, so a coin that gained 2% while BTC gained 4% still got a bonus. The learning loop partly rewarded a rising market instead of good picks (#104).
**Decision:** The adjustment per record is `(coin return - btc_return) * 100`, still capped at `MAX_PER_RECORD_ADJUSTMENT` and averaged over the learning window. Records with a missing or null `btc_return` are skipped rather than falling back to raw returns, so the two are never mixed. A coin whose price is missing at evaluation keeps its displayed 0% change but is listed in the record's `unpriced` field and skipped, because the placeholder would otherwise score as the opposite of BTC's move. `STRATEGY_VERSION` is `v4`.
**Consequences:** No migration, because evaluated records already store `btc_return`. The `v4` count towards `SCORE_MIN_RUNS` starts at zero. BTC's own history adjustment is always 0. Records evaluated before `unpriced` existed cannot be told apart from a real 0% change, so their placeholders still count until they leave the 30-day window. Displayed coin changes, hold winners and the 7-day score still use the same returns as before.

## 015 - The score verdict must clear a margin
**Context:** The ADR 012 bar (mean excess > 0, beat rate >= 50%) passed 42% to 46% of simulated strategies with no edge. Several runs on one day counted separately, although their 7-day periods are almost the same (#112).
**Decision:** At most one run per UTC day, strategy version and mode counts: the first one that can be scored. `pass` needs n >= 30, a beat rate of at least 50%, and a mean excess more than `SCORE_MARGIN_ERRORS` (2) standard errors above 0. The standard error treats two runs as correlated by the share of their holding periods they have in common, so 30 daily runs weigh about as much as 4 to 5 separate ones, and 80 about as much as 12. The bar was chosen from simulations only, before any `v4` score was looked at.
**Consequences:** In simulations of daily runs with no edge (20,000 per case; normal, fat-tailed and volatility-clustered returns), the new rule passed at most 4.2% at n = 30 and 2.9% at n = 83 when all runs share the same daily moves, and under 1% when half of the variance is specific to each run. Checking every day from n = 30 until the history is full raises the chance of ever seeing a lucky `pass` to about 10%. With one run a day a verdict takes about 38 days (30 runs plus the last one's 7 to 8 days), well inside the 90-day history; missed days add to that. The price is power: in the worst case, a true mean excess of half the spread of 7-day returns passes only 23% of the time at n = 30 and 42% at n = 83, so `flag` means "not shown to beat BTC", not "worse than BTC". A test repeats a small version of the simulation. The picks do not change, so `STRATEGY_VERSION` stays `v4`.

## 016 - Learn from past picks over a fixed 7 days
**Context:** The history adjustment used each pick's return at the next run, 1 to 39 hours after the save, so samples were not comparable and depended on when the app was run (#108). The replay (#107) compared fixed intervals on the saved history (2026-12-28, 85 records over 36 days). Each cell is the mean rank correlation between the adjustment and the coins' later returns, on the runs that every option could score:

| Interval | Samples at the ±5 cap | 1 day later (31 runs, 9 separate) | 3 days later (27 runs, 4 separate) | 7 days later (18 runs, 2 separate) |
|---|---|---|---|---|
| next run (`v4`) | 12% | +0.04 | +0.05 | +0.09 |
| 6 hours | 6% | +0.04 | +0.05 | +0.15 |
| 12 hours | 13% | +0.02 | +0.04 | +0.08 |
| 24 hours | 21% | +0.01 | +0.06 | +0.12 |
| 48 hours | 33% | +0.00 | +0.02 | +0.00 |
| 72 hours | 43% | +0.01 | +0.05 | +0.03 |
| 7 days | 59% | +0.10 | +0.13 | +0.15 |

**The data does not settle the choice.** 7 days has the highest value in each column, but the columns share the same runs and only 2 to 9 return periods are separate. Correlations of single runs spread by 0.09 to 0.20, more than the gaps between the options, and there is no steady trend from short to long.
**Decision:** `LEARNING_INTERVAL_SECONDS` is 7 days, because that is the horizon `main.py score` judges the picks on (ADR 012), so the loop now learns from the outcome it is judged by. The replay does not speak against it. Returns run from the saved entry price to the close of the hourly candle that contains the 7-day mark, so the real length is 7 days plus at most an hour (daily closes would add up to a day, depending on the time of the save). They are fetched on each run and not stored. A record whose candle has not closed is skipped; a missing price or a failed request skips the sample, never 0%. The run-to-run evaluation shown to the user and hold winners are unchanged. `STRATEGY_VERSION` is `v5`.
**Consequences:** No migration, because the entry prices are already saved; records without a BTC entry price are skipped. The loop reacts later: a pick counts from day 7 to day 30, and a new history has no adjustment for its first week. Each run makes about one more kline request per coin; if they all fail, the picks are made without a history adjustment and a warning is logged. At 7 days 59% of samples hit the ±5 cap, so they say little more than "beat BTC" or "did not"; the cap size is left to #109. A plain `main.py replay` with the new rule gives +0.11 at 1 day (39 runs, 11 separate) and +0.18 at 7 days (26 runs, 3 separate), against +0.05 and +0.10 for the old rule on 2026-12-27; these are different runs, so the two are not a clean comparison. Repeat the replay when there is more history.

## 017 - Few samples count less, and same-hour runs count once
**Context:** The history adjustment was a plain average per coin, so one past result weighed as much as the average of ten, and a quant and an LLM run made minutes apart counted the same coin twice (#109). On the saved history (2026-12-31, 105 records over 39 days) there are 363 samples for 114 coins. 40 coins have only one sample, and 24 samples are same-hour repeats. The replay compared the options below, which were fixed before any result was seen; all of them are listed. K is the number added to the sample count when dividing (0 is the plain average). Each cell is the mean rank correlation with later returns. "History only" ranks the coins that have samples by the history adjustment. "Full score" ranks the whole universe by history + RSI + MACD, rebuilt from 4-hour klines, without news.

| Rule | Average size | History only: 1 day | 3 days | 7 days | Full score: 1 day | 3 days | 7 days |
|---|---|---|---|---|---|---|---|
| plain, cap 5 (`v5`) | 2.84 | +0.09 | +0.11 | +0.18 | +0.03 | +0.05 | +0.09 |
| same-hour runs once, cap 5 | 2.83 | +0.09 | +0.11 | +0.18 | +0.03 | +0.05 | +0.09 |
| K = 2, cap 5 | 1.25 | +0.08 | +0.10 | +0.18 | -0.00 | +0.03 | +0.05 |
| both, K = 1, cap 5 | 1.69 | +0.09 | +0.10 | +0.19 | +0.02 | +0.05 | +0.07 |
| **both, K = 2, cap 5 (`v6`)** | 1.23 | +0.09 | +0.11 | +0.19 | -0.00 | +0.03 | +0.06 |
| both, K = 4, cap 5 | 0.82 | +0.09 | +0.11 | +0.19 | -0.00 | +0.02 | +0.04 |
| both, K = 2, cap 2 | 0.57 | +0.08 | +0.10 | +0.17 | -0.01 | +0.02 | +0.04 |
| both, K = 2, cap 3 | 0.82 | +0.09 | +0.10 | +0.17 | -0.00 | +0.02 | +0.04 |
| both, K = 2, cap 10 | 2.01 | +0.09 | +0.11 | +0.20 | +0.03 | +0.05 | +0.09 |
| both, K = 2, no cap | 3.64 | +0.11 | +0.13 | +0.22 | +0.04 | +0.06 | +0.09 |

The columns use 46, 41 and 32 runs, but only 13, 6 and 3 of their return periods are separate. Correlations of single runs spread by 0.08 to 0.20. RSI and MACD alone (average size 1.0) give -0.00, +0.02 and +0.04.

**The replay does not show that shrinking helps.** For the history adjustment alone, the capped options are too close to tell apart. In the full score the options that give history more weight look slightly better, because RSI and MACD predicted almost nothing in these weeks. That is a hint against a smaller adjustment, but it comes from a few overlapping periods, so it is not evidence either.
**Decision:** The choice rests on reasoning, not on the table.
- **Shrink:** the adjustment is the sum of a coin's samples divided by their count + `LEARNING_SHRINK_SAMPLES` (2). One result says little about a coin, so it should not move the score as much as ten do. 2 was already the value of the replay's `shrunk` variant (#107). With it, one sample adds at most 1.67, less than RSI (2) and more than MACD (1); two samples reach 2.5 and ten reach 4.17.
- **Same-hour runs:** a coin's sample less than `SAME_RUN_SECONDS` (1 hour) after its last counted one is left out, so the earlier run counts. The score and the replay already treat such runs as one.
- **Cap:** `MAX_PER_RECORD_ADJUSTMENT` stays at 5. The adjustment was almost three times the size of RSI and MACD together; shrinking alone brings it to about the same size (1.23 against 1.0), so a lower cap would weaken history twice. 60% of samples are still at the cap (74% would be at 3, 31% at 10). A higher cap would keep more of the size of each result, but it would let one extreme week outweigh RSI (3.33 from one sample at 10), and the hint in its favour is too weak to act on.

`STRATEGY_VERSION` is `v6`.
**Consequences:** No migration. The picker and the replay share `logic.history_adjustments`; the replay's variant is now `plain`, the average without shrinking. Past picks move the scores less than in `v5`, so picks are closer to random within a bucket. The `v6` count towards `SCORE_MIN_RUNS` starts at zero. Repeat the replay when there is more history: if `plain` or a higher cap is clearly ahead over many separate periods, revisit both values.

## 018 - Keep learning from picked coins only
**Context:** Only picked coins get a history adjustment, although each record stores entry prices for its whole universe. Learning from every coin with an entry price would raise the coins with an adjustment from about 57 to 90 of 99 per run (#110). Both options were replayed on the saved history (2027-01-01, 109 records over 40 days) with the `v6` rule (ADR 017); only the coins that give samples differ. Each cell is the mean rank correlation with later returns. The first two views rank the whole universe, with 0 for a coin without samples, as the picker does. "Full score" adds RSI and MACD, rebuilt from 4-hour klines, without news. The difference is all coins minus picks only, ± one standard error corrected for overlapping return periods.

| View | Learn from | 1 day | 3 days | 7 days |
|---|---|---|---|---|
| History only | picks (`v6`) | +0.04 | +0.06 | +0.11 |
| | all coins | +0.08 | +0.07 | +0.06 |
| | difference | +0.035 ± 0.025 | +0.014 ± 0.033 | -0.045 ± 0.041 |
| Full score | picks (`v6`) | -0.01 | +0.01 | +0.06 |
| | all coins | +0.05 | +0.05 | +0.05 |
| | difference | +0.058 ± 0.028 | +0.036 ± 0.034 | -0.010 ± 0.043 |
| History only, coins with a past pick | difference | +0.003 ± 0.021 | -0.024 ± 0.034 | -0.048 ± 0.031 |

The columns use 49, 44 and 35 runs, but only 13, 7 and 3 of their return periods are separate.

The bar was fixed before any result was seen: all coins must be ahead in both whole-universe views at every horizon, and by more than 2 standard errors at 1 day, the horizon with the most separate periods.
**Decision:** All coins do not meet the bar, so the picker does not change and `STRATEGY_VERSION` stays `v6`. At 7 days, the horizon the loop learns from and is judged on (ADR 016), they are behind in both views. At 1 day they are ahead, but only the full score clears 2 standard errors, and narrowly.
**Consequences:** Coins that were never picked keep a history adjustment of 0. This does not show that learning from all coins is worse: three separate 7-day periods cannot settle it, and the 1-day result is a hint in its favour. It is not simply momentum: its rank correlation with the trailing 7-day return is 0.30, and that return predicted nothing here (-0.03 to 0.00). Repeat the comparison with the same bar when there is more history, by giving the replay records whose `portfolio` is every coin in `entry_prices`.
