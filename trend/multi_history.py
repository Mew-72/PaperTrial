"""Build isolated Freqtrade data from completed Binance spot monthly archives."""

import io
import json
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.request import urlopen

import pandas as pd

from history import validate

ROOT = Path(__file__).resolve().parent
DATA = ROOT / "data" / "multi"
PAIRS = json.loads((ROOT / "multi.json").read_text())["exchange"]["pair_whitelist"]
# 122 days of warm-up before the first test. Spot archives use microseconds since 2025.
START = "2025-08-01"
END = "2026-12-01"  # exclusive


def month_data(symbol, month):
    name = f"{symbol}-5m-{month}.zip"
    path = DATA / name
    if not path.exists():
        url = f"https://data.binance.vision/data/spot/monthly/klines/{symbol}/5m/{name}"
        for attempt in range(3):
            try:
                with urlopen(url, timeout=45) as response:
                    content = response.read()
                break
            except OSError:
                if attempt == 2:
                    raise
                time.sleep(2**attempt)
        source = io.BytesIO(content)
    else:
        source = path
    frame = pd.read_csv(
        source,
        compression="zip",
        header=None,
        usecols=range(6),
        names=["date", "open", "high", "low", "close", "volume"],
    )
    frame["date"] = pd.to_datetime(frame.date, unit="us", utc=True)
    if not path.exists():
        path.write_bytes(content)
    return frame


def build(pair):
    symbol = pair.replace("/", "")
    months = pd.date_range(START, END, freq="MS", inclusive="left")
    frame = pd.concat(
        [month_data(symbol, dt.strftime("%Y-%m")) for dt in months], ignore_index=True
    )
    dates = pd.date_range(START, END, freq="5min", inclusive="left", tz="UTC")
    validate(frame, dates, symbol, allow_zero_volume=True)
    for tf in ("5m", "15m", "1h", "4h", "1d"):
        bars = frame
        if tf != "5m":
            bars = (
                frame.resample({"1d": "1D", "15m": "15min"}.get(tf, tf), on="date")
                .agg(
                    {
                        "open": "first",
                        "high": "max",
                        "low": "min",
                        "close": "last",
                        "volume": "sum",
                    }
                )
                .reset_index()
            )
        bars.to_feather(DATA / f"{pair.replace('/', '_')}-{tf}.feather")
    print(
        symbol,
        len(frame),
        "5m bars,",
        (frame.volume == 0).sum(),
        "without volume",
        flush=True,
    )


if __name__ == "__main__":
    DATA.mkdir(parents=True, exist_ok=True)
    with ThreadPoolExecutor(max_workers=3) as pool:
        list(pool.map(build, PAIRS))
