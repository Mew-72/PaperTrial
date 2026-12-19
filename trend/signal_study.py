"""Replay every independent signal, including those a single wallet cannot take."""

import numpy as np
import pandas as pd

from multi_history import DATA, PAIRS, ROOT
from multi_study import BASE, STRESS
from strategies.portfolio import INTERVALS, RULES, indicators


def outcomes(df, name):
    """Next-open entries/exits, with stops checked on every intervening 5m low."""
    opens = df.open.to_numpy()
    lows = df.low.to_numpy()
    exits = np.flatnonzero(df["exit_" + name]) + 1
    _, stop_ratio, minutes = RULES[name]
    for i in np.flatnonzero(df[name]) + 1:
        if i >= len(df):
            continue
        index = exits.searchsorted(i, side="right")
        end = exits[index] if index < len(exits) else len(df)
        if minutes:
            end = min(end, i + minutes // 5)
        stop = opens[i] * (1 - stop_ratio)
        hits = np.flatnonzero(lows[i:end] <= stop)
        if len(hits):
            price = min(stop, opens[i + hits[0]])
        elif end < len(df):
            price = opens[end]
        else:
            yield np.nan  # still open at the sample boundary
            continue
        yield price / opens[i]


def study():
    samples = {name: [] for name in RULES}
    for pair in PAIRS:

        def bars(tf, pair=pair):
            return pd.read_feather(DATA / f"{pair.replace('/', '_')}-{tf}.feather")

        frame = indicators(bars("5m"), bars)
        frame = frame[frame.date >= pd.Timestamp("2025-12-01", tz="UTC")]
        for name in RULES:
            samples[name].extend(outcomes(frame, name))
    rows = []
    for name, values in samples.items():
        gross = pd.Series(values).dropna()
        for fee in (BASE, STRESS):
            net = 100 * (gross * (1 - fee) - (1 + fee))
            rows.append(
                {
                    "rule": name,
                    "timeframe": INTERVALS[name],
                    "fee_per_side": fee,
                    "closed": len(net),
                    "open": len(values) - len(net),
                    "win_pct": 100 * (net > 0).mean(),
                    "avg_net_pct_of_stake": net.mean(),
                    "median_net_pct_of_stake": net.median(),
                }
            )
    return pd.DataFrame(rows)


if __name__ == "__main__":
    result = study()
    result.to_csv(ROOT / "signal_results.csv", index=False, float_format="%.4f")
    print(result.round(4).to_string(index=False))
