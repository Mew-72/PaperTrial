"""Replay MultiSignal in native Freqtrade with the same wallet and two fee models."""

import argparse
import json
import os
import subprocess
import zipfile
from collections import Counter

import pandas as pd

from budget import allocation
from multi_history import DATA, END, PAIRS, ROOT
from strategies.portfolio import DAILY_LIMIT, IST
from study import WALLET

BASE = json.loads((ROOT / "config.json").read_text())["fee"]
STRESS = 0.0065


def replay(start, fee, reuse):
    directory = ROOT / "backtest_results" / f"multi-{start}-{fee}"
    directory.mkdir(parents=True, exist_ok=True)
    if not reuse:
        env = {k: v for k, v in os.environ.items() if not k.startswith("FREQTRADE__")}
        env.update(allocation(WALLET, 4))
        command = [
            "freqtrade",
            "backtesting",
            "--userdir",
            ".",
            "--datadir",
            str(DATA),
            "-c",
            "config.json",
            "-c",
            "multi.json",
            "-s",
            "MultiSignal",
            "--timerange",
            start + "-" + END.replace("-", ""),
            "--cache",
            "none",
            "--backtest-directory",
            str(directory),
            "--fee",
            str(fee),
        ]
        print(f"Running {directory.name}", flush=True)
        with (directory / "log").open("w") as log:
            subprocess.run(
                command,
                env=env,
                cwd=ROOT,
                check=True,
                stdout=log,
                stderr=subprocess.STDOUT,
            )
    archive = (
        directory
        / json.loads((directory / ".last_result.json").read_text())["latest_backtest"]
    )
    with zipfile.ZipFile(archive) as z:
        return json.loads(z.read(archive.stem + ".json"))["strategy"]["MultiSignal"]


def summary(result, start, fee):
    trades = result["trades"]
    cap = float(allocation(WALLET, 4)["FREQTRADE__STAKE_AMOUNT"])
    days = Counter(pd.Timestamp(t["open_date"]).tz_convert(IST).date() for t in trades)
    if (
        result["starting_balance"] != WALLET
        or set(result["pairlist"]) != set(PAIRS)
        or result["max_open_trades"] != 4
        or max(days.values(), default=0) > DAILY_LIMIT
        or pd.Timestamp(result["backtest_start"], tz="UTC")
        != pd.Timestamp(start, tz="UTC")
        or pd.Timestamp(result["backtest_end"], tz="UTC")
        != pd.Timestamp(END, tz="UTC") - pd.Timedelta(minutes=5)
        or any(
            t["fee_open"] != fee
            or t["fee_close"] != fee
            or t["is_short"]
            or t["stake_amount"] > cap + 1e-6
            or int(t["enter_tag"].split("@")[1])
            != int(pd.Timestamp(t["open_date"]).timestamp())
            for t in trades
        )
    ):
        raise ValueError(
            "Check historical coverage, fees, signal times, sizing or daily cap"
        )
    return {
        "start": start,
        "end_exclusive": END,
        "fee_per_side": fee,
        "trades": len(trades),
        "wins": sum(t["profit_abs"] > 0 for t in trades),
        "active_days": len(days),
        "max_entries_ist": max(days.values(), default=0),
        "net_pct": 100 * (result["final_balance"] / WALLET - 1),
        "closed_drawdown_pct": 100 * result["max_drawdown_account"],
        "last_entry_utc": trades[-1]["open_date"] if trades else "",
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--reuse", action="store_true")
    args = parser.parse_args()
    rows = []
    for start in ("20251201", "20260901", "20261101"):
        for fee in (BASE, STRESS):
            row = summary(replay(start, fee, args.reuse), start, fee)
            rows.append(row)
            print(row, flush=True)
    pd.DataFrame(rows).to_csv(
        ROOT / "multi_results.csv", index=False, float_format="%.4f"
    )
