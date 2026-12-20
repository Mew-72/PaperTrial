"""Sensitivity to the wallet start date. No selection or training uses these results."""

import pandas as pd

import nse_history
import walk_data
from opportunities import CACHE, END
from research import RESULTS, START, TEST
from strategies.lab.models import DAY
from strategies.lab.replay import replay
from strategies.lab.rules import RULES, STOP, TARGET


def periods(market):
    df = pd.read_feather(CACHE / f"scored-{market}-False.feather")
    df["priority"] = df.vol
    runs = []
    for begin in range(START, TEST - 14 * DAY + 1, 14 * DAY):
        end = begin + 14 * DAY
        sample = df[
            (df.stamp >= begin)
            & (df.stamp < end - (3 * DAY if market == "crypto" else 0))
        ]
        if (sample.ended >= end).any():
            raise ValueError("Unresolved trade")
        groups = {k: sample[sample.rule == k] for k in RULES}
        groups["all"] = sample
        for name, mask in (
            ("model", sample.screen),
            ("adaptive", sample.selected & sample.wallet_pass),
        ):
            groups[name] = sample[mask].assign(priority=lambda frame: frame.edge)
        for name, group in groups.items():
            runs.append(
                dict(
                    start_ist=str(pd.Timestamp(begin + 19800, unit="s").date()),
                    **replay(group, market, name),
                )
            )
    return runs


def outcomes():
    """Count overlapping, settled hypothetical signals independently of fills."""
    records = []
    for market in ("crypto", "nse"):
        for holdout in (False, True):
            frame = pd.read_feather(CACHE / f"scored-{market}-{holdout}.feather")
            move = frame.value / frame.stake - 1
            target = move >= TARGET[market] - 1e-10
            records.append(
                {
                    "market": market,
                    "period": "holdout" if holdout else "walk",
                    "signals": len(frame),
                    "target_or_higher": int(target.sum()),
                    "target_pct": 100 * target.mean(),
                    "stop_or_lower": int((move <= -STOP[market] + 1e-10).sum()),
                    "mean_net_pct": frame.net.mean(),
                }
            )
    return pd.DataFrame(records)


def benchmarks():
    # Price indices for context. Gross returns, no assumption of a tradable
    # fractional Indian index position. Cash has zero return in both cases.
    rows = []
    for symbol, frame in (
        ("BTC/USDT", walk_data.load("BTC/USDT")),
        ("Nifty 50", pd.read_feather(nse_history.DATA / "NIFTY.feather")),
    ):
        t = frame.date.dt.as_unit("s").astype("int64")
        for label, a, b in (("walk", START, TEST), ("holdout", TEST, END)):
            sample = frame[(t >= a) & (t < b)]
            first, last = sample.open.iloc[0], sample.close.iloc[-1]
            rows.append(
                {
                    "period": label,
                    "benchmark": symbol,
                    "first_open": first,
                    "last_close": last,
                    "price_pct": 100 * (last / first - 1),
                    "cash_pct": 0,
                }
            )
    return pd.DataFrame(rows)


if __name__ == "__main__":
    data = pd.DataFrame(periods("crypto") + periods("nse"))
    grouped = (
        data.groupby(["market", "policy"])
        .agg(
            windows=("fills", "size"),
            trades=("fills", "sum"),
            profitable=("net_inr", lambda x: x.gt(0).sum()),
            freezes=("frozen", "sum"),
            median_inr=("net_inr", "median"),
            worst_inr=("net_inr", "min"),
            best_inr=("net_inr", "max"),
        )
        .reset_index()
    )
    for name, df in (
        ("outcomes", outcomes()),
        ("fortnights", data),
        ("stability", grouped),
        ("benchmarks", benchmarks()),
    ):
        df.to_csv(RESULTS / f"{name}.csv", index=False, float_format="%.5f")
    print(grouped.sort_values("median_inr", ascending=False).head(6))
