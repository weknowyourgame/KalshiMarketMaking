import pytest

from kmm.book import OrderBook, Side
from kmm.kalshi.rest import KalshiAPIError
from kmm.kalshi.ws import FillMsg
from kmm.model.quoting import Quotes
from kmm.oms import OrderManager, RiskLimits
from kmm.sim.paper import PaperBroker


class RecordingBroker(PaperBroker):
    def __init__(self) -> None:
        super().__init__(ticker="T", clock=lambda: 1.0)
        self.log: list[tuple] = []
        self.fail_create: list[KalshiAPIError] = []

    async def create_order(self, ticker, side, price, count, client_order_id):
        if self.fail_create:
            raise self.fail_create.pop(0)
        self.log.append(("create", side, price, count))
        return await super().create_order(ticker, side, price, count, client_order_id)

    async def cancel_order(self, order_id, ticker):
        self.log.append(("cancel", order_id))
        return await super().cancel_order(order_id, ticker)

    async def cancel_orders(self, order_ids, ticker):
        self.log.append(("cancel_batch", tuple(order_ids)))
        return await super().cancel_orders(order_ids, ticker)


def oms(**limits) -> tuple[OrderManager, RecordingBroker]:
    b = RecordingBroker()
    return OrderManager(b, "T", RiskLimits(**limits)), b


async def test_places_then_only_replaces_changed_side() -> None:
    om, b = oms()
    await om.sync(Quotes(40, 10, 45, 10))
    assert b.log == [("create", Side.BID, 40, 10), ("create", Side.ASK, 45, 10)]
    b.log.clear()
    await om.sync(Quotes(40, 10, 45, 10))
    assert b.log == []
    bid_id = om.working[Side.BID].order_id
    await om.sync(Quotes(41, 10, 45, 10))
    assert b.log == [("cancel", bid_id), ("create", Side.BID, 41, 10)]


async def test_unpostable_prices_and_zero_size_cancel_side() -> None:
    om, b = oms()
    await om.sync(Quotes(40, 10, 45, 10))
    b.log.clear()
    await om.sync(Quotes(0, 10, 100, 10))
    assert [x[0] for x in b.log] == ["cancel", "cancel"]
    assert om.working == {}
    await om.sync(Quotes(40, 0, 45, 0))
    assert om.working == {}


async def test_max_position_cuts_size() -> None:
    om, _ = oms(max_position=12)
    om.position = 8
    await om.sync(Quotes(40, 10, 45, 10))
    assert om.working[Side.BID].size == 4
    assert om.working[Side.ASK].size == 10


async def test_max_open_orders() -> None:
    om, _ = oms(max_open_orders=1)
    await om.sync(Quotes(40, 10, 45, 10))
    assert list(om.working) == [Side.BID]


async def test_fill_updates_position_pnl_and_working() -> None:
    om, b = oms()
    seen = []
    om.on_fill = seen.append
    await om.sync(Quotes(40, 10, 45, 10))
    book = OrderBook(bids={30: 5}, asks={40: 3})
    for f in b.on_book(book):
        om.handle_fill(f)
    assert om.position == 3
    assert om.working[Side.BID].size == 7
    assert om.cash == pytest.approx(-1.2)
    om.mark = 50
    assert om.pnl == pytest.approx(0.3)
    assert seen[0].position == 3


async def test_fill_reconciles_exchange_position() -> None:
    om, _ = oms()
    om._seen_orders["x"] = Side.ASK
    om.handle_fill(FillMsg("T", "x", None, 60, 2, False, Side.ASK, -5, None))
    assert om.position == -5
    assert om.handle_fill(FillMsg("T", "unknown", None, 60, 2, False, None, None, None)) is None


async def test_daily_loss_kills_and_cancels() -> None:
    om, b = oms(daily_loss_limit=1.0)
    await om.sync(Quotes(40, 10, 45, 10))
    om.cash = -5.0
    om.mark = 0
    await om.sync(Quotes(41, 10, 46, 10))
    assert om.halted and "loss" in om.halt_reason
    assert om.working == {} and b.orders == {}
    b.log.clear()
    await om.sync(Quotes(41, 10, 46, 10))
    assert b.log == []


async def test_errors_cancel_all_then_kill() -> None:
    om, b = oms(max_consecutive_errors=2)
    await om.sync(Quotes(40, 10, 45, 10))
    b.fail_create = [KalshiAPIError(500, None, "x"), KalshiAPIError(500, None, "x")]
    await om.sync(Quotes(41, 10, 45, 10))
    assert not om.halted and om.errors == 1 and b.orders == {}
    await om.sync(Quotes(42, 10, 45, 10))
    assert om.halted


async def test_insufficient_balance_skips_side() -> None:
    om, b = oms()
    b.fail_create = [KalshiAPIError(400, "insufficient_balance", "no money")]
    await om.sync(Quotes(40, 10, 45, 10))
    assert list(om.working) == [Side.ASK]
    assert not om.halted


async def test_cancel_all_includes_untracked_orders() -> None:
    om, b = oms()
    await b.create_order("T", Side.BID, 10, 1, "stray")
    await om.sync(Quotes(40, 10, 45, 10))
    await om.cancel_all()
    assert b.orders == {} and om.working == {}


async def test_paper_post_only_and_errors() -> None:
    b = PaperBroker("T")
    b.book = OrderBook(bids={40: 1}, asks={45: 1})
    with pytest.raises(KalshiAPIError):
        await b.create_order("T", Side.BID, 45, 1, "c")
    with pytest.raises(KalshiAPIError):
        await b.create_order("X", Side.BID, 41, 1, "c")
    with pytest.raises(KalshiAPIError):
        await b.cancel_order("nope", "T")
    assert (await b.cancel_orders(["nope"], "T"))[0]["error"] == "not_found"
