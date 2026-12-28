import asyncio
import sys

if sys.platform == "win32":
    # Rich prints box-drawing characters; make sure stdout can encode them
    try:
        sys.stdout.reconfigure(encoding='utf-8')
    except Exception:
        pass

import logging
import time
from datetime import datetime
from enum import Enum
from typing import Annotated, Optional

import typer
from rich.console import Console
from rich.markup import escape
from rich.table import Table

from binance_client import get_daily_closes, get_hourly_closes, get_sync_client
from constants import (
    MIN_EVALUATION_AGE_SECONDS,
    PORTFOLIO_COUNT_MAX,
    SCORE_MIN_RUNS,
    STRATEGY_VERSION,
)
from formatting import format_price
from history import load_history
from llm_client import LLMError
from llm_selection import validate_options
from logic import ConstraintError, portfolio_return
from portfolio_service import generate_portfolio
from replay import replay_history
from scoring import PriceFetchError, score_history, verdict
from settings import load_settings, normalize_symbols

logging.basicConfig(level=logging.WARNING)

console = Console()
app = typer.Typer()

def performance_table(title: str, performance: dict) -> Table:
    """Coin and percentage change for one evaluated portfolio, gains green, losses red."""
    table = Table(title=title)
    table.add_column("Coin", style="cyan")
    table.add_column("Change", justify="right")
    for coin, p_change in performance.items():
        color = "green" if p_change > 0 else "red"
        table.add_row(coin.replace("USDT", ""), f"[{color}]{p_change * 100:.2f}%[/{color}]")
    return table

def _signed_percent(value: float) -> str:
    color = "green" if value > 0 else "red"
    return f"[{color}]{value * 100:+.2f}%[/{color}]"


def print_btc_comparison(evaluation: dict) -> None:
    """
    One line comparing a portfolio's average return with holding BTC over the
    same interval. Older records have no ``portfolio_return``, so it is
    recomputed from ``performance``; a missing BTC price prints as unavailable.
    """
    average = evaluation.get("portfolio_return")
    if average is None:
        average = portfolio_return(evaluation.get("performance") or {})
    if average is None:
        return
    btc = evaluation.get("btc_return")
    if btc is None:
        console.print(f"Portfolio {_signed_percent(average)}, BTC: price unavailable")
        return
    diff = (average - btc) * 100
    verdict = "beat" if diff > 0 else "trailed"
    console.print(
        f"Portfolio {_signed_percent(average)} vs BTC {_signed_percent(btc)}: "
        f"{verdict} BTC by {abs(diff):.2f} pts"
    )


class SelectionMode(str, Enum):
    quant = "quant"
    llm = "llm"


class LLMProvider(str, Enum):
    openrouter = "openrouter"


def print_selection(selection: dict) -> None:
    """Model, replaced picks and reasons of an LLM run."""
    def names(coins):
        return escape(", ".join(c.replace("USDT", "") for c in coins) or "none")

    console.print(
        f"Picked by {escape(selection['model'])} ({escape(selection['provider'])}), "
        f"shortlist of {selection['shortlist_size']}, attempts: {selection['attempts']}."
    )
    console.print(f"Quant picks replaced: {names(selection['replaced'])}")
    console.print(f"Added instead: {names(selection['added'])}")
    for coin, reason in selection["reasons"].items():
        console.print(f"[magenta]{escape(coin.replace('USDT', ''))}[/magenta]  {escape(reason)}")


def print_constraints(exclude_symbols, include_symbols, max_per_theme) -> None:
    """One line with the active constraints; nothing when there are none."""
    parts = []
    if exclude_symbols:
        parts.append(f"never {', '.join(exclude_symbols)}")
    if include_symbols:
        parts.append(f"always {', '.join(include_symbols)}")
    if max_per_theme:
        parts.append(f"at most {max_per_theme} per theme in each bucket")
    if parts:
        console.print(f"Constraints: {escape('; '.join(parts))}")


def print_held_winners(held, portfolio_items) -> None:
    """Which picks hold-winners mode kept from the last portfolio, with their gain."""
    if not held:
        console.print(
            "Hold winners: nothing held (the last portfolio is not evaluated yet, "
            "or none of its coins gained), so all picks are new."
        )
        return
    gains = {item["coin"]: item.get("held_return") for item in portfolio_items}
    kept = ", ".join(
        f"{coin.replace('USDT', '')} ({gains[coin] * 100:+.2f}%)"
        if gains.get(coin) is not None else coin.replace("USDT", "")
        for coin in held
    )
    console.print(f"Held from the last portfolio: {escape(kept)}")


