"""Refit the Cauchy scale model from recorded SPX ticks.

For each day, sample the index every ``step`` seconds and pair each sample with the day's
last tick (the close proxy): ``r = (S_close - S_t) / S_t`` with ``tau`` seconds left. The
model says ``r ~ Cauchy(0, gamma * tau ** exponent)``; ``gamma`` and ``exponent`` are fitted
by maximum likelihood. Samples within a day overlap, so the likelihood overstates how much
information there is: treat the fit as a sanity check, not a precise estimate.

Needs scipy (``pip install 'kmm[research]'``).
"""

from __future__ import annotations

import json
import math
from collections.abc import Iterable, Sequence
from dataclasses import asdict, dataclass, field
from pathlib import Path

from kmm.clock import ny_date, session_close
from kmm.model.pricing import DEFAULT_EXPONENT, DEFAULT_GAMMA
from kmm.sim.data import SpotTick, iter_events


@dataclass(frozen=True, slots=True)
class Sample:
    tau: float
    ret: float


def samples_from_ticks(ticks: Sequence[SpotTick], close_ts: float, step: float) -> list[Sample]:
    if not ticks:
        return []
    close_price = ticks[-1].price
    out: list[Sample] = []
    next_t = ticks[0].ts
    for t in ticks:
        if t.ts < next_t:
            continue
        tau = close_ts - t.ts
        if tau < step:
            break
        out.append(Sample(tau, (close_price - t.price) / t.price))
        next_t = t.ts + step
    return out


def neg_log_likelihood(samples: Iterable[Sample], gamma: float, exponent: float) -> float:
    total = 0.0
    for s in samples:
        g = gamma * s.tau**exponent
        total += math.log(math.pi * g) + math.log1p((s.ret / g) ** 2)
    return total


def coverage(samples: Sequence[Sample], gamma: float, exponent: float) -> float:
    """Share of samples with ``|r| <= gamma_t``; a well-specified Cauchy gives 0.5."""
    if not samples:
        return float("nan")
    inside = sum(1 for s in samples if abs(s.ret) <= gamma * s.tau**exponent)
    return inside / len(samples)


@dataclass
class CalibrationReport:
    days: list[str]
    samples: int
    step: float
    gamma: float
    exponent: float
    nll: float
    default_gamma: float = DEFAULT_GAMMA
    default_exponent: float = DEFAULT_EXPONENT
    default_nll: float = 0.0
    coverage: float = 0.0
    default_coverage: float = 0.0
    per_day: dict[str, int] = field(default_factory=dict)
    note: str = (
        "overlapping samples within a day; few days; use as a sanity check, not a precise fit"
    )

    def to_json(self) -> str:
        return json.dumps(asdict(self), indent=2)

    def summary(self) -> str:
        return (
            f"days={len(self.days)} samples={self.samples} step={self.step:g}s\n"
            f"fitted : gamma={self.gamma:.3e} exponent={self.exponent:.4f} "
            f"nll={self.nll:.2f} coverage={self.coverage:.3f}\n"
            f"default: gamma={self.default_gamma:.3e} exponent={self.default_exponent:.4f} "
            f"nll={self.default_nll:.2f} coverage={self.default_coverage:.3f}"
        )


def fit(samples: Sequence[Sample]) -> tuple[float, float, float]:
    """MLE of ``(gamma, exponent)``; returns ``(gamma, exponent, nll)``."""
    try:
        from scipy.optimize import minimize
    except ImportError as exc:  # pragma: no cover
        raise RuntimeError("calibration needs scipy: pip install 'kmm[research]'") from exc
    if len(samples) < 3:
        raise ValueError("need at least 3 samples")

    def objective(x: Sequence[float]) -> float:
        return neg_log_likelihood(samples, math.exp(x[0]), x[1])

    x0 = [math.log(DEFAULT_GAMMA), DEFAULT_EXPONENT]
    res = minimize(objective, x0, method="Nelder-Mead", options={"xatol": 1e-6, "fatol": 1e-8})
    gamma, exponent = math.exp(res.x[0]), float(res.x[1])
    return gamma, exponent, float(res.fun)


def calibrate_files(paths: Sequence[str | Path], step: float = 60.0) -> CalibrationReport:
    all_samples: list[Sample] = []
    per_day: dict[str, int] = {}
    for path in paths:
        ticks = [e for e in iter_events(path) if isinstance(e, SpotTick)]
        if not ticks:
            continue
        day = ny_date(ticks[0].ts)
        s = samples_from_ticks(ticks, session_close(day).timestamp(), step)
        per_day[str(day)] = len(s)
        all_samples.extend(s)
    gamma, exponent, nll = fit(all_samples)
    return CalibrationReport(
        days=sorted(per_day),
        samples=len(all_samples),
        step=step,
        gamma=gamma,
        exponent=exponent,
        nll=nll,
        default_nll=neg_log_likelihood(all_samples, DEFAULT_GAMMA, DEFAULT_EXPONENT),
        coverage=coverage(all_samples, gamma, exponent),
        default_coverage=coverage(all_samples, DEFAULT_GAMMA, DEFAULT_EXPONENT),
        per_day=per_day,
    )
