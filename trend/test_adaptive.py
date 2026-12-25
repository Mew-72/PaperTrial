import functools
import json
import operator
import sqlite3
import tempfile
import unittest
from contextlib import closing
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch

import numpy as np
import pandas as pd
from freqtrade.enums import RunMode, SignalDirection

from desk import render
from desk_telegram import DeskTelegram, digest
from opportunities import settle
from strategies.Adaptive import Adaptive
from strategies.journal import Journal
from strategies.lab.india import IST, NSE
from strategies.lab.intel import Intel, parse_news, review_for
from strategies.lab.models import ARTIFACTS, DAY, Ensemble, evidence, split
from strategies.lab.nse import Equities, balance, books, depth, session
from strategies.lab.replay import replay
from strategies.lab.rules import FEATURES, RULES, clean, enrich, stock_cost
from strategies.lab.selection import Selector, exit_check, loss_state, weekly
from strategies.portfolio import Signal

NOW = datetime(2026, 12, 21, 11, 30, tzinfo=IST)
T = int(NOW.timestamp())
PAIR = "BTC/USDT"
URL = "https://example.org/story"


def candles(n=600):
    rng = np.random.default_rng(12)
    c = rng.uniform(99, 101, n)
    return pd.DataFrame(
        {
            "date": pd.date_range("2026-02-01", freq="5min", periods=n, tz="UTC"),
            "open": c,
            "high": c + 1,
            "low": c - 1,
            "close": c,
            "volume": rng.uniform(1000, 3000, n),
        }
    )


def quote(price=100, stamp=T, qty=1000):
    return {"bids": [(price - 0.01, qty)], "asks": [(price, qty)], "timestamp": stamp}


def row():
    return {**dict.fromkeys(FEATURES, 1.0), "data_ok": True, "low": 99.9, "high": 100.1}


class Approved:
    cutoff = T - 3600
    ready = True

    def predict(self, df):
        return df.assign(edge=df.vol, win=0.6, screen=True, verified=True)


