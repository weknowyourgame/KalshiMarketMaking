"""kmm: a market maker for Kalshi S&P 500 daily-close band contracts.

Layout:

* ``kmm.model.pricing``: Cauchy band pricer (pure)
* ``kmm.model.quoting``: fair value + inventory + book -> quotes (pure)
* ``kmm.book``: YES bid/ask order book and Kalshi payload parsing
* ``kmm.sim``: recorded-day loader, simulated exchange, backtester, paper broker
* ``kmm.kalshi``: API-key signing, REST and websocket clients
* ``kmm.feeds``: SPX feeds (replay, Schwab, fallback)
* ``kmm.markets``: picks the band market from the events API
* ``kmm.oms``: order diffing and risk limits
* ``kmm.engine``: event loop for paper and live
* ``kmm.calibrate``: refits the pricing constants
* ``kmm.cli``: ``kmm backtest | paper | live | calibrate`` (see ``kmm --help``)

Setup::

    uv venv && uv pip install -e ".[dev]"
    pytest && ruff check .
    kmm backtest

Limits: the backtest covers three recorded days, ignores fees and market impact, and its
fill model is approximate. Nothing here is evidence that the strategy makes money.
"""

__version__ = "0.1.0"