async def async_run_portfolio(
    stable_count: int, volatile_count: int, variance_percentile: float, **selection_options
):
    console.print("Checking for previous portfolios to evaluate...")
    print_constraints(
        selection_options.get("exclude_symbols"),
        selection_options.get("include_symbols"),
        selection_options.get("max_per_theme"),
    )

    result = await generate_portfolio(
        stable_count=stable_count,
        volatile_count=volatile_count,
        variance_percentile=variance_percentile,
        **selection_options,
    )

    if "error" in result:
        console.print(f"[bold red]{result['error']}[/bold red]")
        return

    is_mock = result.get("mock", False)
    if is_mock:
        console.print(
            "[bold red]Binance is unavailable: this run uses mock market data.[/bold red] "
            "The picks below are placeholders and were not saved to history."
        )

    # Display evaluation results
    evaluation_results = result.get("evaluation_results", [])
    if evaluation_results:
        console.print(f"Evaluated {len(evaluation_results)} past portfolio(s).")
        for res in evaluation_results:
            table = performance_table("Past Portfolio Performance", res["performance"])
            console.print(table)
            print_btc_comparison(res)
    elif is_mock:
        console.print("Past portfolios are not evaluated against mock prices.")
    elif not result.get("held_evaluations"):
        console.print("No unevaluated past portfolios found.")

    held = result.get("held_evaluations", 0)
    if held and not is_mock:
        console.print(
            f"{held} recent portfolio(s) are less than {MIN_EVALUATION_AGE_SECONDS // 60} minutes old "
            "and will be evaluated on a later run."
        )

    console.print("\n[bold yellow]Fetching latest crypto news and market data concurrently...[/bold yellow]")

    # Display news
    news_items = result.get("news", [])
    if news_items:
        news_table = Table(title="Top Crypto Headlines")
        news_table.add_column("Source", style="cyan")
        news_table.add_column("Headline", style="white")
        news_table.add_column("Link", style="blue")

        for item in news_items:
            news_table.add_row(item["source"], item["title"], item["link"])
        console.print(news_table)

        impacts = result.get("sentiment_impacts", [])
        if impacts:
            console.print("\n[bold yellow]Analyzing news sentiment...[/bold yellow]")
            impact_table = Table(title="News Sentiment Impact")
            impact_table.add_column("Coin", style="magenta")
            impact_table.add_column("Headline Snippet", style="white")
            impact_table.add_column("Sentiment", style="cyan")
            impact_table.add_column("Score Adj.", justify="right")

            for imp in impacts:
                color = "green" if imp["adjustment"] > 0 else "red"
                adj_str = f"[{color}]{imp['adjustment']:+.2f}[/{color}]"
                snippet = imp["headline"][:45] + "..." if len(imp["headline"]) > 45 else imp["headline"]
                impact_table.add_row(imp["coin"].replace("USDT", ""), snippet, imp["sentiment"], adj_str)
            console.print(impact_table)
    else:
        console.print("No news available right now.")

    console.print("\n[bold yellow]Generating new portfolio...[/bold yellow]")

    # Display recommended portfolio
    portfolio_items = result["portfolio"]

    p_table = Table(title="Recommended Portfolio")
    p_table.add_column("Coin", style="magenta")
    p_table.add_column("Type", style="cyan")
    p_table.add_column("Theme")
    p_table.add_column("Entry Price", justify="right")
    p_table.add_column("Heuristic Score", justify="right")

    for item in portfolio_items:
        p_table.add_row(
            item["display_name"],
            item["type"],
            item.get("theme") or "-",
            format_price(item["price"]),
            f"{item['score']:.2f}",
        )

    console.print(p_table)
    if "held_winners" in result:
        print_held_winners(result["held_winners"], portfolio_items)
    if result.get("selection"):
        console.print("\n[bold yellow]LLM selection[/bold yellow]")
        print_selection(result["selection"])
    console.print("\n[bold yellow]Why these picks[/bold yellow]")
    for item in portfolio_items:
        explanation = item.get("explanation") or {}
        summary = explanation.get("summary")
        if not summary:
            continue
        console.print(f"[magenta]{escape(str(item['display_name']))}[/magenta]  {escape(summary)}")
    if is_mock:
        console.print("\n[bold yellow]Done (mock data). Run again once Binance is reachable to get real picks.[/bold yellow]")
    else:
        console.print("\n[bold green]Done! Run again later to evaluate these picks and get a new portfolio.[/bold green]")

