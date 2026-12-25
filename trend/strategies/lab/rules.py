"""Finite-window features and local entry rules. Called only on completed bars."""

from math import isfinite
from typing import NamedTuple

import numpy as np
import pandas as pd

from .india import IST


class Rule(NamedTuple):
    hours: int
    reason: str


RULES = {
    "channel": Rule(12, "6h high on twice normal volume"),
    "pullback": Rule(12, "trend pullback regained the short average"),
    "squeeze": Rule(24, "volatility expanded above a compressed band"),
    "vwap": Rule(6, "price reclaimed the rolling volume-weighted average"),
    "oversold": Rule(6, "RSI recovered above 30"),
    "flush": Rule(4, "volume spike and lower wick following a sharp fall"),
    "support": Rule(8, "a new low failed and price recovered support"),
    "range": Rule(3, "recovery from the lower band in a flat market"),
    "acceleration": Rule(24, "short momentum crossed above longer momentum"),
    "drift": Rule(48, "4h average crossed above a rising longer trend"),
    "leader": Rule(24, "stronger than the benchmark during a rising market"),
    "laggard": Rule(6, "rebound after underperforming a stable benchmark"),
    "panic": Rule(12, "benchmark selloff followed by a broad rebound"),
    "session": Rule(8, "break above the first half hour of the session"),
    "continuation": Rule(72, "new long-window high with persistent momentum"),
    "shock": Rule(24, "large down move stopped making new lows"),
}
FEATURES = (
    "r15",
    "r60",
    "r240",
    "rday",
    "atr",
    "rsi",
    "z",
    "vol",
    "distance",
    "efficiency",
    "wick",
    "benchmark",
    "relative",
    "correlation",
    "hour_sin",
    "hour_cos",
)
WARMUP = 310
# Price thresholds, excluding commissions. A smaller move is typical in NSE cash stocks.
STOP = {"crypto": 0.015, "nse": 0.006}
LEGACY_TARGET = {"crypto": 0.032, "nse": 0.013}
# Entry is at the ask and exit thresholds are executable bids. Fixed gross
# targets are tested as-is. Never stretch a target to make a trade qualify.
TARGET = {"crypto": 0.058, "nse": 0.034}
MIN_REWARD = 3.0
POLICY = "net3-v2"
CRYPTO_FEE = 0.0015
# Sample standard Upstox cash brokerage. Extra execution allowance per side.
SLIP = 0.0005
STOCK_STAKE = 2100
COIN_STAKE = 1237.5


def stock_cost(buy, sell, *, delivery=False):
    """Round-trip INR charges including the estimated spread/slippage allowance."""
    total = buy + sell
    brokerage = 40 if delivery else min(20, buy * 0.001) + min(20, sell * 0.001)
    stt = total * 0.001 if delivery else sell * 0.00025
    stamp = buy * (0.00015 if delivery else 0.00003)
    taxable = brokerage + (20 if delivery else 0) + total * 0.000032
    return 1.18 * taxable + stt + stamp + total * (SLIP + 0.000001)


class TradePlan(NamedTuple):
    entry: float
    stop: float
    target: float
    stake: float
    risk: float
    reward: float
    ratio: float

    @property
    def allowed(self):
        return (
            all(isfinite(v) for v in self)
            and 0 < self.stop < self.entry < self.target
            and self.risk > 0
            and self.ratio >= MIN_REWARD
        )


def trade_plan(market, entry, stake, fee=CRYPTO_FEE, *, impact_bps=0.0):
    """Net loss at the stop vs net gain at target in the wallet's quote currency."""
    if (
        not all(isfinite(x) for x in (entry, stake, fee, impact_bps))
        or min(entry, stake) <= 0
        or min(fee, impact_bps) < 0
    ):
        raise ValueError("Invalid trade inputs")

    def pnl(move):
        value = stake * (1 + move)
        costs = stock_cost(stake, value) if market == "nse" else fee * (stake + value)
        return value - stake - costs - stake * impact_bps / 10000

    risk = -pnl(-STOP[market])
    reward = pnl(TARGET[market])
    return TradePlan(
        entry,
        entry * (1 - STOP[market]),
        entry * (1 + TARGET[market]),
        stake,
        risk,
        reward,
        reward / risk,
    )


def clean(df, market):
    """Exclude unfinished/missing intervals and badly formed OHLCV from live entries."""
    if len(df) < WARMUP:
        return False
    section = df.iloc[-WARMUP:]
    if not section.date.is_monotonic_increasing or section.date.duplicated().any():
        return False
    if not section.date.dt.floor("5min").equals(section.date):
        return False
    gaps = section.date.diff().iloc[1:] != pd.Timedelta(minutes=5)
    if market == "nse":
        local = section.date.dt.tz_convert(IST)
        minute = local.dt.hour * 60 + local.dt.minute
        # Accept overnight/weekend breaks only between complete sessions.
        overnight = (
            local.dt.date.ne(local.shift().dt.date)
            & minute.shift().eq(925)
            & minute.eq(555)
        )
        gaps &= ~overnight.iloc[1:]
    elif (section.volume == 0).any():
        # Freqtrade fills missing crypto bars with flat zero-volume candles.
        return False
    cols = ["open", "high", "low", "close"]
    return bool(
        not gaps.any()
        and np.isfinite(section[cols + ["volume"]]).all().all()
        and (section[cols] > 0).all().all()
        and (section.volume >= 0).all()
        and (section.low <= section[["open", "close"]].min(axis=1)).all()
        and (section.high >= section[["open", "close"]].max(axis=1)).all()
    )


