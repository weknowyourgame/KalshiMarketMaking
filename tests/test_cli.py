import argparse
from pathlib import Path

import pytest

from kmm.cli import build_parser, check_live_flags, main

DATA = Path(__file__).resolve().parents[1] / "data"


def test_help_mentions_modes(capsys) -> None:
    with pytest.raises(SystemExit):
        main(["--help"])
    out = capsys.readouterr().out
    for word in ("backtest", "paper", "live", "calibrate", "--i-understand", "DEMO"):
        assert word in out


def test_backtest_reference_profile(capsys, tmp_path) -> None:
    rc = main(
        [
            "backtest",
            str(DATA / "apr-14-combined.csv"),
            "--profile",
            "reference",
            "--out",
            str(tmp_path),
        ]
    )
    assert rc == 0
    out = capsys.readouterr().out
    assert "2023-04-14" in out and "17.45" in out
    assert (tmp_path / "apr-14-combined-fills.csv").exists()


def test_prod_requires_both_flags() -> None:
    parser = build_parser()
    args = parser.parse_args(["live", "--env", "prod"])
    with pytest.raises(SystemExit):
        check_live_flags(args, "prod")
    args = parser.parse_args(["live", "--env", "prod", "--live"])
    with pytest.raises(SystemExit):
        check_live_flags(args, "prod")
    args = parser.parse_args(["live", "--env", "prod", "--live", "--i-understand"])
    check_live_flags(args, "prod")
    check_live_flags(argparse.Namespace(), "demo")


def test_live_and_paper_need_credentials(monkeypatch, tmp_path) -> None:
    monkeypatch.chdir(tmp_path)  # no .env here
    for var in ("KMM_KALSHI_KEY_ID", "KMM_KALSHI_PRIVATE_KEY_PATH"):
        monkeypatch.delenv(var, raising=False)
    monkeypatch.setenv("KMM_RUN_DIR", str(tmp_path / "runs"))
    with pytest.raises(SystemExit, match="KMM_KALSHI_KEY_ID"):
        main(["paper"])
    with pytest.raises(SystemExit, match="production"):
        main(["live", "--env", "prod"])
