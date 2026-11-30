"""Pure Cauchy band pricer, shared by backtest, paper and live.

Model: the S&P 500 relative return between now and the close is Cauchy with
location ``x0`` and a scale that shrinks with time left in the session,

    gamma_t = gamma * seconds_to_close ** exponent

and the fair value of a "close in [lower, upper]" contract is the Cauchy mass of that band
in relative-return space. ``gamma = 5e-6`` and ``exponent = 3/5`` are the default fitted
constants; ``kmm calibrate`` refits them from data.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

DEFAULT_GAMMA = 0.000005
DEFAULT_EXPONENT = 3 / 5
DEFAULT_X0 = 0.0

_INV_PI = 1.0 / math.pi


def cauchy_cdf(x: float, loc: float = 0.0, scale: float = 1.0) -> float:
    """Cauchy CDF, written the way ``scipy.stats.cauchy.cdf`` evaluates it.

    Keeping the same operation order (``0.5 + (1/pi) * atan(z)``) makes results match scipy
    to the last bit in practice, so scipy is not a runtime dependency.
    """
    if scale <= 0:
        raise ValueError("scale must be positive")
    z = (x - loc) / scale
    return 0.5 + _INV_PI * math.atan(z)


@dataclass(frozen=True, slots=True)
class PricingParams:
    gamma: float = DEFAULT_GAMMA
    exponent: float = DEFAULT_EXPONENT
    x0: float = DEFAULT_X0


def time_scaled_gamma(seconds_to_close: float, params: PricingParams = PricingParams()) -> float:
    """Cauchy scale for the remaining session. Raises if the session is over."""
    if seconds_to_close <= 0:
        raise ValueError("no time left before the close")
    return params.gamma * seconds_to_close**params.exponent


def band_probability(
    spot: float,
    lower: float,
    upper: float,
    seconds_to_close: float,
    params: PricingParams = PricingParams(),
) -> float:
    """Probability that the index closes in ``[lower, upper]`` given ``spot`` now.

    Returns a number in [0, 1]. Raises ``ValueError`` when there is no time left, the
    scale underflows to zero, or the spot price is not positive.
    """
    if spot <= 0:
        raise ValueError("spot must be positive")
    if upper < lower:
        raise ValueError("upper must be >= lower")
    g = time_scaled_gamma(seconds_to_close, params)
    if g == 0:
        raise ValueError("time-scaled gamma underflowed to zero")
    hi = cauchy_cdf((upper - spot) / spot, params.x0, g)
    lo = cauchy_cdf((lower - spot) / spot, params.x0, g)
    return hi - lo
