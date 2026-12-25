"""Upstox cash data, private INR ledger. There is no broker order client."""

import logging
import math
import sqlite3
import time
from contextlib import closing
from datetime import datetime, timedelta
from urllib.parse import urlencode

import pandas as pd

from ..journal import Journal, quote
from ..portfolio import Signal, day_start
from .india import IST, NSE, candles, get
from .rules import RULES, STOCK_STAKE, clean, enrich, stock_cost
from .selection import Selector, exit_check, loss_state

log = logging.getLogger(__name__)
INDEX = "NSE_INDEX|Nifty 50"


def session(now, entry=False):
    minutes = now.hour * 60 + now.minute
    return now.weekday() < 5 and (
        560 <= minutes < 880 if entry else 555 <= minutes < 930
    )


def depth(item, now):
    stamp = str(item["timestamp"])
    if stamp.isdigit():
        observed = int(stamp) / 1000
    else:
        dt = datetime.fromisoformat(stamp)
        if not dt.tzinfo:
            raise ValueError("Missing exchange timezone")
        observed = dt.timestamp()
    if not -1 <= now - observed <= 10:
        raise ValueError("Stale NSE quote")
    book = {"timestamp": observed}
    for side, key in (("buy", "bids"), ("sell", "asks")):
        rows = item["depth"][side]
        price, qty = float(rows[0]["price"]), int(rows[0]["quantity"])
        if not math.isfinite(price) or price <= 0 or qty <= 0:
            raise ValueError("Bad order book")
        book[key] = [(price, qty)]
    if book["asks"][0][0] <= book["bids"][0][0]:
        raise ValueError("Crossed book")
    return book


def books(token, symbols):
    lookup = {NSE[s]: s for s in symbols}
    query = urlencode({"instrument_key": ",".join(lookup)})
    data = get("v2/market-quote/quotes?" + query, token)
    result = {}
    for item in data.values():
        try:
            symbol = lookup[item["instrument_token"]]
            result[symbol] = depth(item, time.time())
        except (IndexError, KeyError, ValueError, TypeError, OverflowError):
            continue
    return result


def positions(db):
    return list(
        db.execute("""SELECT p.*, EXISTS(SELECT 1 FROM decisions d WHERE d.pair=p.pair
        AND d.tag=p.tag AND d.version LIKE 'short-v1-%') AS legacy FROM positions p WHERE closed IS NULL""")
    )


def balance(db, now):
    start = day_start(now).timestamp()
    used = db.execute(
        "SELECT count(*) FROM positions WHERE opened>=?", (start,)
    ).fetchone()[0]
    profits = list(
        db.execute(
            "SELECT closed,net FROM positions WHERE closed IS NOT NULL ORDER BY closed,id"
        )
    )
    opened = positions(db)
    available = (
        5000 + sum(x[1] for x in profits) - sum(p["qty"] * p["entry"] for p in opened)
    )
    return ({p["pair"] for p in opened}, used, 2, loss_state(profits, start)), available


