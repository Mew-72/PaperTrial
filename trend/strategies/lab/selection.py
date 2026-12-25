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
from .rules import (
    COIN_STAKE,
    FEATURES,
    LEGACY_TARGET,
    POLICY,
    RULES,
    STOCK_STAKE,
    STOP,
    TARGET,
    regime,
    stock_cost,
    trade_plan,
)

log = logging.getLogger(__name__)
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
        CREATE TABLE IF NOT EXISTS plans(
          pair TEXT, tag TEXT, signal_plan TEXT, order_plan TEXT, last_review TEXT,
          PRIMARY KEY(pair,tag));
        CREATE TABLE IF NOT EXISTS reviews(
          week TEXT PRIMARY KEY, stamp INTEGER, version INTEGER, action TEXT,
          samples INTEGER, rules TEXT, wallet TEXT);
        """)
    return path


def current_path(directory, market):
    path = directory / "active-net3.json"
    return path if path.exists() else ARTIFACTS / f"{market}.json"


def weekly(directory, market, now):
    week = POLICY + " " + datetime.fromtimestamp(now, IST).strftime("%G-W%V")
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
            WHERE version LIKE ? AND stamp>=? AND exit_at<? AND gap=0 AND features IS NOT NULL AND stake>0
            AND reason NOT IN ('book_unavailable','insufficient_depth','wide_spread','stale_data','session_closed','risk_reward')
            ORDER BY stamp,pair,tag""",
            db,
            params=(POLICY + "-%", now - 161 * DAY, now),
        )
        action = "retain"
        if not events.empty:
            # The journal records crypto stakes in USDT. Use the same fixed
            # INR notional as historical replays for both cash and stress fees.
            if market == "crypto":
                events["value"] = COIN_STAKE * events.value / events.stake
                events["stake"] = COIN_STAKE
            feature_rows = pd.DataFrame(events.pop("features").map(json.loads).tolist())
            events = pd.concat([events, feature_rows], axis=1)
            # Recheck a rolling window before enough live outcomes exist to fit
            # new trees. Require five fresh dates before advancing a seeded review.
            history = now - events.stamp.min()
            forward = events.loc[
                events.stamp >= max(model.cutoff, now - 14 * DAY), "stamp"
            ]
            fresh_days = ((forward + 19800) // DAY).nunique()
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
            elif model.history and fresh_days >= 5:
                model.verify(events, now, rolling=True)
                action = "rolling"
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
            model.save(directory / "active-net3.json")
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


def exit_check(market, rule, price, bid, age, now, *, legacy=False):
    if bid <= price * (1 - STOP[market]):
        return "price_stop"
    if bid >= price * (1 + (LEGACY_TARGET if legacy else TARGET)[market]):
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


def mark(db, o, row, q, stamp, market, bid_size):
    price = o["entry_ask"]
    age = q.observed - o["entry_at"]
    rule = o["strategy"]
    valid = row is not None and row.get("data_ok", False)
    full = valid and o["entry_at"] <= stamp - 300
    high = max(q.bid, row["high"]) if full else q.bid
    low = min(q.bid, row["low"]) if full else q.bid
    prev = db.execute(
        "SELECT observed FROM books WHERE pair=? AND stamp=?", (o["pair"], stamp - 300)
    ).fetchone()
    # A shadow priced at the best bid is not usable training evidence if that
    # bid could not absorb its original quantity.
    gap = (
        not valid
        or not prev
        or not 0 < q.observed - prev[0] <= 480
        or bid_size * price < o["stake"] - 1e-8
    )
    db.execute(
        """UPDATE decisions SET mfe=max(mfe,?),mae=min(mae,?),gap=max(gap,?)
                  WHERE pair=? AND tag=?""",
        (
            100 * (high / price - 1),
            100 * (low / price - 1),
            int(gap),
            o["pair"],
            o["tag"],
        ),
    )
    legacy = (
        db.execute(
            "SELECT 1 FROM decisions WHERE pair=? AND tag=? AND version LIKE 'short-v1-%'",
            (o["pair"], o["tag"]),
        ).fetchone()
        is not None
    )
    target = price * (1 + (LEGACY_TARGET if legacy else TARGET)[market])
    bid = q.bid
    if low <= price * (1 - STOP[market]):
        bid = min(bid, price * (1 - STOP[market]))
    elif high >= target:
        bid = target
    why = exit_check(market, rule, price, bid, age, q.observed, legacy=legacy)
    if not why:
        return
    stake = o["stake"]
    value = stake * bid / price
    if market == "nse":
        overnight = (
            datetime.fromtimestamp(q.observed, IST).date()
            != datetime.fromtimestamp(o["entry_at"], IST).date()
        )
        cost = stock_cost(stake, value, delivery=overnight)
    else:
        cost = (stake + value) * o["fee"]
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

    def model_version(self):
        path = current_path(self.directory, self.market)
        return path, path.stat().st_mtime_ns

    def load_model(self, now):
        version = self.model_version()
        path = version[0]
        if self.version != version:
            self.model = Ensemble.load(path, self.market, now)
            self.version = version
        return self.model

    def cache(self, now):
        try:
            return self.intel.snapshot(self.market, now)
        except sqlite3.Error:
            return {}

    def recheck(self, db, pair, tag, now, entry, stake, fee, *, impact_bps=0.0):
        """Reprice the proposed order and record any intervening news veto."""
        state = review_for(self.cache(now), self.market, pair)
        plan = trade_plan(self.market, entry, stake, fee, impact_bps=impact_bps)
        db.execute(
            "UPDATE plans SET order_plan=?, last_review=? WHERE pair=? AND tag=?",
            (json.dumps(plan._asdict()), json.dumps(state), pair, tag),
        )
        if self.paused.exists():
            return "paused"
        if state["veto"]:
            return "news_veto"
        if self.model is not None and (
            not 0 <= now - self.model.cutoff <= MAX_AGE
            or self.version != self.model_version()
        ):
            return "model_changed"
        return None if plan.allowed else "risk_reward"

    def choose(self, db, stamp, rows, signals, risk, blocked, books, stake, fee):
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
        reviews = {s: review_for(news, self.market, s.pair) for s in signals}

        def ranking(s):
            # Prefer confirmed tailwinds only within a five-basis-point edge band.
            # Never change the model's return estimate or override eligibility.
            edge = scored[s].edge if s in scored else -1e6
            return (
                -int(edge * 20),
                reviews[s].get("bias") != "favorable",
                -edge,
                s.pair,
                s.name,
            )

        for s in sorted(signals, key=ranking):
            record = scored.get(s)
            state = reviews[s]
            q = books.get(s.pair)
            plan = None
            amount = position_size(self.market, stake, q)
            if (
                s.name in RULES
                and q
                and amount
                and q.buy_impact_bps is not None
                and q.sell_impact_bps is not None
            ):
                plan = trade_plan(
                    self.market,
                    q.ask,
                    amount,
                    fee,
                    impact_bps=q.buy_impact_bps + q.sell_impact_bps,
                )
                db.execute(
                    "INSERT INTO plans(pair,tag,signal_plan) VALUES(?,?,?)",
                    (s.pair, s.tag, json.dumps(plan._asdict())),
                )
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
            elif not plan or not plan.allowed:
                reason = "risk_reward"
            elif state["veto"]:
                reason = (
                    "news_headwind" if state.get("bias") == "adverse" else "news_veto"
                )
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
                    f"{POLICY}-{model.cutoff if model else 'none'}",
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
