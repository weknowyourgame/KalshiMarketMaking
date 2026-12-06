# kmm

A market maker for Kalshi's S&P 500 daily-close contracts ("Will the S&P 500 close between
4,100 and 4,150 today?").

## How it works

1. **Price.** Estimate the chance the S&P 500 closes inside the band from the live index
   price and the time left to the close, using a Cauchy distribution that narrows as the
   close approaches.
2. **Quote.** Buy 1¢ below that fair price and sell 2¢ above it, 10 contracts a side.
3. **Lean.** Shift both prices by 1¢ per 10 contracts held: down when long, up when short.
4. **Manage orders.** Cancel and replace only the orders that changed.

Example: with the S&P at 4,120 and the band at 4,100–4,150, fair value is 79¢ with 6 hours
left, 89¢ with 2 hours left and 97¢ with 15 minutes left. With 2 hours left it quotes
88¢ / 91¢; holding 20 contracts, it quotes 86¢ / 89¢.

**Risk controls:** position limit, max open orders, daily loss stop, and cancel-all when
price data goes stale, the connection drops, the market closes or the bot stops.

## Backtest results

Three recorded trading days, replayed with queue-position fills:

| Profile   | Latency | Day 1   | Day 2   | Day 3   | Total       | Contracts |
|-----------|---------|---------|---------|---------|-------------|-----------|
| reference | 0 ms    | −$3.22  | +$16.00 | +$17.45 | **+$30.23** | 6,174     |
| reference | 500 ms  | −$85.78 | −$13.92 | +$5.18  | −$94.52     | 33,190    |
| default   | 0 ms    | −$17.80 | +$9.70  | +$5.40  | −$2.70      | 250       |
| default   | 500 ms  | −$15.80 | +$8.89  | +$0.38  | −$6.53      | 853       |

With no latency the reference profile is profitable. At 500 ms the edge disappears, so
execution speed is the deciding factor. Three days is a small sample, and the backtest
ignores fees and market impact.

## Usage

Requires Python 3.12+.

```bash
pip install -e '.[dev]'
kmm backtest                                  # replay the recorded days
kmm backtest --profile reference --latency 0.5
kmm calibrate data/*.csv                      # refit the pricing constants
kmm paper --duration 600                      # live data, simulated fills
kmm live                                      # Kalshi demo environment
```

Copy `.env.example` to `.env` and fill in a Kalshi API key and Schwab app credentials for
`paper` and `live`. Trading on production needs `--env prod --live --i-understand`.

## Layout

```
src/kmm/model/    pricing and quoting (shared by every mode)
src/kmm/kalshi/   signed REST and websocket clients
src/kmm/feeds/    S&P price feeds
src/kmm/sim/      simulated exchange, backtest, paper broker
src/kmm/oms.py    order manager and risk limits
src/kmm/engine.py live event loop
tests/            pytest suite
```
