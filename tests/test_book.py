import pytest

from kmm.book import (
    OrderBook,
    SequenceGap,
    SequenceTracker,
    Side,
    cents_to_dollars,
    dollars_to_cents,
    parse_count,
)


def test_conversions() -> None:
    assert dollars_to_cents("0.5600") == 56
    assert dollars_to_cents("0.01") == 1
    assert dollars_to_cents("0.9900") == 99
    assert cents_to_dollars(56) == "0.5600"
    assert cents_to_dollars(1) == "0.0100"
    assert parse_count("10.00") == 10
    assert parse_count("-3.00") == -3


def test_snapshot_converts_no_bids_to_asks() -> None:
    book = OrderBook()
    book.apply_kalshi_snapshot(
        {
            "market_ticker": "X",
            "yes_dollars_fp": [["0.4000", "5.00"], ["0.4200", "7.00"]],
            "no_dollars_fp": [["0.5500", "3.00"]],
        }
    )
    assert book.bids == {40: 5, 42: 7}
    assert book.asks == {45: 3}
    assert book.best_bid == 42
    assert book.best_ask == 45
    assert book.two_sided


def test_snapshot_with_missing_side_and_rest_shape() -> None:
    book = OrderBook(bids={1: 1}, asks={99: 1})
    book.apply_kalshi_snapshot({"yes_dollars": [["0.1500", "100.00"]], "no_dollars": []})
    assert book.bids == {15: 100}
    assert book.asks == {}
    assert book.best_ask is None
    assert not book.two_sided


def test_deltas() -> None:
    book = OrderBook()
    book.apply_kalshi_delta({"side": "yes", "price_dollars": "0.3000", "delta_fp": "4.00"})
    book.apply_kalshi_delta({"side": "no", "price_dollars": "0.6000", "delta_fp": "2.00"})
    assert book.bids == {30: 4}
    assert book.asks == {40: 2}
    book.apply_kalshi_delta({"side": "yes", "price_dollars": "0.3000", "delta_fp": "-4.00"})
    assert book.bids == {}
    book.apply_kalshi_delta({"side": "no", "price_dollars": "0.6000", "delta_fp": "-9.00"})
    assert book.asks == {}
    with pytest.raises(ValueError):
        book.apply_kalshi_delta({"side": "maybe", "price_dollars": "0.1", "delta_fp": "1"})


def test_change_keep_zero_levels() -> None:
    book = OrderBook()
    book.change(Side.BID, 10, 0, drop_zero=False)
    assert book.bids == {10: 0}
    assert book.best_bid == 10
    assert Side.BID.opposite is Side.ASK


def test_sequence_tracker() -> None:
    t = SequenceTracker()
    with pytest.raises(SequenceGap):
        t.check(1, 5)
    t.check(1, 1, snapshot=True)
    t.check(1, 2)
    t.check(1, 3)
    with pytest.raises(SequenceGap):
        t.check(1, 5)
    # after a gap the sid needs a new snapshot
    with pytest.raises(SequenceGap):
        t.check(1, 6)
    t.check(1, 10, snapshot=True)
    t.check(1, 11)
    t.reset()
    assert t.last == {}
