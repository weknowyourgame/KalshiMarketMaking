import json
from pathlib import Path

from kmm.book import Side
from kmm.kalshi.ws import BookUpdate, Disconnected, FillMsg, KalshiWebSocket, Resyncing

FIX = Path(__file__).parent / "fixtures"
TICKER = "KXINX-26DEC07H1600-B7087"


class FakeConn:
    def __init__(self, messages: list[dict]) -> None:
        self.inbox = [json.dumps(m) for m in messages]
        self.sent: list[dict] = []
        self.closed = False

    async def send(self, message: str) -> None:
        self.sent.append(json.loads(message))

    async def recv(self) -> str:
        if not self.inbox:
            raise ConnectionError("server closed")
        return self.inbox.pop(0)

    async def close(self) -> None:
        self.closed = True


async def _nosleep(_: float) -> None:
    return None


async def test_session_snapshot_delta_fill_gap_resync_reconnect() -> None:
    conns = [FakeConn(json.loads((FIX / "ws_session.json").read_text())), FakeConn([])]
    headers_seen = []

    async def connect(url: str, additional_headers: dict) -> FakeConn:
        headers_seen.append(additional_headers)
        return conns[len(headers_seen) - 1]

    ws = KalshiWebSocket("wss://h/trade-api/ws/v2", None, [TICKER], connect=connect, sleep=_nosleep)
    events = []
    async for ev in ws.events():
        events.append(ev)
        if isinstance(ev, Disconnected) and ws.reconnects == 2:
            break

    kinds = [type(e).__name__ for e in events]
    assert kinds == [
        "BookUpdate",  # snapshot
        "BookUpdate",  # delta seq 2
        "FillMsg",
        "Resyncing",  # seq 5 after 2
        "BookUpdate",  # fresh snapshot on the new sid
        "Disconnected",
        "Disconnected",
    ]
    snap, delta, fill, gap, _resnap = events[:5]
    assert isinstance(snap, BookUpdate) and snap.snapshot
    assert isinstance(delta, BookUpdate) and not delta.snapshot
    assert isinstance(fill, FillMsg)
    assert (fill.price, fill.count, fill.book_side, fill.post_position) == (43, 3, Side.BID, 3)
    assert isinstance(gap, Resyncing)
    assert ws.books[TICKER].bids == {41: 7} and ws.books[TICKER].asks == {}

    first = conns[0].sent
    assert first[0] == {
        "id": 1,
        "cmd": "subscribe",
        "params": {"channels": ["orderbook_delta"], "market_tickers": [TICKER]},
    }
    assert first[1]["params"]["channels"] == ["fill"]
    assert first[2] == {"id": 3, "cmd": "unsubscribe", "params": {"sids": [1]}}
    assert first[3]["params"]["channels"] == ["orderbook_delta"]
    # subscriptions are re-sent after reconnecting
    assert [m["cmd"] for m in conns[1].sent] == ["subscribe", "subscribe"]
    assert headers_seen[0] == {}


async def test_signed_handshake_headers() -> None:
    from cryptography.hazmat.primitives.asymmetric import ed25519

    from kmm.kalshi.auth import KalshiSigner

    seen = {}

    async def connect(url: str, additional_headers: dict) -> FakeConn:
        seen.update(additional_headers)
        return FakeConn([])

    signer = KalshiSigner("kid", ed25519.Ed25519PrivateKey.generate(), clock=lambda: 1.0)
    ws = KalshiWebSocket("wss://h/trade-api/ws/v2", signer, [TICKER], connect=connect)
    async for ev in ws.events():
        assert isinstance(ev, Disconnected)
        await ws.close()
        break
    assert seen["KALSHI-ACCESS-KEY"] == "kid"
    assert seen["KALSHI-ACCESS-TIMESTAMP"] == "1000"