@app.command(name="run")
def run_portfolio(
    stable: Optional[int] = typer.Option(
        None, min=1, max=PORTFOLIO_COUNT_MAX,
        help="Number of stable coins to pick (default: saved settings)",
    ),
    volatile: Optional[int] = typer.Option(
        None, min=1, max=PORTFOLIO_COUNT_MAX,
        help="Number of volatile coins to pick (default: saved settings)",
    ),
    variance_percentile: Optional[float] = typer.Option(
        None,
        help="Percent of coins, lowest variance first, that form the stable bucket; "
             "above 0 and below 100 (default: saved settings)",
    ),
    selection_mode: Annotated[
        SelectionMode,
        typer.Option(help="Who picks the coins: the score-based sampler or a language model"),
    ] = SelectionMode.quant,
    llm_provider: Annotated[
        LLMProvider, typer.Option(help="Used in llm mode")
    ] = LLMProvider.openrouter,
    llm_model: Annotated[
        Optional[str], typer.Option(help="Model id that overrides the default (llm mode)")
    ] = None,
    exclude: Annotated[
        Optional[list[str]],
        typer.Option(help="Coin never to pick, e.g. DOGE; repeat or comma-separate (default: saved settings)"),
    ] = None,
    include: Annotated[
        Optional[list[str]],
        typer.Option(help="Coin always to pick, e.g. BTC; repeat or comma-separate (default: saved settings)"),
    ] = None,
    max_per_theme: Annotated[
        Optional[int],
        typer.Option(
            min=0, max=PORTFOLIO_COUNT_MAX,
            help="Most picks of one theme (e.g. Meme) per bucket; 0 = no cap (default: saved settings)",
        ),
    ] = None,
    hold_winners: Annotated[
        Optional[bool],
        typer.Option(
            "--hold-winners/--no-hold-winners",
            help="Keep the last portfolio's coins that gained and replace only the rest "
                 "(default: saved settings, off)",
        ),
    ] = None,
):
    """
    Evaluates the previous portfolio (if any) and generates a new portfolio of coins.

    Options that are left out use the saved settings in settings.json, which the
    dashboard also uses. Options given here apply to this run only; they are not saved.
    """
    if variance_percentile is not None and not 0 < variance_percentile < 100:
        raise typer.BadParameter(
            "must be above 0 and below 100", param_hint="--variance-percentile"
        )

    try:
        validate_options(selection_mode.value, llm_provider.value, llm_model)
    except ValueError as e:
        raise typer.BadParameter(str(e)) from None

    settings = load_settings()
    try:
        exclude_symbols = normalize_symbols(exclude) if exclude is not None else settings.exclude_symbols
        include_symbols = normalize_symbols(include) if include is not None else settings.include_symbols
    except ValueError as e:
        raise typer.BadParameter(str(e), param_hint="--exclude/--include") from None
    overlap = [symbol for symbol in include_symbols if symbol in exclude_symbols]
    if overlap:
        raise typer.BadParameter(
            f"cannot both exclude and always include: {', '.join(overlap)}",
            param_hint="--exclude/--include",
        )

    console.print("[bold blue]Starting Crypto Portfolio Generator...[/bold blue]")
    try:
        asyncio.run(async_run_portfolio(
            stable_count=stable if stable is not None else settings.stable_count,
            volatile_count=volatile if volatile is not None else settings.volatile_count,
            variance_percentile=(
                variance_percentile
                if variance_percentile is not None
                else settings.variance_percentile
            ),
            selection_mode=selection_mode.value,
            llm_provider=llm_provider.value,
            llm_model=llm_model,
            exclude_symbols=exclude_symbols,
            include_symbols=include_symbols,
            max_per_theme=max_per_theme if max_per_theme is not None else settings.max_per_theme,
            hold_winners=hold_winners if hold_winners is not None else settings.hold_winners,
        ))
    except LLMError as e:
        console.print(f"[bold red]{e.code}:[/bold red] {escape(e.message)}")
        raise typer.Exit(code=2) from None
    except ConstraintError as e:
        console.print(f"[bold red]Constraints cannot be met:[/bold red] {escape(str(e))}")
        raise typer.Exit(code=2) from None

def _percent(value: float) -> str:
    return f"{value * 100:+.2f}%"


def _when(timestamp: float) -> str:
    return datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d %H:%M")


