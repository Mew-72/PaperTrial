"""Time-ordered weekly comparisons with a separate, frozen December test."""

import argparse
from datetime import UTC, datetime
from pathlib import Path

import pandas as pd

from opportunities import CACHE, END
from strategies.lab.models import ARTIFACTS, DAY, Ensemble
from strategies.lab.replay import replay
from strategies.lab.rules import RULES

ROOT = Path(__file__).resolve().parent
START = int(pd.Timestamp("2026-06-01", tz="Asia/Kolkata").timestamp())
TEST = int(pd.Timestamp("2026-12-01", tz="UTC").timestamp())
RESULTS = ROOT / "research"


def predict(events, market, holdout):
    first, final = (TEST, END) if holdout else (START, TEST)
    step = END - TEST if holdout else 7 * DAY
    # Disable the final three days of crypto entries for *every* rule to give
    # even the longest exit the same opportunity to resolve before the boundary.
    stop = final - (3 * DAY if market == "crypto" else 0)
    chunks = []
    for cutoff in range(first, stop, step):
        model = Ensemble.fit(market, events, cutoff)
        future = events[
            (events.stamp >= cutoff) & (events.stamp < min(cutoff + step, stop))
        ]
        if not future.empty:
            chunks.append(
                model.predict(future).assign(version=cutoff, wallet_pass=model.ready)
            )
            if not holdout:
                old = Ensemble.fit(market, events, cutoff, guard=False)
                chunks[-1]["old"] = old.predict(future).selected
    out = pd.concat(chunks)
    if (out.stamp < out.version).any() or (out.ended >= final).any():
        raise ValueError("Window boundary violation")
    return out


def compare(market, holdout):
    raw = pd.read_feather(CACHE / f"{market}.feather")
    assessed = predict(raw, market, holdout)
    assessed.to_feather(CACHE / f"scored-{market}-{holdout}.feather")
    summary = []
    for name, signals in assessed.groupby("rule"):
        summary.append(
            {
                "market": market,
                "rule": name,
                "signals": len(signals),
                "mean_net_pct": signals.net.mean(),
                "median_net_pct": signals.net.median(),
                "win_pct": 100 * signals.net.gt(0).mean(),
                "model_pass": signals.screen.sum(),
                "verified_pass": signals.selected.sum(),
            }
        )
    wallets = []
    assessments = assessed.assign(priority=assessed.vol)
    for name in RULES:
        wallets.append(replay(assessments[assessments.rule == name], market, name))
    if not holdout:
        wallets.append(
            replay(
                assessments[assessments.old].assign(priority=lambda frame: frame.edge),
                market,
                "first_selector",
            )
        )
    for name, mask in (
        ("all", assessments.vol >= 0),
        ("model", assessed.screen),
        ("verified", assessed.selected),
        ("adaptive", assessed.selected & assessed.wallet_pass),
    ):
        rows = assessments[mask].copy()
        if name != "all":
            rows["priority"] = rows.edge
        for stress in [False, True]:
            wallets.append(replay(rows, market, name, stress))
    return summary, wallets


def run(holdout):
    out = "holdout" if holdout else "walk"
    RESULTS.mkdir(exist_ok=True)
    signals = []
    wallets = []
    for market in ("crypto", "nse"):
        s, w = compare(market, holdout)
        signals.extend(s)
        wallets.extend(w)
        print(pd.DataFrame(w).tail(6).round(3).to_string(index=False), flush=True)
    delivery = pd.read_feather(CACHE / "delivery.feather")
    first, last = (TEST, END) if holdout else (START, TEST)
    rows = delivery[(delivery.stamp >= first) & (delivery.stamp < last - 6 * DAY)]
    wallets.append(replay(rows.assign(priority=rows.vol), "nse", "delivery_comparison"))
    for name, result in (("signals", signals), ("wallets", wallets)):
        pd.DataFrame(result).to_csv(
            RESULTS / f"{out}_{name}.csv", index=False, float_format="%.5f"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("stage", choices=("walk", "holdout", "package"))
    stage = parser.parse_args().stage
    if stage == "package":
        if datetime.now(UTC).timestamp() < END:
            raise SystemExit("Dataset is not yet complete")
        for market in ("crypto", "nse"):
            events=pd.read_feather(CACHE / f"{market}.feather")
            model=Ensemble.fit(market,events,END)
            model.seed(events)
            model.save(ARTIFACTS / f"{market}.json")
            print(market, model.card, model.wallet)
    else:
        run(stage == "holdout")
