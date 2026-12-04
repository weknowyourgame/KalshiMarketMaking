"""SPX quotes from the Schwab Trader API (successor of the TD Ameritrade API).

Uses an app key/secret and a refresh token obtained once through Schwab's OAuth flow
(outside this tool). Credentials come from the environment only (``KMM_SCHWAB_*``).
The feed polls ``GET /marketdata/v1/quotes?symbols=$SPX`` and refreshes the access token on
startup and on 401.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import AsyncIterator, Awaitable, Callable

import httpx

from kmm.feeds import SpxTick

log = logging.getLogger(__name__)

API_BASE = "https://api.schwabapi.com"


class SchwabAuthError(RuntimeError):
    pass


class SchwabFeed:
    def __init__(
        self,
        app_key: str,
        app_secret: str,
        refresh_token: str,
        *,
        symbol: str = "$SPX",
        poll_seconds: float = 1.0,
        base_url: str = API_BASE,
        transport: httpx.AsyncBaseTransport | None = None,
        sleep: Callable[[float], Awaitable[None]] = asyncio.sleep,
        clock: Callable[[], float] = time.time,
        max_errors: int = 10,
    ) -> None:
        if not (app_key and app_secret and refresh_token):
            raise SchwabAuthError("Schwab app key, secret and refresh token are required")
        self._key = app_key
        self._secret = app_secret
        self._refresh = refresh_token
        self.symbol = symbol
        self.poll_seconds = poll_seconds
        self._sleep = sleep
        self._clock = clock
        self.max_errors = max_errors
        self._token: str | None = None
        self._client = httpx.AsyncClient(base_url=base_url, transport=transport, timeout=10.0)

    async def aclose(self) -> None:
        await self._client.aclose()

    async def refresh_access_token(self) -> str:
        resp = await self._client.post(
            "/v1/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": self._refresh},
            auth=(self._key, self._secret),
        )
        if resp.status_code != 200:
            raise SchwabAuthError(f"token refresh failed: HTTP {resp.status_code}")
        body = resp.json()
        self._token = body["access_token"]
        if body.get("refresh_token"):
            self._refresh = body["refresh_token"]
        return self._token

    async def quote(self) -> float:
        if self._token is None:
            await self.refresh_access_token()
        for _ in range(2):
            resp = await self._client.get(
                "/marketdata/v1/quotes",
                params={"symbols": self.symbol, "fields": "quote"},
                headers={"Authorization": f"Bearer {self._token}"},
            )
            if resp.status_code == 401:
                await self.refresh_access_token()
                continue
            resp.raise_for_status()
            q = resp.json()[self.symbol]["quote"]
            return float(q["lastPrice"])
        raise SchwabAuthError("unauthorized after token refresh")

    async def ticks(self) -> AsyncIterator[SpxTick]:
        errors = 0
        while True:
            try:
                price = await self.quote()
            except SchwabAuthError:
                raise
            except (httpx.HTTPError, KeyError, ValueError) as exc:
                errors += 1
                log.warning("schwab quote failed (%d): %s", errors, exc)
                if errors >= self.max_errors:
                    raise
            else:
                errors = 0
                yield SpxTick(self._clock(), price)
            await self._sleep(self.poll_seconds)
