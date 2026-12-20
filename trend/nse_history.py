"""Build separate five-minute NSE research files from the Upstox history API."""

import os
import time
from pathlib import Path
from urllib.error import HTTPError

import pandas as pd

from history import validate
from strategies.lab.india import NSE, candles
from walk_data import HOLDOUT_END, START

DATA = Path(__file__).parent / "data/nse"


def build(symbol, key, token):
    cache = DATA / symbol
    cache.mkdir(exist_ok=True, parents=True)
    pieces = []
    for dt in pd.date_range(START, HOLDOUT_END, freq="MS"):
        start = dt.date()
        end = min(
            dt + pd.offsets.MonthEnd(), pd.Timestamp(HOLDOUT_END) - pd.Timedelta(days=1)
        ).date()
        path = cache / f"{start}-{end}.feather"
        if not path.exists():
            for n in range(4):
                time.sleep(0.35)
                try:
                    part = candles(key, token, start, end)
                    break
                except HTTPError as exc:
                    if n == 3 or exc.code in (400, 401, 403, 404):
                        raise
                    time.sleep(max(int(exc.headers.get("Retry-After", "2")), 2**n))
                except OSError:
                    if n == 3:
                        raise
            if part.empty or part.date.duplicated().any():
                raise ValueError(f"Missing/duplicated data {symbol} {start}")
            part.to_feather(path)
        pieces.append(pd.read_feather(path))
    df = pd.concat(pieces, ignore_index=True)
    validate(df, df.date, symbol, allow_zero_volume=True)
    if (
        not df.date.is_monotonic_increasing
        or df.date.duplicated().any()
        or (df.date.dt.minute % 5).any()
    ):
        raise ValueError("Bad candle ordering or grid")
    df.to_feather(DATA / f"{symbol}.feather")
    print(symbol, len(df), df.date.min(), df.date.max(), flush=True)


if __name__ == "__main__":
    for symbol, key in (NSE | {"NIFTY": "NSE_INDEX|Nifty 50"}).items():
        build(symbol, key, os.getenv("UPSTOX_TOKEN", ""))
