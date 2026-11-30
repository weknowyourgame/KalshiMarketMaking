import math
import random

import pytest

from kmm.model.pricing import (
    PricingParams,
    band_probability,
    cauchy_cdf,
    time_scaled_gamma,
)

scipy_stats = pytest.importorskip("scipy.stats")


def test_cauchy_cdf_matches_scipy() -> None:
    rng = random.Random(1)
    for _ in range(300):
        x = rng.uniform(-0.05, 0.05)
        scale = 10 ** rng.uniform(-6, -1)
        ours = cauchy_cdf(x, 0.0, scale)
        theirs = float(scipy_stats.cauchy.cdf(x, 0.0, scale))
        assert ours == pytest.approx(theirs, abs=1e-15)
        assert round(ours * 100) == round(theirs * 100)


def test_cauchy_cdf_basics() -> None:
    assert cauchy_cdf(0.0) == 0.5
    assert cauchy_cdf(1.0) == pytest.approx(0.75)
    with pytest.raises(ValueError):
        cauchy_cdf(0.0, 0.0, 0.0)


def test_time_scaled_gamma() -> None:
    p = PricingParams(gamma=2.0, exponent=0.5)
    assert time_scaled_gamma(16.0, p) == 8.0
    with pytest.raises(ValueError):
        time_scaled_gamma(0.0)
    with pytest.raises(ValueError):
        time_scaled_gamma(-5.0)


def test_band_probability_properties() -> None:
    # At the centre of a band the mass is largest and symmetric.
    centre = band_probability(4100.0, 4075.0, 4125.0, 3600.0)
    left = band_probability(4090.0, 4075.0, 4125.0, 3600.0)
    right = band_probability(4110.0, 4075.0, 4125.0, 3600.0)
    assert 0 < left < centre < 1
    assert left == pytest.approx(right, rel=1e-3)
    # Less time left -> more confident.
    assert band_probability(4100.0, 4075.0, 4125.0, 60.0) > centre
    # Far outside the band -> near zero.
    assert band_probability(4500.0, 4075.0, 4125.0, 60.0) < 0.01


def test_band_probability_rejects_bad_input() -> None:
    with pytest.raises(ValueError):
        band_probability(0.0, 1.0, 2.0, 10.0)
    with pytest.raises(ValueError):
        band_probability(100.0, 2.0, 1.0, 10.0)
    with pytest.raises(ValueError):
        band_probability(100.0, 1.0, 2.0, 0.0)
    assert not math.isnan(band_probability(100.0, 99.0, 101.0, 1e-9))
