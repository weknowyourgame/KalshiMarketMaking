"""Command line: ``kmm backtest | paper | live | calibrate``."""

from __future__ import annotations

import argparse
import asyncio
import logging
import sys
from datetime import datetime
from pathlib import Path

from kmm import __version__

DESCRIPTION = """\
kmm quotes two-sided markets on Kalshi's S&P 500 daily-close band contracts.

Each band ("SPX closes between L and U") is priced with a Cauchy distribution of the
relative return to the close, whose scale shrinks as gamma * seconds_left ** exponent.
Quotes sit around that fair value (default: fair-1 / fair+2 cents, 10 lots), are skewed
by round(position / 10) cents to shed inventory, and never cross the book. The same
pricing and quoting code runs in every mode:

  backtest   replay recorded days (data/*.csv) through a queue-position fill model
  paper      live Kalshi order book + SPX feed, orders filled locally, nothing sent
  live       orders sent to Kalshi; the DEMO environment unless you pass
             --env prod --live --i-understand
  calibrate  refit gamma and the time exponent from recorded SPX ticks

Configuration comes from KMM_* environment variables or a .env file (see .env.example):
Kalshi API key id and private key path, Schwab app credentials for SPX quotes, and risk
limits (max position, max open orders, daily loss stop, stale-data timeout).

Limits: three recorded days are not evidence of profitability. The backtest ignores
fees and our market impact, and its fills are a model. Paper fills only happen when the
public book crosses a quote.
"""

EPILOG = """\
examples:
  kmm backtest                                   all days in data/, default profile
  kmm backtest --profile reference --latency 0   reference-profile regression run
  kmm backtest data/apr-13-combined.csv --latency 0.25 --out runs/bt
  kmm calibrate data/*.csv
  kmm paper --duration 600                       needs KMM_KALSHI_* and KMM_SCHWAB_*
  kmm live                                       demo environment
"""


def _add_strategy_args(p: argparse.ArgumentParser) -> None:
    p.add_argument("--profile", default=None, help="strategy profile: default | reference")
    p.add_argument("--gamma", type=float, default=None, help="Cauchy scale constant")
    p.add_argument("--exponent", type=float, default=None, help="time exponent of the scale")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="kmm",
        description=DESCRIPTION,
        epilog=EPILOG,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("--version", action="version", version=f"kmm {__version__}")
    parser.add_argument("--log-level", default="INFO")
    sub = parser.add_subparsers(dest="command", required=True)

    bt = sub.add_parser(
        "backtest",
        help="replay recorded days",
        description="Replay recorded days through the strategy and a simulated exchange. "
        "The band defaults to the --band-width band containing the first SPX tick and the "
        "close to 16:00 New York time on that day.",
    )
    bt.add_argument("files", nargs="*", type=Path, help="recorded day CSVs (default data/*.csv)")
    bt.add_argument("--data-dir", type=Path, default=Path("data"))
    bt.add_argument("--latency", type=float, default=0.0, help="order latency in seconds")
    bt.add_argument("--band-width", type=int, default=50)
    bt.add_argument("--lower", type=float, default=None)
    bt.add_argument("--upper", type=float, default=None)
    bt.add_argument("--out", type=Path, default=None, help="write timeline/fills CSVs here")
    _add_strategy_args(bt)

    for name, help_ in (
        ("paper", "trade the live book with locally simulated fills"),
        ("live", "send orders to Kalshi (demo unless --env prod --live --i-understand)"),
    ):
        p = sub.add_parser(name, help=help_, description=help_)
        p.add_argument("--env", choices=["demo", "prod"], default=None)
        p.add_argument(
            "--spx-replay",
            type=Path,
            default=None,
            help="replay SPX ticks from a CSV instead of Schwab (testing only)",
        )
        p.add_argument("--duration", type=float, default=None, help="stop after N seconds")
        p.add_argument("--series", default=None, help="series ticker (default KXINX)")
        _add_strategy_args(p)
        if name == "live":
            p.add_argument("--live", action="store_true", help="required for --env prod")
            p.add_argument(
                "--i-understand",
                action="store_true",
                help="required for --env prod: real money is at risk",
            )

    cal = sub.add_parser(
        "calibrate",
        help="refit gamma and the time exponent",
        description="Fit the Cauchy scale model to SPX returns-to-close in recorded days "
        "and write a JSON report.",
    )
    cal.add_argument("files", nargs="*", type=Path)
    cal.add_argument("--data-dir", type=Path, default=Path("data"))
    cal.add_argument("--report", type=Path, default=Path("runs/calibration.json"))
    cal.add_argument("--step", type=float, default=60.0, help="sampling step in seconds")
    return parser


def _pricing(args: argparse.Namespace, settings=None):
    from kmm.model.pricing import PricingParams

    gamma = args.gamma if args.gamma is not None else (settings.gamma if settings else None)
    exponent = (
        args.exponent if args.exponent is not None else (settings.exponent if settings else None)
    )
    base = PricingParams()
    return PricingParams(
        gamma=gamma if gamma is not None else base.gamma,
        exponent=exponent if exponent is not None else base.exponent,
    )


def _files(args: argparse.Namespace) -> list[Path]:
    files = args.files or sorted(args.data_dir.glob("*.csv"))
    if not files:
        raise SystemExit(f"no CSV files given and none found in {args.data_dir}")
    return files


