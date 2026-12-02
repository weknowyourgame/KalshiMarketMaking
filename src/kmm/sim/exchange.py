"""Simulated exchange: replays a recorded book and fills our orders by queue position.

The bot holds at most one resting order per side. Historical book events are applied to the
same book our orders sit in; an aggressive historical order that walks through our price
level fills us once the volume ahead of us (our queue position) has traded.

These mechanics are the reference fill model and are kept operation-for-operation so that,
with zero latency, backtest P&L equals the reference values in ``tests/test_backtest.py``.
Known simplifications, documented rather than fixed so results stay comparable:

* our orders have no market impact beyond the volume they add to a level;
* our queue position only advances when a single aggressive order reaches our level, and
  historical cancels never reduce it;
* re-submitting an unchanged order adds its size to the level again;
* our own bid and ask can trade against each other;
* exchange fees are not charged.

Latency (``SimExchange.latency``) delays every order action: an order sent at ``t`` reaches
the book at the first replayed event at or after ``t + latency``.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass, field

from kmm.book import OrderBook, Side


@dataclass
class BotOrder:
    price: int = 0
    quantity: int = 0
    queue: int = 0


@dataclass(frozen=True, slots=True)
class Fill:
    ts: float
    side: Side  # BID = we bought YES, ASK = we sold YES (bought NO)
    price: int
    count: int
    resting: bool  # True = our resting order was hit; False = we crossed the book


@dataclass
class Account:
    """Contract inventory and cost, settled against the band at the current spot."""

    yes: int = 0
    no: int = 0
    yes_cost: float = 0.0
    no_cost: float = 0.0

    @property
    def position(self) -> int:
        return self.yes - self.no

    def pnl(self, in_band: bool) -> float:
        if in_band:
            return (self.yes - self.yes_cost) - self.no_cost
        return (self.no - self.no_cost) - self.yes_cost


@dataclass
class _Pending:
    due: float
    side: Side
    price: int
    quantity: int


@dataclass
class SimExchange:
    band_low: float
    band_high: float
    latency: float = 0.0
    book: OrderBook = field(default_factory=OrderBook)
    account: Account = field(default_factory=Account)
    spot: float = -1.0
    now: float = 0.0
    position: int = 0
    pnl: float = 0.0
    errors: int = 0
    fills: list[Fill] = field(default_factory=list)
    bid: BotOrder = field(default_factory=BotOrder)
    ask: BotOrder = field(default_factory=BotOrder)
    _pending: deque[_Pending] = field(default_factory=deque)

    # --- helpers ---------------------------------------------------------------------------

    def in_band(self) -> bool:
        return self.band_low <= self.spot <= self.band_high

    def _mark(self) -> None:
        self.pnl = self.account.pnl(self.in_band())

    def _order(self, side: Side) -> BotOrder:
        return self.bid if side is Side.BID else self.ask

    # --- order entry (with latency) --------------------------------------------------------

    def submit(self, side: Side, price: int, quantity: int) -> None:
        """Send a replace-order for ``side``; applied now or after ``latency``."""
        if self.latency <= 0:
            self.replace_order(side, price, quantity)
        else:
            self._pending.append(_Pending(self.now + self.latency, side, price, quantity))

    def advance(self, ts: float) -> None:
        """Move the clock to ``ts``, first applying any order actions that are due."""
        while self._pending and self._pending[0].due <= ts:
            p = self._pending.popleft()
            try:
                self.replace_order(p.side, p.price, p.quantity)
            except (KeyError, ValueError):
                self.errors += 1
        self.now = ts

    # --- reference mechanics ---------------------------------------------------------------

    def cancel_order(self, side: Side) -> None:
        order = self._order(side)
        if order.quantity != 0:
            levels = self.book.levels(side)
            levels[order.price] -= order.quantity
            if levels[order.price] == 0:
                del levels[order.price]
            order.quantity = 0
            order.queue = 0

    def replace_order(self, side: Side, price: int, quantity: int) -> None:
        order = self._order(side)
        if price != order.price or quantity != order.quantity:
            self.cancel_order(side)
        order.price = price
        order.quantity = 0
        order.queue = 0
        self.apply(side, price, quantity, insert=True, bot=True)

    def apply(self, side: Side, price: int, vol: int, *, insert: bool, bot: bool = False) -> None:
        """Apply an insert or cancel of ``vol`` at ``price`` on ``side``."""
        levels = self.book.levels(side)
        if not insert:
            if price in levels:
                order = self._order(side)
                cancel = min(vol, levels[price])
                # never cancel our own volume
                if order.price == price and order.quantity != 0:
                    cancel -= order.quantity
                levels[price] -= cancel
                if levels[price] == 0:
                    del levels[price]
            return

        if self._crosses(side, price):
            remaining = self._walk(side, price, vol, bot)
            if remaining > 0:
                levels[price] = levels.get(price, 0) + remaining
                if bot:
                    order = self._order(side)
                    order.quantity = remaining
                    order.queue = 1
            return

        if bot:
            order = self._order(side)
            order.quantity = vol
            order.queue = 1 if price not in levels else levels[price] + 1
        levels[price] = levels.get(price, 0) + vol

    def _crosses(self, side: Side, price: int) -> bool:
        if side is Side.ASK:
            return bool(self.book.bids) and price <= max(self.book.bids)
        return bool(self.book.asks) and price >= min(self.book.asks)

    def _walk(self, side: Side, price: int, vol: int, bot: bool) -> int:
        """Aggressive order on ``side`` walks the opposite levels; returns unfilled volume."""
        is_sell = side is Side.ASK
        opp = self.book.levels(side.opposite)
        resting = self._order(side.opposite)
        best = max(opp) if is_sell else min(opp)
        remaining = vol
        while remaining > 0 and (best >= price if is_sell else best <= price):
            fill_volume = min(remaining, opp[best])
            if resting.price == best and resting.quantity != 0:
                bot_fill = min(fill_volume - resting.queue + 1, resting.quantity)
                if bot_fill > 0:
                    resting.quantity = max(0, resting.quantity - bot_fill)
                    resting.queue = max(1, resting.queue - fill_volume)
                    # our resting order on the opposite side was hit
                    self._book_fill(side.opposite, resting.price, bot_fill, resting=True)
            elif bot:
                self._book_fill(side, best, fill_volume, resting=False)

            opp[best] -= fill_volume
            remaining -= fill_volume
            if opp[best] == 0:
                del opp[best]
            if not opp:
                break
            best = max(opp) if is_sell else min(opp)
        return remaining

    def _book_fill(self, side: Side, price: int, count: int, *, resting: bool) -> None:
        acct = self.account
        if side is Side.BID:
            self.position += count
            acct.yes += count
            acct.yes_cost += count * (price / 100)
        else:
            self.position -= count
            acct.no += count
            acct.no_cost += count * ((100 - price) / 100)
        self._mark()
        self.fills.append(Fill(self.now, side, price, count, resting))
