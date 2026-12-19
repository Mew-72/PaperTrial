"""Run Freqtrade with a fresh wallet per window and report liquidation equity."""

import json
import subprocess
import zipfile
from pathlib import Path

import pandas as pd

from history import DATA, PAIRS

ROOT = Path(__file__).resolve().parent
RESULTS = ROOT / "backtest_results" / "comparison"
LEGACY_COST = 0.0065  # Keep the original four-pair CSV studies reproducible.
WINDOWS = [
    ("early", "20210101-20231231", LEGACY_COST),
    ("later", "20240101-20261130", LEGACY_COST),
    ("higher_cost", "20240101-20261130", 0.01),
]
for year in range(2021, 2026):
    WINDOWS.append(("annual", f"{year}1201-{year + 1}1130", LEGACY_COST))
    if year < 2025:
        WINDOWS.append(("annual", f"{year + 1}0601-{year + 2}0531", LEGACY_COST))


def run(period, fee):
    RESULTS.mkdir(parents=True, exist_ok=True)
    subprocess.run(
        [
            "freqtrade",
            "backtesting",
            "--backtest-directory",
            str(RESULTS),
            "--userdir",
            ".",
            "-c",
            "config.json",
            "-i",
            "1d",
            "--strategy-list",
            "Channel",
            "SmallChannel",
            "Hold",
            "--cache",
            "none",
            "--timerange",
            period,
            "--fee",
            str(fee),
        ],
        cwd=ROOT,
        check=True,
    )
    latest = json.loads((RESULTS / ".last_result.json").read_text())
    path = RESULTS / latest["latest_backtest"]
    with zipfile.ZipFile(path) as archive:
        return json.loads(archive.read(path.stem + ".json"))["strategy"]


def daily_equity(result, prices, period, fee):
    """Value open positions daily, including the estimated cost to exit."""
    start, end = period.split("-")
    days = pd.date_range(start, end, tz="UTC", freq="D")
    if (
        pd.Timestamp(result["backtest_start"], tz="UTC") != days[0]
        or pd.Timestamp(result["backtest_end"], tz="UTC") != days[-1]
    ):
        raise ValueError(f"Partial data for {period}")
    initial = result["starting_balance"]
    equity = pd.Series(float(initial), index=days)
    trades = result["trades"]
    for trade in trades:
        if trade["fee_open"] != fee or trade["fee_close"] != fee:
            raise ValueError("Unexpected simulated fees")
        entry = pd.Timestamp(trade["open_date"]).normalize()
        exit_day = pd.Timestamp(trade["close_date"]).normalize()
        open_days = days[(days >= entry) & (days < exit_day)]
        proceeds = prices[trade["pair"]].loc[open_days] * (1 - fee)
        basis = trade["open_rate"] * (1 + fee)
        equity.loc[open_days] += trade["amount"] * (proceeds - basis)
        equity.loc[exit_day:] += trade["profit_abs"]

    if abs(equity.iloc[-1] - result["final_balance"]) > 0.0001:
        raise ValueError("Equity does not match Freqtrade")
    return equity


def metrics(result, prices, period, fee):
    equity = daily_equity(result, prices, period, fee)
    return performance(result, equity)


def performance(result, equity):
    initial = result["starting_balance"]
    trades = result["trades"]
    peak = equity.cummax().clip(lower=initial)
    return {
        "trades": len(trades),
        "wins": sum(t["profit_abs"] > 0 for t in trades),
        "net_pct": 100 * (equity.iloc[-1] / initial - 1),
        "drawdown_pct": 100 * (1 - equity / peak).max(),
        "best_trade_usdt": max((t["profit_abs"] for t in trades), default=0),
    }


def report(runner=run):
    prices = {
        coin + "/USDT": pd.read_feather(DATA / f"{coin}_USDT-1d.feather")
        .set_index("date")
        .close
        for coin in PAIRS
    }
    rows = []
    for label, period, fee in WINDOWS:
        results = runner(period, fee)
        if len(results["Hold"]["trades"]) != len(PAIRS):
            raise ValueError("Passive benchmark did not fill all four positions")
        for name, cap in {"Channel": 12, "SmallChannel": 6, "Hold": 12}.items():
            result = results[name]
            if result["starting_balance"] != 60 or any(
                t["stake_amount"] > cap + 0.0001 or t["is_short"]
                for t in result["trades"]
            ):
                raise ValueError(f"Unexpected wallet or exposure for {name}")
            rows.append(
                {
                    "sample": label,
                    "period": period,
                    "cost_per_side": fee,
                    "strategy": name,
                    **metrics(result, prices, period, fee),
                }
            )
    table = pd.DataFrame(rows)
    table.to_csv(ROOT / "results.csv", index=False, float_format="%.4f")
    print(table.round(4).to_string(index=False))


if __name__ == "__main__":
    report()