class Temp(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.root = Path(folder.name)


class Research(unittest.TestCase):
    def test_future_cannot_change_prefix(self):
        for market in ("crypto", "nse"):
            df = candles()
            ref = candles()
            a = enrich(df.iloc[:450].copy(), ref.iloc[:450], market)
            b = enrich(df, ref, market)
            pd.testing.assert_frame_equal(a, b.iloc[:450])
            self.assertTrue(clean(df, market))
            self.assertFalse(clean(df.drop(499), market))
            df.loc[400, "low"] = 200
            self.assertFalse(clean(df, market))

    def test_missing_and_off_grid_bars(self):
        bars = candles()
        bars.loc[500, "volume"] = 0
        self.assertFalse(clean(bars, "crypto"))
        # A zero-volume benchmark index is still valid.
        self.assertTrue(clean(bars, "nse"))
        bars["date"] += pd.Timedelta(seconds=1)
        self.assertFalse(clean(bars, "nse"))
        sessions = [
            pd.date_range(d, periods=75, freq="5min", tz=IST)
            for d in pd.date_range("2026-12-14 09:15", periods=5)
        ]
        bars = candles(375)
        bars["date"] = sessions[0].append(sessions[1:])
        self.assertTrue(clean(bars, "nse"))
        self.assertFalse(clean(bars.drop(74), "nse"))
        self.assertFalse(clean(bars.drop(75), "nse"))

    def test_next_open_stop_before_target_and_fee(self):
        df = candles()
        df[list(FEATURES)] = 1
        df[list(RULES)] = False
        df.loc[390, "pullback"] = True
        df.loc[391, ["open", "high", "low"]] = [100, 120, 88]
        result = settle(df, "crypto", PAIR).iloc[0]
        self.assertAlmostEqual(result.net, -1.79775)
        self.assertEqual(result.stamp, int(df.date.iloc[391].timestamp()))
        self.assertEqual(result.ended, result.stamp + 300)

    def test_purge_future_outcomes_and_require_independent_days(self):
        cutoff = T
        boundary = cutoff - 35 * DAY
        df = pd.DataFrame(
            {
                "stamp": [boundary - 10000, boundary - 10, boundary + 1, boundary + 10],
                "ended": [boundary - 1, boundary + 1, cutoff - 1, cutoff],
            }
        )
        a, b = split(df, cutoff)
        self.assertEqual((a.index.tolist(), b.index.tolist()), ([0], [2]))
        samples = pd.DataFrame({"stamp": [T] * 12, "rule": "flush", "net": 1.0})
        self.assertFalse(evidence(samples)["flush"]["pass"])
        samples.stamp = np.arange(12) * DAY
        self.assertTrue(evidence(samples)["flush"]["pass"])
        samples.net = [-1.0] * 11 + [20.0]
        self.assertFalse(evidence(samples)["flush"]["pass"])

    def test_real_models_load_and_refuse_other_market_or_future(self):
        for market in ("crypto", "nse"):
            path = ARTIFACTS / f"{market}.json"
            model = Ensemble.load(path, market, T)
            x = pd.DataFrame([{**row(), "rule": "pullback"}])
            prediction = model.predict(x).iloc[0]
            self.assertTrue(0 <= prediction.win <= 1)
            with self.assertRaises(ValueError):
                Ensemble.load(path, "unknown", T)
            with self.assertRaises(ValueError):
                Ensemble.load(path, market, model.cutoff - 1)

    def test_replay_capacity_daily_limit_and_freeze(self):
        events = pd.DataFrame(
            [
                {
                    "stamp": T + i * 300,
                    "ended": T + i * 300 + 1,
                    "rule": "flush",
                    "pair": PAIR,
                    "net": 0.2,
                    "stake": 1000,
                    "value": 1002,
                    "priority": 0.0,
                }
                for i in range(10)
            ]
        )
        self.assertEqual(replay(events, "crypto", "test")["fills"], 4)
        events.loc[0, "net"] = -26
        r = replay(events, "crypto", "test")
        self.assertTrue(r["frozen"])
        self.assertEqual(r["fills"], 1)
        self.assertEqual(r["daily_pauses"], 1)

    def test_pause_latches_even_after_gain_until_ist_midnight(self):
        self.assertEqual(loss_state([(T, -100), (T + 20, 100)], T), "daily_loss")
        self.assertEqual(loss_state([(T, -100), (T + 20, 100)], T + DAY), "")
        self.assertEqual(loss_state([(T, -250), (T + 20, 100)], T + DAY), "loss_freeze")
        self.assertEqual(loss_state([(T, -1.1)], T, 0.01), "daily_loss")

    def test_time_limit_and_intraday_cost(self):
        self.assertEqual(
            exit_check("crypto", "continuation", 100, 100, 72 * 3600, T), "time_limit"
        )
        self.assertIsNone(exit_check("crypto", "continuation", 100, 100, 71 * 3600, T))
        self.assertGreater(stock_cost(2000, 2000, delivery=True), 70)
        self.assertLess(stock_cost(2000, 2000), 9)


class Selection(Temp):
    def setUp(self):
        super().setUp()
        self.selector = Selector(self.root, "crypto")
        self.journal = Journal(self.root, self.selector)

    def scan(self, stamp=T, used=0, freeze=False, extra=False):
        rows = {PAIR: row()}
        if extra:
            rows["ETH/USDT"] = {**row(), "vol": 3.0}
        signals = [Signal(k, "flush", stamp, 1.0) for k in rows]
        with (
            patch("time.time", return_value=stamp + 6),
            patch.object(Selector, "load_model", return_value=Approved()),
        ):
            return self.journal.scan(
                stamp,
                rows,
                signals,
                (set(), used, 4, freeze),
                lambda *_: quote(stamp=stamp),
                12,
                0.0015,
            )

    def test_rank_across_pairs_and_no_duplicate_after_restart(self):
        self.assertEqual(self.scan(used=3, extra=True), {("ETH/USDT", f"flush@{T}")})
        self.assertEqual(self.scan(used=3, extra=True), set())
        with closing(sqlite3.connect(self.journal.path)) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM decisions").fetchone()[0], 2
            )
            self.assertEqual(
                db.execute(
                    "SELECT reason FROM opportunities WHERE pair=?", (PAIR,)
                ).fetchone()[0],
                "lower_rank",
            )

    def test_shadow_kept_while_limited_and_gaps_excluded(self):
        self.assertFalse(self.scan(used=4))
        self.assertFalse(self.scan(T + 14400, freeze="daily_loss"))
        with closing(sqlite3.connect(self.journal.path)) as db:
            r = db.execute(
                "SELECT reason,gap,net_usdt FROM opportunities JOIN decisions USING(pair,tag) ORDER BY stamp"
            ).fetchall()
            self.assertEqual(r[0][:2], ("daily_limit", 1))
            self.assertLess(r[0][2], 0)
            self.assertEqual(r[1][0], "daily_loss")

    def test_paused_or_vetoed_blocks_but_missing_review_falls_back(self):
        with patch.object(Selector, "cache", return_value={PAIR: {"veto": True}}):
            self.assertFalse(self.scan())
        self.selector.paused.touch()
        self.assertFalse(self.scan(T + 300))
        self.selector.paused.unlink()
        self.assertTrue(self.scan(T + 600))

    def test_bad_model_or_failed_wallet_never_selects(self):
        denied = Approved()
        denied.ready = False
        with (
            patch("time.time", return_value=T + 5),
            patch.object(Selector, "load_model", return_value=denied),
        ):
            self.assertEqual(
                self.journal.scan(
                    T,
                    {PAIR: row()},
                    [Signal(PAIR, "flush", T, 1.0)],
                    (set(), 0, 4, False),
                    lambda *_: quote(),
                    12,
                    0.0015,
                ),
                set(),
            )
        with closing(sqlite3.connect(self.journal.path)) as db:
            self.assertEqual(
                db.execute("SELECT reason FROM opportunities").fetchone()[0],
                "wallet_unverified",
            )

    def test_weekly_once_per_india_week(self):
        weekly(self.root, "crypto", T)
        weekly(self.root, "crypto", T + DAY)
        weekly(self.root, "crypto", T + 7 * DAY)
        with closing(sqlite3.connect(self.journal.path)) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM reviews").fetchone()[0], 2
            )

    def test_thin_exit_is_excluded_from_training(self):
        self.scan()
        with patch("time.time", return_value=T + 306):
            self.journal.scan(
                T + 300,
                {PAIR: row()},
                [],
                (set(), 0, 4, False),
                lambda *_: quote(110, T + 300, 0.11),
                12,
                0.0015,
            )
        with closing(sqlite3.connect(self.journal.path)) as db:
            self.assertEqual(
                db.execute(
                    "SELECT exit_reason,gap FROM opportunities JOIN decisions USING(pair,tag)"
                ).fetchone(),
                ("target", 1),
            )

    def test_invalid_bar_cannot_create_shadow_target(self):
        self.scan()
        with patch("time.time", return_value=T + 606):
            self.journal.scan(
                T + 600,
                {PAIR: dict(row(), high=110, data_ok=False)},
                [],
                (set(), 0, 4, False),
                lambda *_: quote(stamp=T + 600),
                12,
                0.0015,
            )
        with closing(sqlite3.connect(self.journal.path)) as db:
            self.assertEqual(
                db.execute(
                    "SELECT exit_at,gap FROM opportunities JOIN decisions USING(pair,tag)"
                ).fetchone(),
                (None, 1),
            )

    def test_weekly_model_replacement_cancels_pending_order(self):
        self.scan()
        self.selector.load_model(T)
        # A weekly review can demote a rule without changing the training cutoff.
        (self.root / "active-net3.json").write_text(
            (ARTIFACTS / "crypto.json").read_text()
        )
        with closing(sqlite3.connect(self.journal.path)) as db:
            reason = self.selector.recheck(
                db, PAIR, f"flush@{T}", T + 7, 100, 12, 0.0015
            )
        self.assertEqual(reason, "model_changed")

    def test_final_crypto_book_can_cancel_selection(self):
        strategy = Adaptive({"stake_amount": 12})
        strategy.journal = self.journal
        strategy.dp = SimpleNamespace()
        for i, (book, reason) in enumerate(
            [
                (quote(qty=0.05), "insufficient_depth"),
                ({"bids": [(99, 1)], "asks": [(100, 1)]}, "wide_spread"),
                (quote(stamp=T * 1000), "book_unavailable"),
                (
                    {"bids": [(99.99, 1)], "asks": [(100, 0.01), (101, 1)]},
                    "risk_reward",
                ),
                ({"bids": [(120.99, 1)], "asks": [(121, 1)]}, "stake_or_risk"),
            ]
        ):
            stamp = T + 300 * i
            strategy.allowed = self.scan(stamp)
            self.assertTrue(strategy.allowed)
            strategy.dp.orderbook = lambda *_, snapshot=book: snapshot
            with patch("time.time", return_value=stamp + 7):
                self.assertFalse(
                    strategy.confirm_trade_entry(
                        PAIR,
                        entry_tag=f"flush@{stamp}",
                        amount=0.1,
                        rate=100,
                        side="long",
                        current_time=NOW + timedelta(seconds=stamp - T + 7),
                    )
                )
            self.assertFalse(strategy.allowed)
            with closing(sqlite3.connect(self.journal.path)) as db:
                self.assertEqual(
                    db.execute(
                        "SELECT reason FROM opportunities WHERE stamp=?", (stamp,)
                    ).fetchone()[0],
                    reason,
                )

    def test_guard_and_approved_freqtrade_entry(self):
        strategy = Adaptive({"runmode": RunMode.LIVE, "dry_run": False})
        with self.assertRaises(ValueError):
            strategy.bot_start()
        strategy.config.update(
            runmode=RunMode.DRY_RUN,
            dry_run=True,
            dry_run_wallet=50,
            stake_amount=12,
            max_open_trades=4,
            user_data_dir=self.root,
        )
        strategy.bot_start()
        strategy.dp = SimpleNamespace(orderbook=lambda *_: quote())
        strategy.journal = self.journal
        strategy.allowed = self.scan()
        tag = f"flush@{T}"
        with patch.object(
            Adaptive,
            "get_latest_candle",
            return_value=(
                {"data_ok": True, "flush": True},
                NOW - timedelta(seconds=300),
            ),
        ):
            self.assertEqual(
                strategy.get_entry_signal(PAIR, "5m", None), (SignalDirection.LONG, tag)
            )
        with (
            patch("time.time", return_value=T),
            patch("strategies.MultiSignal.Trade.get_trades_proxy", return_value=[]),
            patch("strategies.Channel.Trade.get_total_closed_profit", return_value=0),
        ):
            order = {
                "pair": PAIR,
                "current_time": NOW,
                "entry_tag": tag,
                "side": "long",
                "amount": 0.1,
                "rate": 100,
            }
            self.assertTrue(strategy.confirm_trade_entry(**order))
            self.assertFalse(strategy.confirm_trade_entry(**order))
        legacy = SimpleNamespace(enter_tag="reversion@123", open_rate=100)
        self.assertAlmostEqual(strategy.custom_stoploss(PAIR, legacy, 100, False), 0.02)


