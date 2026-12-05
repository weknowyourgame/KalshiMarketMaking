import asyncio
import json
import logging

from kmm.book import OrderBook, Side
from kmm.engine import Engine, FillsCsv
from kmm.feeds import SpxTick
from kmm.kalshi.ws import BookUpdate, Disconnected
from kmm.logs import JsonFormatter
from kmm.markets import MarketSpec
from kmm.model.quoting import PROFILES
from kmm.oms import OrderManager, RiskLimits
from kmm.sim.paper import PaperBroker

CLOSE = 1_800_000_000.0
MARKET = MarketSpec("KXINX-T-B7087", "KXINX-T", 7075.0, 7099.9999, CLOSE)


class Spx:
    def __init__(self, ticks) -> None:
        self._ticks = ticks

    async def ticks(self):
        for t in self._ticks:
            yield t
        await asyncio.Event().wait()


class Ws:
    def __init__(self, events) -> None:
        self._events = events

    async def events(self):
        for _ in range(5):
            await asyncio.sleep(0)
        for ev in self._events:
            yield ev
            for _ in range(3):
                await asyncio.sleep(0)


def make(ws_events, *, now=CLOSE - 3600, ticks=None, **kw):
    broker = PaperBroker(MARKET.ticker, clock=lambda: now)
    oms = OrderManager(broker, MARKET.ticker, RiskLimits())
    eng = Engine(
        market=MARKET,
        spx=Spx(ticks if ticks is not None else [SpxTick(now, 7087.0)]),
        ws=Ws(ws_events),
        oms=oms,
        profile=PROFILES["default"],
        clock=lambda: now,
        paper=broker,
        heartbeat=0.01,
        **kw,
    )
    return eng, oms, broker


async def test_paper_session_quotes_fills_and_cleans_up(tmp_path) -> None:
    snap = OrderBook(bids={30: 10}, asks={70: 10})
    seen_orders = []
    eng, oms, broker = make([BookUpdate(MARKET.ticker, snap, True)])

    orig = broker.create_order

    async def spy(*a, **k):
        ack = await orig(*a, **k)
        seen_orders.append(a[1:4])
        # once both quotes rest, the market trades through our bid
        if len(seen_orders) == 2:
            crossed = OrderBook(bids={30: 10}, asks={min(p for s, p, _ in seen_orders): 4})
            eng.ws._events.append(BookUpdate(MARKET.ticker, crossed, False))
        return ack

    broker.create_order = spy
    oms.on_fill = FillsCsv(tmp_path / "fills.csv")
    stats = await eng.run()
    oms.on_fill.close()

    assert stats.stop_reason == "websocket ended"
    sides = [s for s, _, _ in seen_orders[:2]]
    assert sides == [Side.BID, Side.ASK]
    assert oms.position == 4
    assert broker.orders == {}  # cancel_all on shutdown
    rows = (tmp_path / "fills.csv").read_text().splitlines()
    assert rows[0].startswith("ts_ms,order_id,side") and len(rows) == 2


async def test_no_quotes_with_stale_spx() -> None:
    now = CLOSE - 3600
    eng, _, _ = make(
        [BookUpdate(MARKET.ticker, OrderBook(bids={30: 1}, asks={70: 1}), True)],
        ticks=[],
        now=now,
    )
    eng.spot, eng.spot_seen = 7087.0, now - 60  # last tick a minute ago
    stats = await eng.run()
    assert stats.requotes == 0 and stats.stale_pulls == 1


async def test_disconnect_pulls_quotes_and_close_stops() -> None:
    book = OrderBook(bids={30: 1}, asks={70: 1})
    eng, _, broker = make([BookUpdate(MARKET.ticker, book, True), Disconnected("bye")])
    await eng.run()
    assert not eng.book_ready
    assert broker.orders == {}

    eng2, _, _ = make([BookUpdate(MARKET.ticker, book, True)], now=CLOSE + 1)
    stats = await eng2.run()
    assert stats.stop_reason == "market close" and stats.requotes == 0


def test_json_formatter() -> None:
    rec = logging.makeLogRecord({"msg": "hi %s", "args": ("x",), "levelname": "INFO"})
    rec.reason = "r"
    out = json.loads(JsonFormatter().format(rec))
    assert out["msg"] == "hi x" and out["reason"] == "r" and out["level"] == "info"