def cmd_backtest(args: argparse.Namespace) -> int:
    from kmm.clock import ny_date, session_close
    from kmm.sim.backtest import default_band, run_backtest
    from kmm.sim.data import SpotTick, load_events

    profile = args.profile or "default"
    pricing = _pricing(args)
    print(
        f"profile={profile} latency={args.latency}s gamma={pricing.gamma} "
        f"exponent={pricing.exponent}"
    )
    print(f"{'day':<12}{'band':>13}{'pnl $':>10}{'pos':>6}{'fills':>7}{'contracts':>11}  settled")
    total = 0.0
    for path in _files(args):
        events = load_events(path)
        first = next(e for e in events if isinstance(e, SpotTick))
        lower, upper = default_band(first.price, args.band_width)
        lower = args.lower if args.lower is not None else lower
        upper = args.upper if args.upper is not None else upper
        day = ny_date(first.ts)
        r = run_backtest(
            events,
            lower=lower,
            upper=upper,
            close_ts=session_close(day).timestamp(),
            profile=profile,
            pricing=pricing,
            latency=args.latency,
        )
        total += r.final_pnl
        band = f"{lower:g}-{upper:g}"
        print(
            f"{day!s:<12}{band:>13}{r.final_pnl:>10.2f}{r.final_position:>6}"
            f"{len(r.fills):>7}{r.contracts_traded:>11}  {'YES' if r.resolved_yes else 'NO'}"
        )
        if args.out:
            args.out.mkdir(parents=True, exist_ok=True)
            r.write_timeline(args.out / f"{path.stem}-timeline.csv")
            r.write_fills(args.out / f"{path.stem}-fills.csv")
    print(f"{'total':<25}{total:>10.2f}")
    return 0


def check_live_flags(args: argparse.Namespace, env: str) -> None:
    if env == "prod" and not (
        getattr(args, "live", False) and getattr(args, "i_understand", False)
    ):
        raise SystemExit("refusing to trade on Kalshi production without --live --i-understand")


async def _trade(args: argparse.Namespace, live: bool) -> int:
    from kmm.clock import ny_date
    from kmm.config import HOSTS, KalshiEnv, Settings
    from kmm.engine import Engine, FillsCsv
    from kmm.feeds.replay import ReplayFeed
    from kmm.feeds.schwab import SchwabFeed
    from kmm.kalshi.auth import KalshiSigner
    from kmm.kalshi.rest import KalshiRest
    from kmm.kalshi.ws import KalshiWebSocket
    from kmm.logs import setup_logging
    from kmm.markets import discover_market
    from kmm.model.quoting import PROFILES
    from kmm.oms import OrderManager, RiskLimits
    from kmm.sim.paper import PaperBroker

    settings = Settings()
    env = KalshiEnv(args.env) if args.env else settings.kalshi_env
    if live:
        check_live_flags(args, env.value)
    run_dir = settings.run_dir / f"{datetime.now():%Y%m%d-%H%M%S}-{args.command}-{env.value}"
    setup_logging(args.log_level, run_dir / "log.jsonl")
    log = logging.getLogger("kmm")

    if not (settings.kalshi_key_id and settings.kalshi_private_key_path):
        raise SystemExit("KMM_KALSHI_KEY_ID and KMM_KALSHI_PRIVATE_KEY_PATH are required")
    signer = KalshiSigner.from_file(settings.kalshi_key_id, settings.kalshi_private_key_path)
    rest = KalshiRest(env, signer, allow_prod=live and env is KalshiEnv.PROD)

    if args.spx_replay:
        spx = ReplayFeed.from_csv(args.spx_replay, speed=1.0)
    else:
        if not (
            settings.schwab_app_key and settings.schwab_app_secret and settings.schwab_refresh_token
        ):
            raise SystemExit("KMM_SCHWAB_* credentials are required (or pass --spx-replay)")
        spx = SchwabFeed(
            settings.schwab_app_key.get_secret_value(),
            settings.schwab_app_secret.get_secret_value(),
            settings.schwab_refresh_token.get_secret_value(),
            symbol=settings.spx_symbol,
            poll_seconds=settings.spx_poll_seconds,
        )

    first = await anext(spx.ticks())
    market = await discover_market(
        rest, args.series or settings.series_ticker, first.price, ny_date(first.ts)
    )
    log.info("quoting %s [%s, %s]", market.ticker, market.lower, market.upper)
    ws = KalshiWebSocket(HOSTS[env][1], signer, [market.ticker], subscribe_fills=live)
    paper = None if live else PaperBroker(market.ticker)
    limits = RiskLimits(
        max_position=settings.max_position,
        max_open_orders=settings.max_open_orders,
        daily_loss_limit=settings.daily_loss_limit,
        stale_seconds=settings.stale_seconds,
    )
    oms = OrderManager(paper or rest, market.ticker, limits)
    fills = FillsCsv(run_dir / "fills.csv")
    oms.on_fill = fills
    engine = Engine(
        market=market,
        spx=spx,
        ws=ws,
        oms=oms,
        profile=PROFILES[args.profile or settings.profile],
        pricing=_pricing(args, settings),
        stale_seconds=settings.stale_seconds,
        paper=paper,
    )
    try:
        stats = await engine.run(max_seconds=args.duration)
    finally:
        fills.close()
        await ws.close()
        await rest.aclose()
    log.info("done: %s, position %d, pnl %.2f", stats.stop_reason, oms.position, oms.pnl)
    return 0


def cmd_calibrate(args: argparse.Namespace) -> int:
    from kmm.calibrate import calibrate_files

    report = calibrate_files(_files(args), step=args.step)
    args.report.parent.mkdir(parents=True, exist_ok=True)
    args.report.write_text(report.to_json())
    print(report.summary())
    print(f"report written to {args.report}")
    return 0


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    logging.basicConfig(level=args.log_level.upper(), format="%(levelname)s %(name)s: %(message)s")
    if args.command == "backtest":
        return cmd_backtest(args)
    if args.command == "calibrate":
        return cmd_calibrate(args)
    try:
        return asyncio.run(_trade(args, live=args.command == "live"))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