class IndianEquities(Temp):
    def setUp(self):
        super().setUp()
        self.worker = Equities(self.root, "test")
        self.tag = f"flush@{T}"

    def pending(self, pair):
        with closing(self.worker.connect()) as db, db:
            db.execute(
                "INSERT INTO opportunities(pair,tag,stamp,reason) VALUES(?,?,?,'selected')",
                (pair, self.tag, T),
            )

    def test_symbol_stale_missing_depth(self):
        payload = {
            "instrument_token": NSE["SBIN"],
            "timestamp": NOW.isoformat(),
            "depth": {
                "buy": [{"price": 99.99, "quantity": 400}],
                "sell": [{"price": 100, "quantity": 400}],
            },
        }
        self.assertEqual(depth(payload, T)["asks"][0], (100, 400))
        with self.assertRaises(ValueError):
            depth(payload, T + 20)
        with (
            patch("time.time", return_value=T),
            patch("strategies.lab.nse.get", return_value={"k": payload}),
        ):
            self.assertFalse(books("test", ["ITC"]))
            self.assertIn("SBIN", books("test", ["SBIN"]))
        self.assertFalse(session(NOW.replace(hour=14, minute=40), True))
        self.assertFalse(session(NOW - timedelta(days=1)))

    def test_share_rounding_restart_and_session_exit(self):
        for sym in ("ITC", "SBIN", "BEL"):
            self.pending(sym)
        self.assertTrue(self.worker.fill("ITC", self.tag, quote(130), NOW))
        self.assertFalse(self.worker.fill("ITC", self.tag, quote(130), NOW))
        self.assertTrue(self.worker.fill("SBIN", self.tag, quote(1000), NOW))
        self.assertFalse(self.worker.fill("BEL", self.tag, quote(100), NOW))
        after = Equities(self.root, "test")
        with closing(after.connect()) as db:
            risk, cash = balance(db, NOW)
            self.assertEqual(cash, 920)
            self.assertEqual(risk, ({"ITC", "SBIN"}, 2, 2, ""))
        close = NOW.replace(hour=15, minute=10)
        after.settle(
            {
                "ITC": quote(130, close.timestamp()),
                "SBIN": quote(1001, close.timestamp()),
            },
            close,
        )
        with closing(after.connect()) as db:
            self.assertEqual(balance(db, close)[0], (set(), 2, 2, ""))
            p = db.execute("SELECT * FROM positions WHERE pair='ITC'").fetchone()
            self.assertEqual(p["qty"], 16)
            self.assertLess(p["net"], 0)
            self.assertEqual(p["reason"], "session_end")
        self.assertIn("2/4 entries", render("nse", root=self.root, now=close))

    def test_exact_whole_share_depth_and_stop_retry_after_restart(self):
        book = quote(130, qty=16)
        with (
            patch("time.time", return_value=T),
            patch.object(Selector, "load_model", return_value=Approved()),
        ):
            choices = self.worker.journal.scan(
                T,
                {"ITC": row()},
                [Signal("ITC", "flush", T, 1.0)],
                (set(), 0, 2, False),
                lambda *_: book,
                2100,
                0,
            )
        self.assertEqual(choices, {("ITC", self.tag)})
        self.assertTrue(self.worker.fill("ITC", self.tag, book, NOW))
        self.worker.settle({"ITC": quote(128, T + 5, 15)}, NOW + timedelta(seconds=5))
        after = Equities(self.root, "test")
        after.settle({"ITC": quote(130, T + 10, 16)}, NOW + timedelta(seconds=10))
        with closing(after.connect()) as db:
            p = db.execute("SELECT * FROM positions").fetchone()
            self.assertEqual((p["exit"], p["reason"]), (129.99, "price_stop"))
            self.assertEqual(db.execute("SELECT stake FROM books").fetchone()[0], 2080)

    def test_reject_thin_sell_side_on_refresh(self):
        self.pending("ITC")
        book = quote(130)
        book["bids"] = [(129.99, 15)]
        self.assertFalse(self.worker.fill("ITC", self.tag, book, NOW))

    def test_cannot_buy_from_stale_or_small_book(self):
        for sym, book in (
            ("ITC", quote(110, T - 20)),
            ("SBIN", quote(120, T, 1)),
            ("BEL", quote(2400)),
        ):
            self.pending(sym)
            self.assertFalse(self.worker.fill(sym, self.tag, book, NOW))

    def test_refresh_quote_after_selection_and_persist_full_audit(self):
        bars = candles()

        def trigger(df, ref, market):
            df[list(FEATURES)] = 1.0
            df[list(RULES)] = False
            df.loc[df.index[-1], "flush"] = True
            return df

        clock = SimpleNamespace(now=lambda zone: NOW)
        with (
            patch.object(Equities, "frame", return_value=bars),
            patch("strategies.lab.nse.datetime", clock),
            patch("strategies.lab.nse.get", return_value={"status": "NORMAL_OPEN"}),
            patch("strategies.lab.nse.enrich", trigger),
            patch(
                "strategies.lab.nse.books",
                side_effect=[
                    {p: quote(100) for p in NSE},
                    {p: quote(104) for p in NSE},
                ],
            ) as http,
            patch("time.time", return_value=T),
            patch.object(Selector, "load_model", return_value=Approved()),
        ):
            self.worker.scan(T)
        self.assertEqual(http.call_count, 2)
        with closing(self.worker.connect()) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM decisions").fetchone()[0], 16
            )
            self.assertEqual(
                db.execute("SELECT count(*) FROM positions WHERE entry=104").fetchone()[
                    0
                ],
                2,
            )
        self.assertIn("paper_fill", render("why", "1", self.root, now=NOW))