def cross(a, b):
    return (a > b) & (a.shift() <= (b.shift() if isinstance(b, pd.Series) else b))


def enrich(df, reference, market):
    """5m bars with trailing 15m, 1h, 4h and day context. No future or centered windows."""
    c, h, l, v = df.close, df.high, df.low, df.volume
    stock = market == "nse"
    day = 75 if stock else 288
    scale = 0.45 if stock else 1.0
    ref = df.date.map(reference.set_index("date").close)
    r = c.pct_change(fill_method=None)
    m = c.rolling(24).mean()
    slow = c.rolling(96).mean()
    long = c.rolling(day).mean()
    fast = c.rolling(9).mean()
    medium = c.rolling(48).mean()
    prev = h.shift().rolling(72).max()
    floor = l.shift().rolling(36).min()
    sd = c.rolling(24).std()
    vwap = (c * v).rolling(48).sum() / v.rolling(48).sum().replace(0, np.nan)
    rsi = (
        100
        * c.diff().clip(lower=0).rolling(14).sum()
        / c.diff().abs().rolling(14).sum().replace(0, np.nan)
    )

    def ret(series, period):
        return 100 * series.pct_change(period, fill_method=None)

    df["r15"] = ret(c, 3)
    df["r60"] = ret(c, 12)
    df["r240"] = ret(c, 48)
    df["rday"] = ret(c, day)
    df["atr"] = 100 * (h - l).rolling(14).mean() / c
    df["rsi"] = rsi.fillna(50)
    df["z"] = (c - m) / sd.replace(0, np.nan)
    df["vol"] = (v / v.shift().rolling(24).mean().replace(0, np.nan)).clip(0, 50)
    df["distance"] = 100 * (c / vwap - 1)
    df["efficiency"] = (c - c.shift(36)) / c.diff().abs().rolling(36).sum().replace(
        0, np.nan
    )
    df["wick"] = (np.minimum(c, df.open) - l) / (h - l).replace(0, np.nan)
    df["wick"] = df.wick.fillna(0)
    df["benchmark"] = ret(ref, 12)
    df["relative"] = df.r60 - df.benchmark
    df["correlation"] = r.rolling(72).corr(ref.pct_change(fill_method=None)).clip(-1, 1)
    local = df.date.dt.tz_convert(IST)
    minutes = local.dt.hour * 60 + local.dt.minute
    df["hour_sin"] = np.sin(2 * np.pi * minutes / 1440)
    df["hour_cos"] = np.cos(2 * np.pi * minutes / 1440)
    # Opening range is revealed only after all six bars are present.
    index = minutes - (555 if stock else 0)
    opening = h.rolling(6).max().where(index.eq(25)).ffill(limit=day - 6)
    bullish = (m > slow) & (slow > slow.shift(12))
    moving = c > df.open
    ok = (
        np.isfinite(df[list(FEATURES)]).all(axis=1)
        & (v > 0)
        & (c.rolling(WARMUP).count() == WARMUP)
    )
    tests = {
        "channel": (c > prev) & (df.vol >= 2) & bullish,
        "pullback": bullish & cross(c, fast) & (l.rolling(4).min() < m) & (df.vol > 1),
        "squeeze": cross(c, m + 2 * sd)
        & (sd.shift() < sd.shift().rolling(72).median() * 0.7)
        & (df.vol > 1.5),
        "vwap": cross(c, vwap) & (m > slow) & (df.vol > 1.8),
        "oversold": cross(rsi, 30) & (df.z.shift() < -1.7) & (df.r60 < -0.6 * scale),
        "flush": (df.r60 < -1.2 * scale) & (df.wick > 0.52) & (df.vol > 2.5),
        "support": (l < floor) & (c > floor) & moving & (df.vol > 1.4),
        "range": cross(df.z, -2)
        & (df.efficiency.abs() < 0.2)
        & (df.distance < -0.5 * scale),
        "acceleration": cross(fast, m)
        & (c > slow)
        & (df.r60 > 0.65 * scale)
        & (df.vol > 1.3),
        "drift": cross(medium, slow) & (long > long.shift(12)) & (c > medium),
        "leader": cross(df.relative, 1.5 * scale) & (df.benchmark > 0) & (df.vol > 1.2),
        "laggard": (df.relative < -1.5 * scale)
        & (df.benchmark.abs() < 0.5 * scale)
        & cross(r, 0)
        & (df.vol > 1.2),
        "panic": (df.benchmark < -1.5 * scale)
        & (df.r15 > 0)
        & (ret(ref, 3) > 0)
        & (df.r60 < -1 * scale),
        "session": cross(c, opening) & (index >= 30) & (index < 180) & (df.vol > 1.2),
        "continuation": (c > h.shift().rolling(day).max())
        & (df.efficiency > 0.35)
        & (df.vol > 2),
        "shock": (df.r240 < -4 * scale) & (df.r15 > 0.5 * scale) & moving,
    }
    for name, signal in tests.items():
        df[name] = ok & signal & ~signal.shift(fill_value=False)
    return df


def regime(row):
    if row["benchmark"] < -0.8:
        return "risk_off"
    if row["r240"] > 0 and row["efficiency"] > 0.18:
        return "rising"
    return "choppy"
