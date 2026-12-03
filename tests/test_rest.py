import json
from pathlib import Path

import httpx
import pytest
import respx

from kmm.book import Side
from kmm.config import HOSTS, KalshiEnv
from kmm.kalshi.rest import KalshiAPIError, KalshiRest, ProdWriteRefused

FIX = Path(__file__).parent / "fixtures"
BASE = HOSTS[KalshiEnv.DEMO][0]


async def _nosleep(_: float) -> None:
    return None


@pytest.fixture
def rest():
    return KalshiRest(KalshiEnv.DEMO, signer=None, sleep=_nosleep)


def test_demo_is_default_host() -> None:
    assert KalshiRest().base_url == BASE
    assert "demo" in BASE


@respx.mock
async def test_get_events_paginates(rest) -> None:
    route = respx.get(f"{BASE}/events").mock(
        side_effect=[
            httpx.Response(200, json=json.loads((FIX / "events_page1.json").read_text())),
            httpx.Response(200, json=json.loads((FIX / "events_page2.json").read_text())),
        ]
    )
    events = await rest.get_events("KXINX")
    assert [e["event_ticker"] for e in events] == ["KXINX-26DEC07H1600", "KXINX-26DEC08H1600"]
    first, second = route.calls
    assert first.request.url.params["series_ticker"] == "KXINX"
    assert first.request.url.params["with_nested_markets"] == "true"
    assert "cursor" not in first.request.url.params
    assert second.request.url.params["cursor"] == "page2"


@respx.mock
async def test_create_order_body(rest) -> None:
    route = respx.post(f"{BASE}/portfolio/events/orders").mock(
        return_value=httpx.Response(
            201,
            json={
                "order_id": "o1",
                "client_order_id": "c1",
                "fill_count": "0.00",
                "remaining_count": "10.00",
                "ts_ms": 1,
            },
        )
    )
    ack = await rest.create_order("T", Side.ASK, 56, 10, "c1")
    body = json.loads(route.calls[0].request.content)
    assert body == {
        "ticker": "T",
        "side": "ask",
        "count": "10.00",
        "price": "0.5600",
        "time_in_force": "good_till_canceled",
        "self_trade_prevention_type": "maker",
        "client_order_id": "c1",
        "post_only": True,
    }
    assert (ack.order_id, ack.remaining_count, ack.fill_count) == ("o1", 10, 0)


async def test_create_order_validates(rest) -> None:
    with pytest.raises(ValueError):
        await rest.create_order("T", Side.BID, 0, 1, "c")
    with pytest.raises(ValueError):
        await rest.create_order("T", Side.BID, 50, 0, "c")


async def test_prod_writes_refused_without_opt_in() -> None:
    prod = KalshiRest(KalshiEnv.PROD)
    with pytest.raises(ProdWriteRefused):
        await prod.create_order("T", Side.BID, 50, 1, "c")
    with pytest.raises(ProdWriteRefused):
        await prod.cancel_order("o", "T")
    with pytest.raises(ProdWriteRefused):
        await prod.cancel_orders(["o"], "T")


@respx.mock
async def test_cancel_and_batch_cancel(rest) -> None:
    one = respx.delete(f"{BASE}/portfolio/events/orders/o1").mock(
        return_value=httpx.Response(200, json={"order_id": "o1", "reduced_by": "4.00"})
    )
    batch = respx.delete(f"{BASE}/portfolio/events/orders/batched").mock(
        return_value=httpx.Response(200, json={"orders": [{"order_id": "a"}, {"order_id": "b"}]})
    )
    assert await rest.cancel_order("o1", "T") == 4
    assert one.calls[0].request.url.params["market_ticker"] == "T"
    assert len(await rest.cancel_orders(["a", "b"], "T")) == 2
    assert json.loads(batch.calls[0].request.content)["orders"][1] == {
        "order_id": "b",
        "market_ticker": "T",
    }
    assert await rest.cancel_orders([], "T") == []


@respx.mock
async def test_orders_positions_orderbook(rest) -> None:
    respx.get(f"{BASE}/portfolio/orders").mock(
        return_value=httpx.Response(
            200,
            json={
                "orders": [
                    {
                        "order_id": "o1",
                        "client_order_id": "c1",
                        "ticker": "T",
                        "book_side": "ask",
                        "status": "resting",
                        "yes_price_dollars": "0.6100",
                        "remaining_count_fp": "7.00",
                    }
                ],
                "cursor": "",
            },
        )
    )
    respx.get(f"{BASE}/portfolio/positions").mock(
        return_value=httpx.Response(
            200,
            json={
                "market_positions": [{"ticker": "T", "position_fp": "-12.00"}],
                "event_positions": [],
                "cursor": None,
            },
        )
    )
    respx.get(f"{BASE}/markets/T/orderbook").mock(
        return_value=httpx.Response(
            200,
            json={"orderbook_fp": {"yes_dollars": [["0.4000", "3.00"]], "no_dollars": []}},
        )
    )
    (o,) = await rest.get_resting_orders("T")
    assert (o.side, o.price, o.remaining) == (Side.ASK, 61, 7)
    assert await rest.get_position("T") == -12
    book = await rest.get_orderbook("T")
    assert book.bids == {40: 3} and book.asks == {}


@respx.mock
async def test_retries_429_then_raises_api_error(rest) -> None:
    route = respx.get(f"{BASE}/markets/T").mock(
        side_effect=[
            httpx.Response(429, json={"error": {"code": "too_many_requests"}}),
            httpx.Response(200, json={"market": {"ticker": "T"}}),
        ]
    )
    assert (await rest.get_market("T"))["ticker"] == "T"
    assert route.call_count == 2

    respx.get(f"{BASE}/markets/X").mock(
        return_value=httpx.Response(
            404, json={"error": {"code": "not_found", "message": "no such market"}}
        )
    )
    with pytest.raises(KalshiAPIError) as err:
        await rest.get_market("X")
    assert err.value.status == 404 and err.value.code == "not_found"


@respx.mock
async def test_order_not_retried_on_500(rest) -> None:
    route = respx.post(f"{BASE}/portfolio/events/orders").mock(
        return_value=httpx.Response(500, text="boom")
    )
    with pytest.raises(KalshiAPIError):
        await rest.create_order("T", Side.BID, 50, 1, "c")
    assert route.call_count == 1
    await rest.aclose()