def search_reply(high=False):
    item = {
        "url": URL,
        "symbol": PAIR,
        "summary": "Public news",
        "impact": "Higher costs could weigh on margins.",
        "direction": "down",
        "published_utc": (NOW - timedelta(minutes=5)).isoformat(),
        "high_risk": high,
    }
    return {
        "status": "completed",
        "output": [
            {
                "type": "web_search_call",
                "status": "completed",
                "action": {"sources": [{"url": URL}]},
            },
            {
                "type": "message",
                "content": [
                    {"type": "output_text", "text": json.dumps({"events": [item]})}
                ],
            },
        ],
    }


class News(Temp):
    def setUp(self):
        super().setUp()
        self.intel = Intel(self.root)
        self.keys = {"OPENAI_API_KEY": "secret1", "GEMINI_API_KEY": "secret2"}

    def test_gemini_veto_survives_restart_and_expires(self):
        decision = {
            "answers": {
                "danger": {"noul": 0.9},
                "support": {"noul": 0.1},
                "against": {"noul": 0.8},
            }
        }
        with (
            patch("time.time", return_value=T),
            patch(
                "strategies.lab.intel.post", side_effect=[search_reply(), decision]
            ) as api,
        ):
            self.intel.refresh([PAIR], self.keys, T)
            self.assertEqual(api.call_count, 2)
            self.assertNotIn("secret", str(api.call_args.args[2]))
            self.assertIn("questions", api.call_args.args[2])
        cached = Intel(self.root).snapshot("crypto", T + 5)
        self.assertTrue(review_for(cached, "crypto", PAIR)["veto"])
        self.assertEqual(review_for(cached, "crypto", PAIR)["status"], "reviewed")
        self.assertFalse(
            review_for(self.intel.snapshot("crypto", T + 6 * 3600), "crypto", PAIR)[
                "veto"
            ]
        )

    def test_news_veto_does_not_depend_on_gemini(self):
        with (
            patch("time.time", return_value=T),
            patch(
                "strategies.lab.intel.post",
                side_effect=[search_reply(True), TimeoutError()],
            ),
            self.assertRaises(TimeoutError),
        ):
            self.intel.refresh([PAIR], self.keys, T)
        self.assertTrue(self.intel.snapshot("crypto", T)[PAIR]["veto"])
        self.assertEqual(
            self.intel.snapshot("crypto", T)[PAIR]["status"], "gemini_missing"
        )
        self.assertTrue(review_for({"NSE": {"veto": True}}, "nse", "ITC")["veto"])

    def test_daily_attempt_budget_persists_and_rolls_over(self):
        with patch("strategies.lab.intel.post", side_effect=TimeoutError()) as api:
            for vendor, limit in (("openai", 2), ("gemini", 24)):
                for _ in range(limit):
                    with self.assertRaises(TimeoutError):
                        self.intel.call(vendor, "model", T, {}, {})
                with self.assertRaisesRegex(ValueError, "limit"):
                    Intel(self.root).call(vendor, "model", T, {}, {})
                with self.assertRaises(TimeoutError):
                    self.intel.call(
                        vendor,
                        "model",
                        int(NOW.replace(hour=0, minute=0).timestamp()) + DAY,
                        {},
                        {},
                    )
            self.assertEqual(api.call_count, 28)

    def test_reject_uncited_future_stale(self):
        obj = search_reply()
        self.assertFalse(parse_news(obj, {PAIR}, T - 600))
        self.assertFalse(parse_news(obj, {PAIR}, T + DAY))
        obj["output"][0]["action"]["sources"] = []
        with self.assertRaises(ValueError):
            parse_news(obj, {PAIR}, T)


