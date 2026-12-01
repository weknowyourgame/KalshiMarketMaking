"""Pure quoting: fair value + inventory + top of book -> two-sided quote.

All prices are integer cents on the YES contract in conventional bid/ask terms (an ask at
``a`` is a NO buy at ``100 - a``). The function is pure so the backtest, paper and live
modes all quote through exactly this code.

Rules (pinned by ``tests/test_quoting_golden.py``):

* centre ``c = round(fair * 100)``; bid ``c + bid_offset``, ask ``c + ask_offset``
  (default -1/+2);
* size ``min(size, position_limit -/+ position)`` per side, floored at 0;
* skew both sides by ``round(|position| / skew_divisor)``: down when long, up when short;
* clamp so the quote does not cross the book (see ``ClampMode``).

Python's ``round`` (banker's rounding) is used deliberately and is part of the contract.
"""

from __future__ import annotations

from dataclasses import dataclass, replace
from enum import StrEnum


class ClampMode(StrEnum):
    ALWAYS = "always"
    """Never cross: bid >= best ask -> best ask - 1, ask <= best bid -> best bid + 1."""
    NEVER = "never"
    """Leave crossing quotes alone (``reference`` profile on book updates)."""
    UNLESS_REDUCING = "unless_reducing"
    """Clamp, except let a side cross when it reduces a position of at least
    ``reduce_threshold`` contracts (``reference`` profile on SPX updates)."""


@dataclass(frozen=True, slots=True)
class QuoteParams:
    bid_offset: int = -1
    ask_offset: int = 2
    size: int = 10
    position_limit: int = 30
    skew_divisor: int = 10
    clamp: ClampMode = ClampMode.ALWAYS
    reduce_threshold: int = 20

    def __post_init__(self) -> None:
        if self.skew_divisor <= 0:
            raise ValueError("skew_divisor must be positive")
        if self.size < 0 or self.position_limit < 0:
            raise ValueError("size and position_limit must be non-negative")
        if self.bid_offset > self.ask_offset:
            raise ValueError("bid_offset must be <= ask_offset")


@dataclass(frozen=True, slots=True)
class Quotes:
    bid: int
    bid_size: int
    ask: int
    ask_size: int


def skew(position: int, divisor: int) -> int:
    """Signed price shift applied to both sides: negative when long, positive when short."""
    if position > 0:
        return -round(position / divisor)
    if position < 0:
        return round(-position / divisor)
    return 0


def quote(
    fair: float,
    position: int,
    best_bid: int | None,
    best_ask: int | None,
    params: QuoteParams = QuoteParams(),
) -> Quotes:
    """Compute the desired two-sided quote.

    ``fair`` is a probability in [0, 1]. ``best_bid``/``best_ask`` are the market's top of
    book in cents (``None`` = empty side; treated as 0 / 100). Returned
    prices may fall outside 1..99; callers (OMS / sim exchange) decide what to do with them,
    the OMS skips prices that cannot be posted.
    """
    centre = round(fair * 100)
    bid = centre + params.bid_offset
    ask = centre + params.ask_offset

    bid_size = max(0, min(params.size, params.position_limit - position))
    ask_size = max(0, min(params.size, params.position_limit + position))

    shift = skew(position, params.skew_divisor)
    bid += shift
    ask += shift

    bb = 0 if best_bid is None else best_bid
    ba = 100 if best_ask is None else best_ask

    match params.clamp:
        case ClampMode.ALWAYS:
            if bid >= ba:
                bid = ba - 1
            if ask <= bb:
                ask = bb + 1
        case ClampMode.UNLESS_REDUCING:
            if bid >= ba and position > -params.reduce_threshold:
                bid = ba - 1
            if ask <= bb and position < params.reduce_threshold:
                ask = bb + 1
        case ClampMode.NEVER:
            pass

    return Quotes(bid=bid, bid_size=bid_size, ask=ask, ask_size=ask_size)


@dataclass(frozen=True, slots=True)
class StrategyProfile:
    """Which ``QuoteParams`` to use for each kind of requote trigger.

    ``default`` uses one parameter set for every trigger and every mode. ``reference`` is a
    tighter, larger-limit variant that quotes differently on SPX ticks than on book updates;
    it exists so backtests can be compared against the reference P&L values.
    """

    name: str
    on_spot: QuoteParams
    on_book: QuoteParams
    require_two_sided_book: bool = False

    def with_params(self, **changes: object) -> StrategyProfile:
        return replace(
            self,
            on_spot=replace(self.on_spot, **changes),  # type: ignore[arg-type]
            on_book=replace(self.on_book, **changes),  # type: ignore[arg-type]
        )


DEFAULT_PARAMS = QuoteParams()
REFERENCE_SPOT = QuoteParams(ask_offset=1, position_limit=40, clamp=ClampMode.UNLESS_REDUCING)
REFERENCE_BOOK = QuoteParams(ask_offset=1, position_limit=40, clamp=ClampMode.NEVER)

PROFILES: dict[str, StrategyProfile] = {
    "default": StrategyProfile("default", on_spot=DEFAULT_PARAMS, on_book=DEFAULT_PARAMS),
    "reference": StrategyProfile(
        "reference", on_spot=REFERENCE_SPOT, on_book=REFERENCE_BOOK, require_two_sided_book=True
    ),
}