def format_digest(result: dict, now: float) -> list[str]:
    """
    Plain-text one-pager of a run for unattended use (logs, mail): the previous
    portfolio's result vs BTC, then the new picks. No colours or tables.
    """
    lines = [f"Daily Coin digest, {_when(now)}", ""]

    evaluations = result.get("evaluation_results", [])
    for evaluation in evaluations:
        average = evaluation.get("portfolio_return")
        if average is None:
            average = portfolio_return(evaluation.get("performance") or {})
        summary = f"Previous portfolio from {_when(evaluation['timestamp'])}:"
        if average is not None:
            summary += f" {_percent(average)}"
            btc = evaluation.get("btc_return")
            if btc is None:
                summary += ", BTC price unavailable"
            else:
                verdict = "beat" if average > btc else "trailed"
                summary += f" vs BTC {_percent(btc)} ({verdict} BTC by {abs(average - btc) * 100:.2f} pts)"
        lines.append(summary)
        performance = evaluation.get("performance") or {}
        if performance:
            lines.append("  " + " | ".join(
                f"{coin.replace('USDT', '')} {_percent(change)}" for coin, change in performance.items()
            ))
    if not evaluations:
        held = result.get("held_evaluations", 0)
        if held:
            lines.append(
                f"Previous portfolio: not evaluated yet ({held} less than "
                f"{MIN_EVALUATION_AGE_SECONDS // 60} minutes old)."
            )
        else:
            lines.append("Previous portfolio: none to evaluate.")

    portfolio = result.get("portfolio", [])
    stable = sum(1 for item in portfolio if item["type"] == "Stable")
    lines += ["", f"New portfolio ({stable} stable, {len(portfolio) - stable} volatile), saved to history:"]
    for item in portfolio:
        row = (
            f"  {item['display_name']:<8} {item['type']:<9} {format_price(item['price']):>16}"
            f"  score {item['score']:5.2f}"
        )
        if item.get("held_return") is not None:
            row += f"  held ({_percent(item['held_return'])})"
        lines.append(row)
    if result.get("held_winners") == []:
        lines.append("Hold winners: nothing held, so all picks are new.")
    return lines


@app.command(name="digest")
def daily_digest():
    """
    Unattended daily run for cron or Task Scheduler: evaluates the previous
    portfolio, saves a new one with the saved settings, and prints a plain-text
    one-pager. Exits 0 when a portfolio was saved and 1 on any failure (including
    mock data, which is not saved).
    """
    settings = load_settings()
    try:
        result = asyncio.run(generate_portfolio(
            stable_count=settings.stable_count,
            volatile_count=settings.volatile_count,
            variance_percentile=settings.variance_percentile,
            exclude_symbols=settings.exclude_symbols,
            include_symbols=settings.include_symbols,
            max_per_theme=settings.max_per_theme,
            hold_winners=settings.hold_winners,
        ))
    except Exception as e:  # an unattended run reports every failure as exit 1
        typer.echo(f"Daily Coin digest failed: {e}", err=True)
        raise typer.Exit(code=1) from None

    if "error" in result:
        typer.echo(f"Daily Coin digest failed: {result['error']}", err=True)
        raise typer.Exit(code=1)
    if result.get("mock"):
        typer.echo(
            "Daily Coin digest failed: Binance is unavailable, so the run used mock data "
            "and saved nothing.",
            err=True,
        )
        raise typer.Exit(code=1)

    typer.echo("\n".join(format_digest(result, time.time())))


@app.command(name="history")
def show_history():
    """
    Shows the performance of all past evaluated portfolios.
    """
    history = load_history()
    evaluated = [r for r in history if r.get("evaluated") and "performance" in r]
    
    if not evaluated:
        console.print("No evaluated past portfolios found.")
        return
        
    for record in evaluated:
        dt = datetime.fromtimestamp(record["timestamp"]).strftime('%Y-%m-%d %H:%M:%S')
        table = performance_table(f"Portfolio from {dt}", record["performance"])
        console.print(table)
        print_btc_comparison(record)
        if record.get("selection"):
            print_selection(record["selection"])
        console.print("")
def _day(timestamp: float | None) -> str:
    return "-" if timestamp is None else datetime.fromtimestamp(timestamp).strftime("%Y-%m-%d")


