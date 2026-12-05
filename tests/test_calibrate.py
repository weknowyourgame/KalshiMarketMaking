import json
import math
import random
from pathlib import Path

import pytest

from kmm.calibrate import (
    Sample,
    calibrate_files,
    coverage,
    fit,
    neg_log_likelihood,
    samples_from_ticks,
)
from kmm.cli import main
from kmm.sim.data import SpotTick

pytest.importorskip("scipy")
DATA = Path(__file__).resolve().parents[1] / "data"


def test_samples_from_ticks() -> None:
    ticks = [SpotTick("", float(t), 100.0 + t / 100) for t in range(0, 1000, 10)]
    s = samples_from_ticks(ticks, close_ts=1000.0, step=100.0)
    assert [x.tau for x in s] == [1000.0 - t for t in range(0, 901, 100)]
    assert s[0].ret == pytest.approx((ticks[-1].price - 100.0) / 100.0)


def test_fit_recovers_synthetic_parameters() -> None:
    rng = random.Random(3)
    gamma, exponent = 2e-5, 0.5
    samples = []
    for _ in range(4000):
        tau = rng.uniform(60, 23400)
        g = gamma * tau**exponent
        samples.append(Sample(tau, g * math.tan(math.pi * (rng.random() - 0.5))))
    g_hat, e_hat, nll = fit(samples)
    assert e_hat == pytest.approx(exponent, abs=0.05)
    assert g_hat == pytest.approx(gamma, rel=0.5)
    assert nll <= neg_log_likelihood(samples, gamma, exponent) + 1e-6
    assert coverage(samples, g_hat, e_hat) == pytest.approx(0.5, abs=0.03)


def test_calibrate_recorded_days_and_cli(tmp_path, capsys) -> None:
    files = sorted(DATA.glob("*.csv"))
    report = calibrate_files(files, step=120)
    assert report.days == ["2023-04-10", "2023-04-13", "2023-04-14"]
    assert report.nll <= report.default_nll
    assert report.gamma > 0
    out = tmp_path / "cal.json"
    assert main(["calibrate", *map(str, files), "--report", str(out), "--step", "120"]) == 0
    assert json.loads(out.read_text())["samples"] == report.samples
    assert "fitted" in capsys.readouterr().out