class Equities:
    def __init__(self, root, token):
        self.token = token
        self.selector = Selector(root, "nse")
        self.journal = Journal(root / "nse", self.selector)
        self.history = {}
        self.last_scan = None
        self.last_session = None
        with closing(self.connect()) as db:
            db.executescript("""
            CREATE TABLE IF NOT EXISTS positions(
                 id INTEGER PRIMARY KEY, pair TEXT, tag TEXT, qty INTEGER CHECK(qty>0),
                 opened REAL, entry REAL, closed REAL, exit REAL, fees REAL, net REAL,
                 reason TEXT, UNIQUE(pair,tag));
            CREATE UNIQUE INDEX IF NOT EXISTS one_position ON positions(pair) WHERE closed IS NULL;
            """)

    def connect(self):
        db = sqlite3.connect(self.journal.path)
        db.row_factory = sqlite3.Row
        return db

    def fill(self, pair, tag, book, now):
        # Second depth snapshot after selection. Check again inside a transaction.
        epoch = now.timestamp()
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            (held, used, slots, freeze), cash = balance(db, now)
            if not db.execute(
                "SELECT 1 FROM opportunities WHERE pair=? AND tag=? AND reason='selected'",
                (pair, tag),
            ).fetchone():
                return False
            reason = "recheck_failed"
            if (
                session(now, True)
                and not freeze
                and len(held) < slots
                and used < 4
                and pair not in held
                and 0 <= epoch - int(tag.partition("@")[2]) <= 90
                and book
                and -1 <= epoch - book["timestamp"] <= 10
            ):
                ask, depth_size = book["asks"][0]
                qty = int(min(STOCK_STAKE, cash * 0.99) / ask)
                if (
                    0 < qty <= depth_size
                    and qty <= book["bids"][0][1]
                    and quote(
                        book, qty * ask, whole=True, quantity=qty, now=epoch
                    ).spread_bps
                    <= 10
                ):
                    reason = self.selector.recheck(
                        db, pair, tag, int(epoch), ask, qty * ask, 0
                    )
                if reason is None:
                    db.execute(
                        "INSERT INTO positions(pair,tag,qty,opened,entry) VALUES(?,?,?,?,?)",
                        (pair, tag, qty, epoch, ask),
                    )
                    reason = "paper_fill"
                    log.info("NSE paper entry %s x%d at %.2f (%s)", pair, qty, ask, tag)
            db.execute(
                "UPDATE opportunities SET reason=? WHERE pair=? AND tag=?",
                (reason, pair, tag),
            )
            return reason == "paper_fill"

    def settle(self, quotes, now):
        if not session(now):
            return
        with closing(self.connect()) as db, db:
            for p in positions(db):
                book = quotes.get(p["pair"])
                if not book or not -1 <= now.timestamp() - book["timestamp"] <= 10:
                    continue
                bid, qty = book["bids"][0]
                # Keep a triggered exit across thin books, price rebounds and restarts.
                # An open position's reason is pending until its close is recorded.
                why = p["reason"] or exit_check(
                    "nse",
                    p["tag"].partition("@")[0],
                    p["entry"],
                    bid,
                    now.timestamp() - p["opened"],
                    now.timestamp(),
                    legacy=bool(p["legacy"]),
                )
                if not why:
                    continue
                if qty < p["qty"]:
                    db.execute(
                        "UPDATE positions SET reason=? WHERE id=? AND closed IS NULL",
                        (why, p["id"]),
                    )
                    continue
                buy, sell = p["entry"] * p["qty"], bid * p["qty"]
                overnight = (
                    now.date() != datetime.fromtimestamp(p["opened"], IST).date()
                )
                fees = stock_cost(buy, sell, delivery=overnight)
                db.execute(
                    """UPDATE positions SET closed=?,exit=?,fees=?,net=?,reason=?
                             WHERE id=? AND closed IS NULL""",
                    (now.timestamp(), bid, fees, sell - buy - fees, why, p["id"]),
                )
                log.info(
                    "NSE paper exit %s %s INR %+.2f", p["pair"], why, sell - buy - fees
                )

    def frame(self, key, stamp):
        day = datetime.fromtimestamp(stamp, IST).date()
        if key not in self.history:
            self.history[key] = candles(
                key, self.token, day - timedelta(days=21), day - timedelta(days=1)
            ).tail(400)
        today = candles(key, self.token)
        frame = pd.concat([self.history[key], today], ignore_index=True)
        complete = frame[
            frame.date <= pd.Timestamp(stamp - 300, unit="s", tz="UTC")
        ].copy()
        if (
            not clean(complete, "nse")
            or int(complete.date.iloc[-1].timestamp()) != stamp - 300
        ):
            raise ValueError("NSE candles incomplete")
        return complete

    def scan(self, stamp):
        ref = self.frame(INDEX, stamp)
        rows = {}
        for pair, key in NSE.items():
            try:
                frame = self.frame(key, stamp)
                if not ref.date.equals(frame.date):
                    continue
                row = enrich(frame, ref, "nse").iloc[-1].copy()
                row["data_ok"] = True
                rows[pair] = row
            except (ValueError, KeyError, OSError):
                log.warning("Skipping incomplete NSE series %s", pair)
        if not rows:
            return
        signals = [
            Signal(p, k, stamp, float(r.vol))
            for p, r in rows.items()
            for k in RULES
            if r[k]
        ]
        quotes = books(self.token, NSE)
        now = datetime.now(IST)
        self.settle(quotes, now)
        with closing(self.connect()) as db:
            risk, _ = balance(db, now)
        limits = {} if session(now, True) else dict.fromkeys(NSE, "session_closed")
        choices = self.journal.scan(
            stamp, rows, signals, risk, lambda p, _: quotes[p], STOCK_STAKE, 0, limits
        )
        self.last_scan = stamp
        log.info(
            "NSE scanned %d/%d, %d signals, %d selected",
            len(rows),
            len(NSE),
            len(signals),
            len(choices),
        )
        if (
            choices
            and get("v2/market/status/NSE", self.token)["status"] == "NORMAL_OPEN"
        ):
            fresh = books(self.token, [p for p, _ in choices])
            for pair, tag in sorted(choices):
                self.fill(pair, tag, fresh.get(pair), datetime.now(IST))

    def tick(self, now):
        if not session(now):
            return 60
        if self.last_session != now.date():
            self.last_session = now.date()
            self.history.clear()
        if get("v2/market/status/NSE", self.token)["status"] != "NORMAL_OPEN":
            return 60
        with closing(self.connect()) as db:
            held = [p["pair"] for p in positions(db)]
        if held:
            self.settle(books(self.token, held), datetime.now(IST))
        stamp = int(now.timestamp()) // 300 * 300
        if (
            stamp != self.last_scan
            and 4 <= now.timestamp() - stamp < 95
            and now.hour * 60 + now.minute >= 560
        ):
            self.scan(stamp)
        return 5


def run_nse(root, token, stop):
    desk = Equities(root, token)
    while not stop.is_set():
        try:
            delay = desk.tick(datetime.now(IST))
        except (
            KeyError,
            ValueError,
            OSError,
            TypeError,
            sqlite3.Error,
            IndexError,
            OverflowError,
        ) as exc:
            log.warning(
                "NSE data unavailable (%s). Check UPSTOX_TOKEN and market access.",
                type(exc).__name__,
            )
            delay = 45
        stop.wait(delay)