class TelegramDesk(unittest.IsolatedAsyncioTestCase):
    async def test_private_handler_rejects_wrong_user_and_chat(self):
        tg = object.__new__(DeskTelegram)
        tg._config = {"telegram": {"chat_id": "42", "authorized_users": ["42"]}}
        tg._send_msg = AsyncMock()
        for chat, user in [(42, 8), (17, 42)]:
            update = SimpleNamespace(
                message=SimpleNamespace(
                    chat_id=chat, message_thread_id=None, text="/why"
                ),
                callback_query=None,
                effective_user=SimpleNamespace(id=user),
            )
            await tg._desk(update, SimpleNamespace(args=[]))
        tg._send_msg.assert_not_awaited()

    async def test_delayed_control_cannot_resume_entries(self):
        tg = object.__new__(DeskTelegram)
        tg._send_msg = AsyncMock()
        tg._rpc = SimpleNamespace(_rpc_start=lambda: self.fail("Stale command ran"))
        update = SimpleNamespace(
            effective_message=SimpleNamespace(
                date=datetime.now(IST) - timedelta(minutes=3)
            )
        )
        await DeskTelegram._start.__wrapped__(tg, update, None)
        tg._send_msg.assert_awaited_once()
        self.assertIn("Expired", tg._send_msg.await_args.args[0])

    def test_real_native_application_registers_desk_without_polling(self):
        tg = object.__new__(DeskTelegram)
        tg._config = {"telegram": {"token": "123:" + "a" * 30}}
        app = tg._init_telegram_app()
        tg._init_keyboard()
        self.assertIn("/report", functools.reduce(operator.iadd, tg._keyboard, []))
        commands = set().union(*(h.commands for h in app.handlers[0]))
        self.assertTrue({"report", "why", "resume", "news", "models"} <= commands)

    async def test_private_report_once_per_day_and_retry(self):
        with tempfile.TemporaryDirectory() as directory:
            base = Path(directory)
            (base / "last-report").write_text("2026-12-19")
            send = AsyncMock(side_effect=TimeoutError)
            with self.assertRaises(TimeoutError):
                await digest(base, NOW, send)
            self.assertEqual((base / "last-report").read_text(), "2026-12-19")
            send = AsyncMock()
            await digest(base, NOW, send)
            await digest(base, NOW, send)
            send.assert_awaited_once()
            self.assertIn("2026-12-20", send.call_args.args[0])


