import pytest

from kmm.model.quoting import ClampMode, QuoteParams, Quotes, quote, skew


def test_flat_quote() -> None:
    assert quote(0.50, 0, None, None) == Quotes(bid=49, bid_size=10, ask=52, ask_size=10)


@pytest.mark.parametrize(
    ("position", "shift"),
    [(0, 0), (4, 0), (5, 0), (6, -1), (15, -2), (25, -2), (-15, 2), (-25, 2), (30, -3)],
)
def test_skew_uses_bankers_rounding(position: int, shift: int) -> None:
    assert skew(position, 10) == shift


def test_sizes_respect_limit() -> None:
    q = quote(0.5, 25, None, None)
    assert (q.bid_size, q.ask_size) == (5, 10)
    q = quote(0.5, 35, None, None)
    assert q.bid_size == 0
    q = quote(0.5, -35, None, None)
    assert q.ask_size == 0


def test_clamp_always() -> None:
    q = quote(0.80, 0, best_bid=60, best_ask=70)
    assert q.bid == 69  # 79 would cross 70
    q = quote(0.20, 0, best_bid=30, best_ask=40)
    assert q.ask == 31  # 22 would cross 30


def test_clamp_never() -> None:
    q = quote(0.80, 0, 60, 70, QuoteParams(clamp=ClampMode.NEVER))
    assert q.bid == 79


def test_clamp_unless_reducing() -> None:
    p = QuoteParams(clamp=ClampMode.UNLESS_REDUCING, reduce_threshold=20, position_limit=40)
    # short 25: buying reduces, so the bid may cross
    assert quote(0.80, -25, 60, 70, p).bid >= 70
    # short 5: clamp as usual
    assert quote(0.80, -5, 60, 70, p).bid == 69


def test_param_validation() -> None:
    with pytest.raises(ValueError):
        QuoteParams(skew_divisor=0)
    with pytest.raises(ValueError):
        QuoteParams(bid_offset=3, ask_offset=1)
