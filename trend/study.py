"""Compare the single-wallet strategies using native Freqtrade results."""

import argparse
import json
import os
import subprocess
import zipfile

import pandas as pd

from budget import allocation
from evaluate import LEGACY_COST, ROOT, WINDOWS, daily_equity, performance
from history import DATA, OTHER, PAIRS

# Freeze the reference amount for repeatability. Live wallets get a new INR quote.
WALLET = 54.19
LATER = "20240101-20261130"
RECENT = "20251201-20261130"
DAILY = ["Channel", "BandTrend", "SlowCross", "DualMomentum", "Dip", "QuietBreakout"]
FOUR_HOUR = ["FastChannel", "FastDip"]
COSTS = {"low": 0.0015, "high": 0.010}


def scenarios():
    for period in ("20210101-20231231", LATER, RECENT):
        for slots in (4, 1):
            yield period, slots, "1d", DAILY + (["Hold"] if slots == 4 else [])
            yield period, slots, "4h", FOUR_HOUR
    for label, period, _ in WINDOWS:
        if label == "annual" and period != RECENT:
            yield period, 4, "1d", ["QuietBreakout", "Hold"]
    for period in (LATER, RECENT):
        for variant in ("high", "low", "detail", "other"):
            yield period, 4, variant, ["QuietBreakout", "Hold"]


def backtest(period, slots, variant, names, reuse):
    directory = ROOT / "backtest_results" / "research" / f"{period}-{slots}-{variant}"
    directory.mkdir(parents=True, exist_ok=True)
    if not reuse:
        # Never forward Telegram or exchange overrides to offline comparisons.
        env = {k: v for k, v in os.environ.items() if not k.startswith("FREQTRADE__")}
        env.update(allocation(WALLET, slots))
        if variant == "other":
            env["FREQTRADE__EXCHANGE__PAIR_WHITELIST"] = json.dumps(
                [f"{coin}/USDT" for coin in OTHER]
            )
        timeframe = "4h" if variant == "4h" else "1d"
        command = [
            "freqtrade",
            "backtesting",
            "--userdir",
            ".",
            "-c",
            "config.json",
            "-i",
            timeframe,
            "--strategy-list",
            *names,
            "--cache",
            "none",
            "--timerange",
            period,
            "--backtest-directory",
            str(directory),
            "--fee",
            str(COSTS.get(variant, LEGACY_COST)),
        ]
        if variant == "detail":
            command += ["--timeframe-detail", "4h"]
        print(directory.name, flush=True)
        with (directory / "log").open("w") as log:
            subprocess.run(
                command,
                cwd=ROOT,
                env=env,
                stdout=log,
                stderr=subprocess.STDOUT,
                check=True,
            )
    name = json.loads((directory / ".last_result.json").read_text())["latest_backtest"]
    with zipfile.ZipFile(directory / name) as archive:
        return json.loads(archive.read(name.removesuffix(".zip") + ".json"))["strategy"]


def monthly_returns(equity, initial):
    """Include the starting cash and all inactive months, without resetting at month end."""
    ends = equity.resample("ME").last()
    return 100 * (ends / ends.shift(fill_value=initial) - 1)


def summarize(reuse):
    prices = {
        coin + "/USDT": pd.read_feather(DATA / f"{coin}_USDT-1d.feather")
        .set_index("date")
        .close
        for coin in PAIRS + OTHER
    }
    rows = []
    for period, slots, variant, names in scenarios():
        results = backtest(period, slots, variant, names, reuse)
        fee = COSTS.get(variant, LEGACY_COST)
        for name in names:
            r = results[name]
            cap = float(allocation(WALLET, slots)["FREQTRADE__STAKE_AMOUNT"])
            expected = OTHER if variant == "other" else PAIRS
            if (
                r["starting_balance"] != WALLET
                or r["max_open_trades"] != slots
                or r["stake_amount"] != cap
                or set(r["pairlist"]) != {coin + "/USDT" for coin in expected}
                or any(
                    t["stake_amount"] > cap + 1e-6 or t["is_short"] for t in r["trades"]
                )
            ):
                raise ValueError(f"Unexpected wallet/pairs for {name} in {period}")
            equity = daily_equity(r, prices, period, fee)
            months = monthly_returns(equity, WALLET)
            rows.append(
                dict(
                    period=period,
                    variant=variant,
                    slots=slots,
                    strategy=name,
                    cost_per_side=fee,
                    **performance(r, equity),
                    months=len(months),
                    profitable=int((months > 0).sum()),
                    above_5=int((months >= 5).sum()),
                    above_10=int((months >= 10).sum()),
                    median_pct=months.median(),
                    worst_pct=months.min(),
                )
            )
            if (period, slots, variant, name) == (LATER, 4, "1d", "QuietBreakout"):
                months.to_csv(
                    ROOT / "monthly.csv",
                    header=["return_pct"],
                    index_label="month_end_utc",
                    float_format="%.4f",
                )
    df = pd.DataFrame(rows)
    df.to_csv(ROOT / "study.csv", index=False, float_format="%.4f")
    print(df[df.strategy == "QuietBreakout"].round(4).to_string(index=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--reuse",
        action="store_true",
        help="Rebuild tables from existing, unchanged Freqtrade archives",
    )
    summarize(parser.parse_args().reuse)
