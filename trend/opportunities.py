"""Generate independent, timestamped outcomes. Entry follows the signal's close."""

import argparse

import numpy as np
import pandas as pd

import nse_history
import walk_data
from strategies.lab.india import NSE
from strategies.lab.rules import (
    COIN_STAKE,
    CRYPTO_FEE,
    FEATURES,
    POLICY,
    RULES,
    STOCK_STAKE,
    enrich,
    stock_cost,
    trade_plan,
)

CACHE = walk_data.DATA.parents[1] / "backtest_results" / POLICY
END = int(pd.Timestamp(walk_data.HOLDOUT_END, tz="UTC").timestamp())


def settle(df, market, pair, delivery=False):
    """Enter at next open and check stops before targets. Never label unfinished trades."""
    stock = market == "nse"
    opens, high, low = (df[col].to_numpy() for col in ("open", "high", "low"))
    stamp = df.date.dt.as_unit("s").astype("int64").to_numpy()
    minute = ((stamp + 19800) // 60) % 1440
    all_entries = []
    for rule, info in RULES.items():
        starts = np.flatnonzero(df[rule]) + 1
        starts = starts[starts < len(df)]
        starts = starts[stamp[starts] - stamp[starts - 1] == 300]
        if stock:
            starts = starts[(minute[starts] >= 560) & (minute[starts] < 880)]
        records = []
        for i in starts:
            price = opens[i]
            shares = int(STOCK_STAKE / price) if stock else 0
            if stock and not shares:
                continue
            stake = shares * price if stock else COIN_STAKE
            hold = info.hours * 3600
            if stock and not delivery:
                hold = min(hold, (910 - minute[i]) * 60)
            end = stamp.searchsorted(stamp[i] + hold)
            if end >= len(stamp):
                continue
            # No invented close-outs on historical days with missing late-session bars.
            if stock and not delivery and stamp[end] != stamp[i] + hold:
                continue
            plan = trade_plan(market, price, stake)
            if not plan.allowed:
                raise ValueError(
                    "Research baseline does not satisfy the net reward rule"
                )
            stop, target = plan.stop, plan.target
            hits = np.flatnonzero((low[i:end] <= stop) | (high[i:end] >= target))
            if len(hits):
                j = i + hits[0]
                out = min(stop, opens[j]) if low[j] <= stop else target
                known = stamp[j] + 300
            else:
                out, known = opens[end], stamp[end]
            value = stake * out / price
            cost = (
                stock_cost(stake, value, delivery=delivery)
                if stock
                else CRYPTO_FEE * (stake + value)
            )
            records.append(
                (
                    i - 1,
                    stamp[i],
                    known,
                    stake,
                    value,
                    100 * (value - stake - cost) / stake,
                )
            )
        if not records:
            continue
        samples = pd.DataFrame(
            records, columns=["idx", "stamp", "ended", "stake", "value", "net"]
        )
        features = df.iloc[samples.pop("idx")][list(FEATURES)].reset_index(drop=True)
        samples["rule"] = rule
        samples["pair"] = pair
        all_entries.append(pd.concat([samples, features], axis=1))
    return pd.concat(all_entries, ignore_index=True) if all_entries else pd.DataFrame()


def candidates(market):
    stock = market == "nse"

    def bars(pair):
        return (
            pd.read_feather(nse_history.DATA / f"{pair}.feather")
            if stock
            else walk_data.load(pair)
        )

    reference = bars("NIFTY" if stock else "BTC/USDT")
    output = {market: []}
    if stock:
        output["delivery"] = []
    for pair in NSE if stock else walk_data.PAIRS:
        df = bars(pair)
        if not reference.date.equals(df.date):
            raise ValueError(f"{pair} doesn't match benchmark timestamps")
        df = enrich(df, reference, market)
        output[market].append(settle(df, market, pair))
        if stock:
            output["delivery"].append(settle(df, market, pair, True))
    CACHE.mkdir(parents=True, exist_ok=True)
    for name, frames in output.items():
        samples = (
            pd.concat(frames, ignore_index=True)
            .sort_values(["stamp", "pair", "rule"])
            .reset_index(drop=True)
        )
        samples.to_feather(CACHE / f"{name}.feather")
        print(name, len(samples), flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("markets", nargs="*", default=["crypto", "nse"])
    for name in parser.parse_args().markets:
        candidates(name)
