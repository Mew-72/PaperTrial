"""Decision audit, local ranking, and weekly review of completed shadow trades."""

import json
import logging
import sqlite3
import time
from contextlib import closing
from datetime import datetime

import pandas as pd

from .india import IST
from .intel import Intel, review_for
from .models import ARTIFACTS, DAY, Ensemble, evidence
from .rules import FEATURES, RULES, STOCK_STAKE, STOP, TARGET, regime, stock_cost

log = logging.getLogger(__name__)
VERSION = "short-v1"
MAX_AGE = 56 * DAY


def schema(directory):
    directory.mkdir(parents=True, exist_ok=True, mode=0o700)
    path = directory / "opportunities.sqlite"
    with closing(sqlite3.connect(path)) as db:
        db.executescript("""
        CREATE TABLE IF NOT EXISTS decisions (
          pair TEXT,tag TEXT,version TEXT,features TEXT,regime TEXT,edge REAL,win REAL,
          screen INTEGER,verified INTEGER,wallet_ok INTEGER,news TEXT,explanation TEXT,
          mfe REAL DEFAULT 0,mae REAL DEFAULT 0,gap INTEGER DEFAULT 0,
          PRIMARY KEY(pair,tag));
        CREATE TABLE IF NOT EXISTS reviews(
          week TEXT PRIMARY KEY, stamp INTEGER, version INTEGER, action TEXT,
          samples INTEGER, rules TEXT, wallet TEXT);
        """)
    return path


def current_path(directory, market):
    path = directory / "active.json"
    return path if path.exists() else ARTIFACTS / f"{market}.json"


def weekly(directory, market, now):
    week = datetime.fromtimestamp(now, IST).strftime("%G-W%V")
    path = schema(directory)
    with closing(sqlite3.connect(path)) as db:
        if db.execute("SELECT 1 FROM reviews WHERE week=?", (week,)).fetchone():
            return
        if not db.execute(
            "SELECT 1 FROM sqlite_master WHERE name='opportunities'"
        ).fetchone():
            return
        model = Ensemble.load(current_path(directory, market), market, now)
        events = pd.read_sql_query(
            """SELECT stamp,pair,strategy AS rule,exit_at AS ended,features,
            100*net_usdt/stake AS net,stake,stake*exit_price/entry_ask AS value
            FROM opportunities JOIN decisions USING(pair,tag)
            WHERE stamp>=? AND exit_at<? AND gap=0 AND features IS NOT NULL AND stake>0
            AND reason NOT IN ('book_unavailable','insufficient_depth','wide_spread','stale_data','session_closed')
            ORDER BY stamp,pair,tag""",
            db,
            params=(now - 161 * DAY, now),
        )
        action = "retain"
        if not events.empty:
            feature_rows = pd.DataFrame(events.pop("features").map(json.loads).tolist())
            events = pd.concat([events, feature_rows], axis=1)
            # First weeks can demote a deteriorating rule. Never promote on a
            # handful of results or reuse any future part of a training label.
            history = now - events.stamp.min()
            if history >= 56 * DAY:
                try:
                    model = Ensemble.fit(market, events, now)
                    action = "refit"
                except ValueError:
                    model.verify(events, now)
                    action = "verify"
            elif history >= 49 * DAY:
                model.verify(events, now)
                action = "verify"
            else:
                predictions = model.predict(events)
                recent = predictions[
                    predictions.screen & (predictions.stamp >= now - 35 * DAY)
                ]
                for name, item in evidence(recent).items():
                    if (
                        item["n"] >= 12
                        and item["days"] >= 5
                        and not item["pass"]
                        and name in model.card
                    ):
                        model.card[name] = item
                        action = "demote"
        if action != "retain":
            model.save(directory / "active.json")
        with db:
            db.execute(
                "INSERT INTO reviews VALUES(?,?,?,?,?,?,?)",
                (
                    week,
                    now,
                    model.cutoff,
                    action,
                    len(events),
                    json.dumps(model.card),
                    json.dumps(model.wallet),
                ),
            )
        log.info(
            "%s weekly check %s over %s completed opportunities",
            market,
            action,
            len(events),
        )


def review_loop(root, stop):
    while not stop.is_set():
        for market, base in (("crypto", root), ("nse", root / "nse")):
            if (base / "opportunities.sqlite").exists():
                try:
                    weekly(base, market, int(time.time()))
                except Exception:
                    log.exception("Unable to refresh %s", market)
        stop.wait(1800)


def loss_state(profits, midnight, scale=1):
    """Consume chronological (epoch, realized P&L) rows. A trigger stays latched."""
    total = today = 0.0
    freeze = pause = False
    for stamp, amount in profits:
        total += amount
        freeze |= total <= -250 * scale
        if stamp >= midnight:
            today += amount
            pause |= today <= -100 * scale
    return "loss_freeze" if freeze else ("daily_loss" if pause else "")


def position_size(market, stake, quote):
    if market == "nse":
        return int(STOCK_STAKE / quote.ask) * quote.ask if quote else 0
    return stake


def exit_check(market, rule, price, bid, age, now):
    if bid <= price * (1 - STOP[market]):
        return "price_stop"
    if bid >= price * (1 + TARGET[market]):
        return "target"
    if age >= RULES[rule].hours * 3600:
        return "time_limit"
    if market == "nse":
        dt = datetime.fromtimestamp(now, IST)
        if (
            dt.hour * 60 + dt.minute >= 910
            or dt.date() != datetime.fromtimestamp(now - age, IST).date()
        ):
            return "session_end"
    return None


