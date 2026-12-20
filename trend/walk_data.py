"""Append complete UTC days to the research archive without changing legacy datasets."""

from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime
from urllib.parse import urlencode

import pandas as pd

from history import validate
from multi_history import DATA, END, PAIRS, START
from paper import public_json

HOLDOUT_END = "2026-12-20"  # exclusive
RECENT = DATA / "recent"


def load(pair):
    prefix = pair.replace("/", "_")
    old = pd.read_feather(DATA / f"{prefix}-5m.feather")
    new = pd.read_feather(RECENT / f"{prefix}.feather")
    frame = pd.concat([old, new], ignore_index=True)
    dates = pd.date_range(START, HOLDOUT_END, inclusive="left", freq="5min", tz="UTC")
    validate(frame, dates, pair, allow_zero_volume=True)
    return frame


def download(pair):
    dates = pd.date_range(END, HOLDOUT_END, inclusive="left", freq="5min", tz="UTC")
    if datetime.now(UTC) < pd.Timestamp(HOLDOUT_END, tz="UTC"):
        raise ValueError("Holdout is not complete yet")
    rows = []
    for start in dates[::1000]:
        query = urlencode(
            {
                "symbol": pair.replace("/", ""),
                "interval": "5m",
                "startTime": int(start.timestamp() * 1000),
                "endTime": int(pd.Timestamp(HOLDOUT_END, tz="UTC").timestamp() * 1000)
                - 1,
                "limit": 1000,
            }
        )
        rows.extend(
            bar[:6]
            for bar in public_json("https://api.binance.com/api/v3/klines?" + query)
        )
    df = pd.DataFrame(rows, columns=["date", "open", "high", "low", "close", "volume"])
    df.date = pd.to_datetime(df.date, unit="ms", utc=True)
    df = df.astype({c: float for c in df.columns[1:]})
    validate(df, dates, pair, allow_zero_volume=True)
    df.to_feather(RECENT / (pair.replace("/", "_") + ".feather"))
    print(pair, len(df), flush=True)


if __name__ == "__main__":
    RECENT.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(download, PAIRS))