class RegressionChecks(Temp):
    def test_empty_and_nonfinite_replays(self):
        table = pd.DataFrame(
            columns=[
                "stamp",
                "pair",
                "rule",
                "priority",
                "stake",
                "ended",
                "net",
                "value",
            ]
        )
        empty = replay(table, "nse", "model")
        self.assertEqual((empty["fills"], empty["days"], empty["net_inr"]), (0, 0, 0))
        table.loc[0] = [T, "SBIN", "flush", 1, 1000, T + 300, np.nan, 998]
        with self.assertRaises(ValueError):
            replay(table, "nse", "model")

    def test_weekly_retrain_uses_mature_gap_free_history(self):
        selector = Selector(self.root, "crypto")
        journal = Journal(self.root, selector)
        cutoff = T + 70 * DAY
        with closing(sqlite3.connect(journal.path)) as db, db:
            for i in range(2100):
                start = T + i * 2880
                key = f"flush@{start}"
                features = dict.fromkeys(FEATURES, 1.0)
                features["vol"] = 1 + i % 4
                result = 2.9 if i % 2 else -1.8
                db.execute(
                    """INSERT INTO opportunities(stamp,tag,pair,strategy,stake,entry_ask,exit_price,exit_at,net_usdt,reason)
                    VALUES(?,?,?,'flush',10,100,?,?,?,'model_filter')""",
                    (start, key, PAIR, 100.3 + result, start + 1800, result / 10),
                )
                db.execute(
                    "INSERT INTO decisions(tag,pair,features,gap,version) VALUES(?,?,?,?,'net3-v2-1')",
                    (key, PAIR, json.dumps(features), int(i == 0)),
                )
        weekly(self.root, "crypto", cutoff)
        self.assertEqual(selector.load_model(cutoff).cutoff, cutoff)
        with closing(sqlite3.connect(journal.path)) as db:
            self.assertEqual(
                db.execute("SELECT action,samples FROM reviews").fetchone(),
                ("refit", 2099),
            )

    def test_reports_include_actual_fill_and_skip_only_nonfills(self):
        selector = Selector(self.root, "crypto")
        journal = Journal(self.root, selector)
        with (
            patch("time.time", return_value=T + 5),
            patch.object(Selector, "load_model", return_value=Approved()),
        ):
            journal.scan(
                T,
                {PAIR: row()},
                [Signal(PAIR, "flush", T, 1.0)],
                (set(), 0, 4, False),
                lambda *_: quote(),
                12,
                0.0015,
            )
        (self.root / "wallet.json").write_text('{"inr_per_usdt":"92"}')
        with closing(sqlite3.connect(self.root / "paper.sqlite")) as db, db:
            db.executescript("""
              CREATE TABLE trades(id,pair,enter_tag,close_date,close_profit_abs,amount,open_rate,close_rate,fee_open,fee_close,exit_reason);
              CREATE TABLE orders(ft_trade_id,amount,ft_order_side,filled,order_filled_date);
              """)
            db.execute(
                """INSERT INTO trades VALUES(1,?,?,datetime(?,'unixepoch'),1,.1,100,110,.0015,.0015,'target')""",
                (PAIR, f"flush@{T}", T + 900),
            )
            db.execute(
                "INSERT INTO orders VALUES(1,.1,'buy',.1,datetime(?,'unixepoch'))",
                (T + 10,),
            )
        report = render("report", root=self.root, now=NOW)
        self.assertIn("1/4 entries", report)
        self.assertIn("+92.00", report)
        self.assertIn("paper fill #1", render("why", "1", self.root, now=NOW))
