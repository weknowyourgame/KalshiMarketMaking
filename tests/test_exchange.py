from kmm.book import Side
from kmm.sim.exchange import SimExchange


def make() -> SimExchange:
    ex = SimExchange(band_low=4050, band_high=4099.99)
    ex.spot = 4075.0
    return ex


def test_resting_bid_fills_after_queue_ahead() -> None:
    ex = make()
    ex.apply(Side.BID, 40, 5, insert=True)  # 10 ahead of us
    ex.apply(Side.BID, 40, 5, insert=True)
    ex.apply(Side.ASK, 60, 5, insert=True)
    ex.submit(Side.BID, 40, 3)
    assert ex.bid.queue == 11 and ex.book.bids[40] == 13
    ex.apply(Side.ASK, 40, 10, insert=True)  # eats exactly the 10 ahead of us
    assert ex.position == 0
    # queue position only advances when an aggressive order reaches us
    assert ex.bid.queue == 11
    ex.book.bids[40] += 10  # put the 10 back to replay a bigger sweep
    ex.apply(Side.ASK, 40, 12, insert=True)  # 11th and 12th contracts in line are ours
    assert ex.position == 2
    assert ex.account.yes_cost == 2 * 0.40
    assert ex.fills[-1].resting and ex.fills[-1].side is Side.BID


def test_crossing_bot_order_takes_liquidity() -> None:
    ex = make()
    ex.apply(Side.ASK, 55, 4, insert=True)
    ex.submit(Side.BID, 56, 10)
    assert ex.position == 4
    assert ex.book.bids[56] == 6  # remainder rests
    assert ex.bid.quantity == 6 and ex.bid.queue == 1
    assert not ex.fills[0].resting


def test_historical_cancel_never_removes_our_volume() -> None:
    ex = make()
    ex.apply(Side.ASK, 60, 2, insert=True)
    ex.submit(Side.ASK, 60, 3)
    ex.apply(Side.ASK, 60, 5, insert=False)
    assert ex.book.asks[60] == 3


def test_settlement_pnl() -> None:
    ex = make()
    ex.apply(Side.ASK, 30, 10, insert=True)
    ex.submit(Side.BID, 30, 10)
    assert ex.position == 10
    assert ex.account.pnl(True) == 10 - 3.0
    assert ex.account.pnl(False) == -3.0


def test_latency_delays_orders() -> None:
    ex = make()
    ex.latency = 1.0
    ex.advance(100.0)
    ex.submit(Side.BID, 40, 1)
    assert 40 not in ex.book.bids
    ex.advance(100.5)
    assert 40 not in ex.book.bids
    ex.advance(101.0)
    assert ex.book.bids[40] == 1
