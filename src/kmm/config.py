"""Settings from environment variables (prefix ``KMM_``) and an optional ``.env`` file."""

from __future__ import annotations

from enum import StrEnum
from pathlib import Path

from pydantic import Field, SecretStr
from pydantic_settings import BaseSettings, SettingsConfigDict


class KalshiEnv(StrEnum):
    DEMO = "demo"
    PROD = "prod"


HOSTS: dict[KalshiEnv, tuple[str, str]] = {
    KalshiEnv.DEMO: (
        "https://external-api.demo.kalshi.co/trade-api/v2",
        "wss://external-api-ws.demo.kalshi.co/trade-api/ws/v2",
    ),
    KalshiEnv.PROD: (
        "https://external-api.kalshi.com/trade-api/v2",
        "wss://external-api-ws.kalshi.com/trade-api/ws/v2",
    ),
}


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="KMM_", env_file=".env", extra="ignore")

    # Kalshi
    kalshi_env: KalshiEnv = KalshiEnv.DEMO
    kalshi_key_id: str | None = None
    kalshi_private_key_path: Path | None = None
    series_ticker: str = "KXINX"

    # Schwab market data (SPX)
    schwab_app_key: SecretStr | None = None
    schwab_app_secret: SecretStr | None = None
    schwab_refresh_token: SecretStr | None = None
    spx_symbol: str = "$SPX"
    spx_poll_seconds: float = Field(1.0, gt=0)

    # Strategy and risk
    profile: str = "default"
    gamma: float = Field(0.000005, gt=0)
    exponent: float = Field(0.6, gt=0)
    max_position: int = Field(30, ge=0)
    max_open_orders: int = Field(2, ge=0)
    daily_loss_limit: float = Field(25.0, ge=0)
    stale_seconds: float = Field(10.0, gt=0)

    # Output
    run_dir: Path = Path("runs")

    @property
    def rest_url(self) -> str:
        return HOSTS[self.kalshi_env][0]

    @property
    def ws_url(self) -> str:
        return HOSTS[self.kalshi_env][1]
