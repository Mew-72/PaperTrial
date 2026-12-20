"""Read-only Upstox market data. No broker order API."""

import json
from datetime import time
from urllib.parse import quote
from urllib.request import Request, urlopen
from zoneinfo import ZoneInfo

import pandas as pd

IST = ZoneInfo("Asia/Kolkata")
# NSE cash segment, instrument identifiers verified in the Upstox NSE instrument master.
ISINS = {
    "SBIN": "INE062A01020",
    "HDFCBANK": "INE040A01034",
    "ICICIBANK": "INE090A01021",
    "ITC": "INE154A01025",
    "RELIANCE": "INE002A01018",
    "TATASTEEL": "INE081A01020",
    "ONGC": "INE213A01029",
    "BPCL": "INE029A01011",
    "NTPC": "INE733E01010",
    "POWERGRID": "INE752E01010",
    "COALINDIA": "INE522F01014",
    "WIPRO": "INE075A01022",
    "BEL": "INE263A01024",
    "HINDALCO": "INE038A01020",
    "CIPLA": "INE059A01026",
    "INFY": "INE009A01021",
}
NSE = {symbol: "NSE_EQ|" + isin for symbol, isin in ISINS.items()}


def get(path, token=""):
    headers = {
        "Accept": "application/json",
        "User-Agent": "PaperTrial/1.0 (personal paper trading research)",
    }
    if token:
        headers["Authorization"] = "Bearer " + token
    with urlopen(
        Request("https://api.upstox.com/" + path, headers=headers), timeout=10
    ) as response:
        body = json.load(response)
    if body["status"] != "success":
        raise ValueError("Upstox request failed")
    return body["data"]


def candles(key, token="", start=None, end=None):
    encoded = quote(key, safe="")
    path = (
        f"v3/historical-candle/{encoded}/minutes/5/{end}/{start}"
        if start
        else f"v3/historical-candle/intraday/{encoded}/minutes/5"
    )
    raw = get(path, token)["candles"]
    df = pd.DataFrame(
        [bar[:6] for bar in raw],
        columns=["date", "open", "high", "low", "close", "volume"],
    )
    df["date"] = pd.to_datetime(df.date, utc=True)
    local = df.date.dt.tz_convert(IST)
    regular = (
        (local.dt.weekday < 5)
        & (local.dt.time >= time(9, 15))
        & (local.dt.time < time(15, 30))
    )
    return df.loc[regular].sort_values("date").reset_index(drop=True)
