from pathlib import Path

import httpx
import pytest
import respx

from kmm.feeds import SpxTick
from kmm.feeds.fallback import FallbackFeed
from kmm.feeds.replay import ReplayFeed
from kmm.feeds.schwab import API_BASE, SchwabAuthError, SchwabFeed

DATA = Path(__file__).resolve().parents[1] / "data"


async def _collect(feed, n: int) -> list[SpxTick]:
    out = []
    async for t in feed.ticks():
        out.append(t)
        if len(out) >= n:
            break
    return out


async def test_replay_from_csv() -> None:
    ticks = await _collect(ReplayFeed.from_csv(DATA / "apr-10-combined.csv"), 3)
    assert ticks[0].price == pytest.approx(4079.3899)
    assert ticks[1].ts > ticks[0].ts


async def test_replay_paces_in_scaled_time() -> None:
    waits: list[float] = []

    async def sleep(s: float) -> None:
        waits.append(s)

    feed = ReplayFeed(
        [SpxTick(0, 1.0), SpxTick(10, 2.0), SpxTick(20, 3.0)],
        speed=10,
        sleep=sleep,
        clock=lambda: 0,
    )
    assert [t.price for t in await _collect(feed, 3)] == [1.0, 2.0, 3.0]
    assert waits == [1.0, 2.0]


@respx.mock
async def test_schwab_feed_refreshes_and_quotes() -> None:
    token = respx.post(f"{API_BASE}/v1/oauth/token").mock(
        side_effect=[
            httpx.Response(200, json={"access_token": "a1", "refresh_token": "r2"}),
            httpx.Response(200, json={"access_token": "a2"}),
        ]
    )
    quotes = respx.get(f"{API_BASE}/marketdata/v1/quotes").mock(
        side_effect=[
            httpx.Response(200, json={"$SPX": {"quote": {"lastPrice": 6800.5}}}),
            httpx.Response(401),
            httpx.Response(200, json={"$SPX": {"quote": {"lastPrice": 6801.25}}}),
        ]
    )

    async def nosleep(_: float) -> None:
        return None

    feed = SchwabFeed("k", "s", "r1", sleep=nosleep, clock=lambda: 42.0)
    ticks = await _collect(feed, 2)
    assert [t.price for t in ticks] == [6800.5, 6801.25]
    assert ticks[0].ts == 42.0
    assert token.call_count == 2
    assert b"refresh_token=r2" in token.calls[1].request.content  # rotated token used
    assert quotes.calls[0].request.headers["Authorization"] == "Bearer a1"
    assert quotes.calls[0].request.url.params["symbols"] == "$SPX"
    await feed.aclose()


def test_schwab_requires_credentials() -> None:
    with pytest.raises(SchwabAuthError):
        SchwabFeed("", "s", "r")


class ListFeed:
    def __init__(self, ticks, fail: bool = False) -> None:
        self._ticks = ticks
        self.fail = fail

    async def ticks(self):
        for t in self._ticks:
            yield t
        if self.fail:
            raise RuntimeError("down")


async def test_fallback_uses_secondary_only_when_primary_is_down() -> None:
    primary = ListFeed([SpxTick(1, 100.0)], fail=True)
    secondary = ListFeed([SpxTick(2, 200.0), SpxTick(3, 201.0)])
    feed = FallbackFeed(primary, secondary, stale_after=5.0, clock=lambda: 0.0)
    got = [t.price async for t in feed.ticks()]
    assert got[0] == 100.0
    # while the primary was live, secondary ticks were dropped; after it failed they flow
    assert feed.primary_failed
    assert set(got[1:]) <= {200.0, 201.0}
