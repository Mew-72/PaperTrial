"""Download completed UTC days, including warm-up, for the spot trial."""

import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parent / "data" / "binance"
PAIRS = ("BTC", "ETH", "SOL", "DOGE")
START = "2020-09-01"
END = "2026-12-01"  # exclusive


def download(coin):
    url = "https://api.binance.com/api/v3/klines?"
    expected = pd.date_range(START, END, freq="D", inclusive="left", tz="UTC")
    bars = []
    for start in expected[::1000]:
        query = urllib.parse.urlencode(
            {
                "symbol": coin + "USDT",
                "interval": "1d",
                "startTime": int(start.timestamp() * 1000),
                "endTime": int(pd.Timestamp(END, tz="UTC").timestamp() * 1000) - 1,
                "limit": 1000,
            }
        )
        with urllib.request.urlopen(url + query, timeout=45) as response:
            bars.extend(row[:6] for row in json.load(response))
        time.sleep(0.25)
    df = pd.DataFrame(bars, columns=["date", "open", "high", "low", "close", "volume"])
    df.date = pd.to_datetime(df.date, unit="ms", utc=True)
    df = df.astype({key: float for key in df.columns[1:]})
    validate(df, expected, coin)
    return df


def validate(df, expected, coin):
    values = df.iloc[:, 1:].to_numpy()
    if (
        df.date.tolist() != expected.tolist()
        or not np.isfinite(values).all()
        or not (values > 0).all()
        or (df.low > df[["open", "close"]].min(axis=1)).any()
        or (df.high < df[["open", "close"]].max(axis=1)).any()
    ):
        raise ValueError(
            f"{coin}: invalid prices, volume or missing days ({len(df)} rows)"
        )


if __name__ == "__main__":
    DATA.mkdir(parents=True, exist_ok=True)
    for coin in PAIRS:
        frame = download(coin)
        frame.to_feather(DATA / f"{coin}_USDT-1d.feather")
        print(coin, len(frame), frame.close.iloc[-1], flush=True)