def mark(db, o, row, q, stamp, market):
    price = o["entry_ask"]
    age = q.observed - o["entry_at"]
    rule = o["strategy"]
    full = row is not None and o["entry_at"] <= stamp - 300
    high = max(q.bid, row["high"]) if full else q.bid
    low = min(q.bid, row["low"]) if full else q.bid
    prev = db.execute(
        "SELECT max(observed) FROM books WHERE pair=? AND stamp<?", (o["pair"], stamp)
    ).fetchone()[0]
    db.execute(
        """UPDATE decisions SET mfe=max(mfe,?),mae=min(mae,?),gap=max(gap,?)
                  WHERE pair=? AND tag=?""",
        (
            100 * (high / price - 1),
            100 * (low / price - 1),
            int(not prev or q.observed - prev > 480),
            o["pair"],
            o["tag"],
        ),
    )
    bid = q.bid
    if low <= price * (1 - STOP[market]):
        bid = min(bid, price * (1 - STOP[market]))
    elif high >= price * (1 + TARGET[market]):
        bid = price * (1 + TARGET[market])
    why = exit_check(market, rule, price, bid, age, q.observed)
    if not why:
        return
    stake = o["stake"]
    value = stake * bid / price
    cost = stock_cost(stake, value) if market == "nse" else (stake + value) * o["fee"]
    db.execute(
        """UPDATE opportunities SET exit_at=?,exit_price=?,exit_reason=?,net_usdt=?
            WHERE pair=? AND tag=?""",
        (q.observed, bid, why, value - stake - cost, o["pair"], o["tag"]),
    )


class Selector:
    def __init__(self, root, market):
        self.market = market
        self.directory = root if market == "crypto" else root / "nse"
        schema(self.directory)
        self.intel = Intel(root)
        self.paused = root / "paused"
        self.model = self.version = None

    def load_model(self, now):
        path = current_path(self.directory, self.market)
        version = (path, path.stat().st_mtime_ns)
        if self.version != version:
            self.model = Ensemble.load(path, self.market, now)
            self.version = version
        return self.model

    def cache(self, now):
        try:
            return self.intel.snapshot(self.market, now)
        except sqlite3.Error:
            return {}

    def veto(self, pair, now):
        return (
            self.paused.exists()
            or review_for(self.cache(now), self.market, pair)["veto"]
        )

    def choose(self, db, stamp, rows, signals, risk, blocked, books):
        held, used, slots, freeze = risk
        now = int(time.time())
        news = self.cache(now)
        scored = {}
        model = None
        features = {
            s: {k: float(rows[s.pair][k]) for k in FEATURES}
            for s in signals
            if s.name in RULES
        }
        if features:
            try:
                model = self.load_model(now)
                inputs = pd.DataFrame(
                    [dict(row, rule=s.name) for s, row in features.items()]
                )
                scored = dict(
                    zip(features, model.predict(inputs).itertuples(), strict=True)
                )
            except Exception:
                log.exception("Local model unavailable. Recording observations only.")
        active = bool(model and model.ready and 0 <= now - model.cutoff <= MAX_AGE)
        chosen = set()
        outcomes = {}
        for s in sorted(
            signals,
            key=lambda s: (-scored[s].edge if s in scored else 1e6, s.pair, s.name),
        ):
            record = scored.get(s)
            state = review_for(news, self.market, s.pair)
            q = books.get(s.pair)
            if s.name not in RULES:
                reason = "legacy_shadow"
            elif (
                not rows[s.pair].get("data_ok", False)
                or now - stamp > 90
                or now < stamp
            ):
                reason = "stale_data"
            elif s.pair in blocked:
                reason = blocked[s.pair]
            elif not q or not -2 <= now - q.observed <= 20:
                reason = "book_unavailable"
            elif self.market == "nse" and q.ask > STOCK_STAKE:
                reason = "share_too_large"
            elif state["veto"]:
                reason = "news_veto"
            elif self.paused.exists():
                reason = "paused"
            elif freeze:
                reason = freeze if isinstance(freeze, str) else "loss_freeze"
            elif used >= 4:
                reason = "daily_limit"
            elif s.pair in held:
                reason = "already_open"
            elif len(held) >= slots:
                reason = "wallet_full"
            elif not record:
                reason = "model_missing"
            elif not record.screen:
                reason = "model_filter"
            elif not record.verified:
                reason = "rule_unverified"
            elif not active:
                reason = "wallet_unverified"
            elif s.pair in chosen:
                reason = "same_pair"
            elif len(chosen) >= min(4 - used, slots - len(held)):
                reason = "lower_rank"
            else:
                reason = "selected"
                chosen.add(s.pair)
            outcomes[s] = reason
            details = (
                RULES[s.name].reason if s in features else "Earlier MultiSignal rule"
            )
            db.execute(
                """INSERT INTO decisions
                (pair,tag,version,features,regime,edge,win,screen,verified,wallet_ok,news,explanation)
                VALUES(?,?,?,?,?,?,?,?,?,?,?,?)""",
                (
                    s.pair,
                    s.tag,
                    f"{VERSION}-{model.cutoff if model else 'none'}",
                    json.dumps(features[s], allow_nan=False) if s in features else None,
                    regime(rows[s.pair]) if s in features else None,
                    record.edge if record else None,
                    record.win if record else None,
                    int(bool(record and record.screen)),
                    int(bool(record and record.verified)),
                    int(active),
                    json.dumps(state),
                    details,
                ),
            )
        return outcomes
