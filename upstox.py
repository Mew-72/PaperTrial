import datetime as dt
import json
import math
import os
import re
import time
from urllib.parse import quote
from urllib.request import Request, urlopen

IST = dt.timezone(dt.timedelta(hours=5, minutes=30))


def get(path):
    req = Request("https://api.upstox.com/" + path,
                  headers={"Authorization": "Bearer " + os.environ["UPSTOX_TOKEN"],
                           "Accept": "application/json"})
    with urlopen(req, timeout=12) as response:
        return json.load(response)["data"]


def instrument():
    key = os.environ.get("UPSTOX_INSTRUMENT", "")
    if not re.fullmatch(r"NSE_EQ\|IN[A-Z0-9]{10}", key) or not os.getenv("UPSTOX_TOKEN"):
        raise SystemExit("Set UPSTOX_TOKEN and UPSTOX_INSTRUMENT in .env")
    return quote(key, safe="")


def active():
    now = dt.datetime.now(IST)
    return (now.weekday() < 5 and dt.time(9,15) <= now.time() < dt.time(15,30)
            and get("v2/market/status/NSE")["status"] == "NORMAL_OPEN")


def timestamp(value):
    stamp = str(value)
    if stamp.isdigit():
        return int(stamp) / 1000
    parsed = dt.datetime.fromisoformat(stamp)
    if parsed.tzinfo is None:
        raise ValueError("Missing exchange timezone")
    return parsed.timestamp()


def book():
    data = get("v2/market-quote/quotes?instrument_key=" + instrument())
    q, = data.values()
    if q["instrument_token"] != os.environ["UPSTOX_INSTRUMENT"]:
        raise ValueError("Wrong instrument")
    t = timestamp(q["timestamp"])
    buy, sell = (q["depth"][side][0] for side in ("buy", "sell"))
    b, a = float(buy["price"]), float(sell["price"])
    v, w = int(buy["quantity"]), int(sell["quantity"])
    if not (-1 <= time.time()-t <= 10 and 0 < b < a < math.inf and min(v,w)>0):
        raise ValueError("Invalid or stale book")
    return t,b,a,v,w


def closes():
    end = int(time.time()//60)*60-60
    rows = get("v3/historical-candle/intraday/" + instrument() + "/minutes/1")["candles"]
    prices = {int(timestamp(r[0])): float(r[4]) for r in rows}
    return end, [prices[end-i*60] for i in range(30,-1,-1)]
