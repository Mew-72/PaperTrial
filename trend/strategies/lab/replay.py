"""Causal paper wallet replay shared by weekly checks and research."""

import math

import pandas as pd

DAY = 86400


def replay(candidates, market, policy, stress=False):
    """Keep positions between reviews. Only realized results can influence later choices."""
    slots = 4 if market == "crypto" else 2
    open_positions = {}
    used = {}
    pnl = {}
    paused = set()
    cash = 5000.0
    frozen = False
    curve = [cash]
    closed = []

    def settle(until):
        nonlocal cash, frozen
        for pair, (exit_time, stake, profit) in sorted(
            open_positions.items(), key=lambda x: x[1][0]
        ):
            if exit_time <= until:
                del open_positions[pair]
                day = (exit_time + 19800) // DAY
                pnl[day] = pnl.get(day, 0) + profit
                if pnl[day] <= -100:
                    paused.add(day)
                cash += stake + profit
                curve.append(curve[-1] + profit)
                closed.append(profit)
                frozen |= bool(curve[-1] <= 4750)

    ordered = candidates.sort_values(
        ["stamp", "priority", "pair", "rule"], ascending=[True, False, True, True]
    )
    for r in ordered.itertuples():
        if (
            not all(
                math.isfinite(v)
                for v in (r.stamp, r.ended, r.net, r.stake, r.value, r.priority)
            )
            or r.stake <= 0
            or r.ended <= r.stamp
        ):
            raise ValueError("Invalid replay record")
        settle(r.stamp)
        day = (r.stamp + 19800) // DAY
        if (
            day in paused
            or used.get(day, 0) >= 4
            or frozen
            or r.pair in open_positions
            or len(open_positions) >= slots
            or r.stake > cash
        ):
            continue
        cash -= r.stake
        used[day] = used.get(day, 0) + 1
        extra = 0.005 if market == "crypto" else 0.001
        profit = r.net * r.stake / 100 - (extra * (r.stake + r.value) if stress else 0)
        open_positions[r.pair] = (r.ended, r.stake, profit)
    settle(float("inf"))
    if (
        open_positions
        or len(closed) != sum(used.values())
        or not math.isfinite(cash)
        or abs(curve[-1] - cash) > 1e-6
        or max(used.values(), default=0) > 4
    ):
        raise ValueError("Ledger mismatch")
    equity = pd.Series(curve)
    return {
        "market": market,
        "policy": policy,
        "cost": "stress" if stress else "baseline",
        "fills": len(closed),
        "wins": sum(p > 0 for p in closed),
        "days": len(used),
        "max_daily": max(used.values(), default=0),
        "net_inr": cash - 5000,
        "return_pct": 100 * (cash / 5000 - 1),
        "closed_dd_pct": 100 * (1 - equity / equity.cummax()).max(),
        "daily_pauses": len(paused),
        "frozen": frozen,
    }