def format_scores(scores) -> list[str]:
    """Plain-text table: one row per strategy version and mode, then a verdict line per mode."""
    header = f"{'version':<12} {'mode':<5} {'n':>4} {'mean excess':>12} {'margin':>8} {'beat BTC':>9}  {'date range':<23} {'pending':>7} {'no price':>8}  verdict"
    lines = ["7-day score vs BTC (one row per strategy version and selection mode)", "", header]
    for s in scores:
        excess = "-" if s.mean_excess is None else _percent(s.mean_excess)
        margin = "-" if s.margin is None else f"{s.margin * 100:.2f}%"
        beat = "-" if s.beat_rate is None else f"{s.beat_rate * 100:.0f}%"
        dates = f"{_day(s.first)} to {_day(s.last)}" if s.n else "-"
        lines.append(
            f"{s.version:<12} {s.mode:<5} {s.n:>4} {excess:>12} {margin:>8} {beat:>9}  {dates:<23} {s.pending:>7} {s.unscorable:>8}  {verdict(s)}"
        )
    lines.append("")
    for s in scores:
        if s.version != STRATEGY_VERSION:
            continue
        reason = {
            "insufficient_data": f"n={s.n} < {SCORE_MIN_RUNS} seven-day scores, one per UTC day",
            "pass": "mean excess > margin and beats BTC in >= 50% of runs",
            "flag": "mean excess <= margin or beats BTC in < 50% of runs",
        }[verdict(s)]
        lines.append(f"Verdict ({s.version} {s.mode}): {verdict(s)} ({reason})")
    return lines


@app.command(name="score")
def score_strategy():
    """
    Scores every saved portfolio against BTC at a fixed 7-day horizon (Binance
    daily klines) and prints n, mean excess return, the margin it must clear,
    beat rate and date range per strategy version and selection mode, then a
    verdict per mode for the current version.
    """
    if get_sync_client() is None:
        typer.echo("Scoring needs Binance daily klines, and Binance is unavailable.", err=True)
        raise typer.Exit(code=1)
    try:
        scores = score_history(load_history(), get_daily_closes, time.time())
    except PriceFetchError as e:
        typer.echo(f"Scoring failed: {e}.", err=True)
        raise typer.Exit(code=1) from None
    typer.echo("\n".join(format_scores(scores)))


def format_replay(scores, failed) -> list[str]:
    """Plain-text table: one row per horizon and learning rule."""
    lines = [
        "Does the history adjustment predict later returns? (rank correlation: 1 perfect, 0 none)",
        "",
        f"{'horizon':<8} {'rule':<8} {'runs':>4} {'separate':>8} {'mean corr':>9} {'positive':>8} "
        f"{'avg coins':>9} {'pending':>7} {'skipped':>7}",
    ]
    for s in scores:
        correlation = "-" if s.mean_correlation is None else f"{s.mean_correlation:+.3f}"
        positive = "-" if s.positive_rate is None else f"{s.positive_rate * 100:.0f}%"
        coins = "-" if s.mean_coins is None else f"{s.mean_coins:.0f}"
        lines.append(
            f"{s.horizon_seconds // 86400:>2} d     {s.rule:<8} {s.n:>4} {s.independent:>8} {correlation:>9} "
            f"{positive:>8} {coins:>9} {s.pending:>7} {s.skipped:>7}"
        )
    lines += [
        "",
        "Runs are not independent samples: their return periods and learning records overlap.",
        "'separate' is how many runs are left when the return periods may not overlap.",
    ]
    if failed:
        names = ", ".join(coin.replace("USDT", "") for coin in failed)
        lines.append(f"Left out, klines failed: {names}")
    return lines


@app.command(name="replay")
def replay_learning():
    """
    Checks whether the history adjustment predicted later returns: rebuilds it for
    every saved run from what was known then and compares it with the coins' returns
    after 1 and 7 days (Binance daily klines), next to variant rules. Read-only.
    """
    if get_sync_client() is None:
        typer.echo("The replay needs Binance daily klines, and Binance is unavailable.", err=True)
        raise typer.Exit(code=1)
    try:
        scores, failed = replay_history(
            load_history(), get_daily_closes,
            lambda ranges: asyncio.run(get_hourly_closes(ranges)), time.time(),
        )
    except PriceFetchError as e:
        typer.echo(f"Replay failed: {e}.", err=True)
        raise typer.Exit(code=1) from None
    typer.echo("\n".join(format_replay(scores, failed)))


@app.command(name="serve")
def serve_api(
    host: str = typer.Option("127.0.0.1", help="Host to bind the server to"),
    port: int = typer.Option(8000, help="Port to bind the server to"),
    reload: bool = typer.Option(False, "--reload/--no-reload", help="Restart on code changes (development)"),
):
    """
    Starts the FastAPI backend server.
    """
    import uvicorn
    console.print(f"[bold green]Starting Daily Coin API Server on http://{host}:{port}...[/bold green]")
    uvicorn.run("server:app", host=host, port=port, reload=reload)

if __name__ == "__main__":
    app()
