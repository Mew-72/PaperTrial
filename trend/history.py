"""Download completed UTC bars, including warm-up, for the spot trial."""

import argparse
import json
import time
import urllib.parse
import urllib.request
from pathlib import Path

import numpy as np
import pandas as pd

DATA = Path(__file__).resolve().parent / "data" / "binance"
PAIRS = ("BTC", "ETH", "SOL", "DOGE")
OTHER = ("XRP", "LTC", "ADA", "LINK")
START = "2020-09-01"
END = "2026-12-01"  # exclusive


def download(coin, timeframe="1d"):
    url = "https://api.binance.com/api/v3/klines?"
    expected = pd.date_range(START, END, freq=timeframe, inclusive="left", tz="UTC")
    bars = []
    for start in expected[::1000]:
        query = urllib.parse.urlencode(
            {
                "symbol": coin + "USDT",
                "interval": timeframe,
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


def validate(df, expected, coin, *, allow_zero_volume=False):
    values = df.iloc[:, 1:].to_numpy()
    if (
        df.date.tolist() != expected.tolist()
        or not np.isfinite(values).all()
        or not (values[:, :4] > 0).all()
        or not ((df.volume >= 0) if allow_zero_volume else (df.volume > 0)).all()
        or (df.low > df[["open", "close"]].min(axis=1)).any()
        or (df.high < df[["open", "close"]].max(axis=1)).any()
    ):
        raise ValueError(
            f"{coin}: invalid prices, volume or missing bars ({len(df)} rows)"
        )


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("--timeframe", choices=["1d", "4h"], default="1d")
    parser.add_argument(
        "--other", action="store_true", help="Fetch the separate comparison basket"
    )
    args = parser.parse_args()
    interval = args.timeframe
    DATA.mkdir(parents=True, exist_ok=True)
    for coin in OTHER if args.other else PAIRS:
        frame = download(coin, interval)
        frame.to_feather(DATA / f"{coin}_USDT-{interval}.feather")
        print(coin, len(frame), frame.close.iloc[-1], flush=True)
