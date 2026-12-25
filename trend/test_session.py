"""Tests for the scheduled research worker and both net-reward entry paths."""

import json
import sqlite3
from contextlib import closing
from datetime import timedelta
from unittest.mock import Mock, patch

from freqtrade.enums import RunMode

from desk import render
from strategies.Adaptive import Adaptive
from strategies.journal import Journal
from strategies.lab.context import due
from strategies.lab.intel import Intel, parse_news, review_for
from strategies.lab.nse import Equities
from strategies.lab.rules import LEGACY_TARGET, TARGET, trade_plan
from strategies.lab.selection import Selector, exit_check
from strategies.portfolio import Signal
from test_adaptive import NOW, PAIR, Approved, T, Temp, quote, row, search_reply

ENV = {"OPENAI_API_KEY": "test-a", "GEMINI_API_KEY": "test-b"}
MORNING = int(NOW.replace(hour=9, minute=5).timestamp())
MIDDAY = int(NOW.replace(hour=12, minute=30).timestamp())


def article(pair, when, **overrides):
    reply = search_reply()
    block = reply["output"][1]["content"][0]
    obj = json.loads(block["text"])
    obj["events"][0].update(symbol=pair, published_utc=when.isoformat(), **overrides)
    block["text"] = json.dumps(obj)
    return reply


def decision(against=0.1, support=0.8):
    return {
        "answers": {
            k: {"noul": v}
            for k, v in (("danger", 0.1), ("support", support), ("against", against))
        }
    }


class ScheduledNews(Temp):
    def test_once_per_slot_over_restarts_and_expiry(self):
        self.assertIsNone(due(MORNING - 1))
        self.assertEqual(due(MORNING)[1], "before_open")
        self.assertIsNone(due(MORNING + 900))
        with patch.object(Intel, "refresh") as refresh:
            for t in (MORNING, MIDDAY):
                self.assertTrue(Intel(self.root).scheduled(["ITC", PAIR], ENV, t))
                self.assertFalse(Intel(self.root).scheduled(["ITC", PAIR], ENV, t + 5))
            self.assertFalse(Intel(self.root).scheduled(["ITC"], ENV, MIDDAY + 1800))
            self.assertTrue(
                Intel(self.root).scheduled(["ITC", PAIR], ENV, MORNING + 86400)
            )
            self.assertEqual(refresh.call_count, 3)

    def test_weekend_and_failed_search_never_repeated(self):
        with patch.object(Intel, "refresh", side_effect=TimeoutError()) as api:
            sunday = MORNING - 86400
            self.assertFalse(Intel(self.root).scheduled(["SBIN"], ENV, sunday))
            with self.assertRaises(TimeoutError):
                Intel(self.root).scheduled(["SBIN", PAIR], ENV, sunday)
            api.assert_called_once_with([PAIR], ENV, sunday)
            self.assertFalse(Intel(self.root).scheduled([PAIR], ENV, sunday + 60))

    def test_overnight_evidence_has_session_horizon(self):
        friday = NOW.replace(hour=16) - timedelta(days=3)
        earlier = article("SBIN", friday.replace(hour=15, minute=29))
        self.assertFalse(parse_news(earlier, {"SBIN"}, MORNING))
        intel = Intel(self.root)
        with (
            patch("time.time", return_value=MORNING),
            patch(
                "strategies.lab.intel.post",
                side_effect=[article("SBIN", friday), decision(0.85, 0.1)],
            ) as post,
        ):
            intel.scheduled(["SBIN"], ENV, MORNING)
        msg = post.call_args.args[2]["input"]
        self.assertIn("15:10 IST", msg)
        self.assertNotIn("Higher costs", msg)
        self.assertNotIn("test-a", msg)
        review = review_for(intel.snapshot("nse", MIDDAY), "nse", "SBIN")
        self.assertEqual(review["bias"], "adverse")
        self.assertTrue(review["veto"])
        self.assertNotIn("SBIN", intel.snapshot("nse", MIDDAY + 3 * 3600))
        self.assertNotIn("SBIN", intel.snapshot("crypto", MIDDAY))
        text = render("news", root=self.root, now=NOW)
        self.assertIn("09:05 and 12:30", text)
        self.assertIn("Higher costs", text)
        self.assertIn("adverse", text)

    def test_later_bullish_article_does_not_erase_market_veto(self):
        intel = Intel(self.root)
        with (
            patch("time.time", return_value=MORNING),
            patch(
                "strategies.lab.intel.post",
                side_effect=[
                    article("NSE", NOW - timedelta(hours=4), high_risk=True),
                    decision(),
                ],
            ),
        ):
            intel.scheduled(["ITC"], ENV, MORNING)
        with (
            patch("time.time", return_value=MIDDAY),
            patch(
                "strategies.lab.intel.post",
                side_effect=[article("ITC", NOW, direction="up"), decision()],
            ),
        ):
            intel.scheduled(["ITC"], ENV, MIDDAY)
        snapshot = intel.snapshot("nse", MIDDAY + 30)
        self.assertEqual(snapshot["ITC"]["bias"], "favorable")
        self.assertEqual(review_for(snapshot, "nse", "ITC")["bias"], "high_risk")
        self.assertFalse(
            review_for(intel.snapshot("crypto", MIDDAY + 30), "crypto", PAIR)["veto"]
        )

    def test_bad_citation_does_not_erase_valid_high_risk_event(self):
        raw = article("ITC", NOW, high_risk=True)
        data = raw["output"][1]["content"][0]
        obj = json.loads(data["text"])
        obj["events"].insert(
            0, dict(obj["events"][0], url="https://example.org/unverified")
        )
        data["text"] = json.dumps(obj)
        events = parse_news(raw, {"ITC"}, T)
        self.assertEqual(len(events), 1)
        self.assertTrue(events[0][4])

    def test_malformed_response_does_not_clear_news(self):
        intel = Intel(self.root)
        with (
            patch("time.time", return_value=T),
            patch("strategies.lab.intel.post", return_value=[]),
            self.assertRaises(ValueError),
        ):
            intel.refresh(["ITC"], ENV, T)
        self.assertNotIn("ITC", intel.snapshot("nse", T))
        with closing(sqlite3.connect(intel.path)) as db:
            self.assertEqual(
                db.execute("SELECT status FROM requests").fetchone()[0], "error"
            )

    def test_late_review_and_as_of_visibility(self):
        intel = Intel(self.root)
        with (
            patch("time.time", side_effect=[T + 1, T + 2, T + 3, T + 6]),
            patch(
                "strategies.lab.intel.post",
                side_effect=[article("ITC", NOW), decision(0.8, 0.1)],
            ),
        ):
            intel.refresh(["ITC"], ENV, T)
        self.assertNotIn("ITC", intel.snapshot("nse", T))
        self.assertEqual(
            intel.snapshot("nse", T + 4)["ITC"]["status"], "gemini_missing"
        )
        self.assertTrue(intel.snapshot("nse", T + 7)["ITC"]["veto"])


class RiskDecisions(Temp):
    def test_net_ratio_includes_both_fees_and_whole_share_costs(self):
        for market, stake, risk, reward in (
            ("crypto", 1237.5, 22.24716, 67.95484),
            ("nse", 2100, 20.38199, 63.45264),
        ):
            plan = trade_plan(market, 100, stake)
            self.assertAlmostEqual(plan.risk, risk, places=5)
            self.assertAlmostEqual(plan.reward, reward, places=5)
            self.assertGreaterEqual(plan.ratio, 3)
            self.assertTrue(plan.allowed)
            with patch.dict(TARGET, LEGACY_TARGET):
                self.assertFalse(trade_plan(market, 100, stake).allowed)
        self.assertFalse(trade_plan("crypto", 100, 12, 0.0065).allowed)
        self.assertFalse(trade_plan("crypto", 100, 12, impact_bps=8).allowed)
        with self.assertRaises(ValueError):
            trade_plan("nse", float("nan"), 100)

    def test_new_targets_and_earlier_positions_keep_different_exits(self):
        for market in ("crypto", "nse"):
            mid = 100 * (1 + LEGACY_TARGET[market])
            self.assertIsNone(exit_check(market, "flush", 100, mid, 120, T))
            self.assertEqual(
                exit_check(market, "flush", 100, mid, 120, T, legacy=True), "target"
            )
            self.assertEqual(
                exit_check(market, "flush", 100, 100 * (1 + TARGET[market]), 120, T),
                "target",
            )
        self.assertEqual(
            exit_check("nse", "flush", 100, 101, 180, MIDDAY + 9600), "session_end"
        )

    def scan(self, selector, fee=0.0015):
        journal = Journal(self.root, selector)
        rows = {PAIR: row(), "ETH/USDT": row()}
        signals = [Signal(k, "flush", T, 1.0) for k in rows]
        with (
            patch("time.time", return_value=T + 5),
            patch.object(Selector, "load_model", return_value=Approved()),
            patch(
                "strategies.lab.intel.post",
                side_effect=AssertionError("network in scan"),
            ),
        ):
            return journal.scan(
                T, rows, signals, (set(), 3, 4, False), lambda *_: quote(), 12, fee
            )

    def test_news_changes_ranking_only_for_eligible_signals(self):
        sel = Selector(self.root, "crypto")
        with patch.object(
            Selector,
            "cache",
            return_value={"ETH/USDT": {"veto": False, "bias": "favorable"}},
        ):
            self.assertEqual(self.scan(sel), {("ETH/USDT", f"flush@{T}")})

    def test_contrary_scheduled_review_rejects_otherwise_valid_signal(self):
        sel = Selector(self.root, "crypto")
        with (
            patch("time.time", return_value=T),
            patch(
                "strategies.lab.intel.post",
                side_effect=[article(PAIR, NOW), decision(0.82, 0.15)],
            ),
        ):
            sel.intel.refresh([PAIR], ENV, T)
        self.assertEqual(self.scan(sel), {("ETH/USDT", f"flush@{T}")})
        with closing(sqlite3.connect(self.root / "opportunities.sqlite")) as db:
            self.assertEqual(
                db.execute(
                    "SELECT reason FROM opportunities WHERE pair=?", (PAIR,)
                ).fetchone()[0],
                "news_headwind",
            )

    @patch("time.time", return_value=T)
    def test_crypto_rechecks_fee_at_order_and_logs_both_plans(self, clock):
        self.root = self.root / "runtime"
        sel = Selector(self.root, "crypto")
        choices = self.scan(sel)
        strategy = Adaptive(
            {
                "runmode": RunMode.DRY_RUN,
                "dry_run": True,
                "trading_mode": "spot",
                "user_data_dir": self.root.parent,
                "fee": 0.0065,
                "stake_amount": 12,
            }
        )
        strategy.bot_start()
        strategy.allowed = choices
        strategy.dp = Mock()
        strategy.dp.orderbook.return_value = quote()
        self.assertFalse(
            strategy.confirm_trade_entry(
                PAIR,
                current_time=NOW,
                entry_tag=f"flush@{T}",
                amount=0.1,
                rate=101,
                side="long",
            )
        )
        with closing(sqlite3.connect(strategy.journal.path)) as db:
            reason, first, last = db.execute(
                "SELECT reason,signal_plan,order_plan FROM opportunities JOIN plans USING(pair,tag) WHERE pair=?",
                (PAIR,),
            ).fetchone()
            self.assertEqual(reason, "risk_reward")
            self.assertGreaterEqual(json.loads(first)["ratio"], 3)
            self.assertLess(json.loads(last)["ratio"], 3)

    def test_nse_refresh_can_veto_or_block_unprofitable_plan_before_fill(self):
        worker = Equities(self.root, "test")
        with closing(worker.connect()) as db, db:
            for p in ("ITC", "SBIN"):
                db.execute(
                    "INSERT INTO opportunities(pair,tag,stamp,reason) VALUES(?,?,?,'selected')",
                    (p, f"flush@{T}", T),
                )
        with patch.object(Selector, "cache", return_value={"ITC": {"veto": True}}):
            self.assertFalse(worker.fill("ITC", f"flush@{T}", quote(), NOW))
        with patch.dict(TARGET, LEGACY_TARGET):
            self.assertFalse(worker.fill("SBIN", f"flush@{T}", quote(), NOW))
        with closing(worker.connect()) as db:
            self.assertEqual(
                db.execute("SELECT count(*) FROM positions").fetchone()[0], 0
            )
            self.assertEqual(
                {r[0] for r in db.execute("SELECT reason FROM opportunities")},
                {"news_veto", "risk_reward"},
            )


class WeeklyEvidence(Temp):
    def test_reconstruct_then_expire_packaged_checks(self):
        import pandas as pd

        from strategies.lab.models import ARTIFACTS, DAY, Ensemble

        for market in ("crypto", "nse"):
            model = Ensemble.load(ARTIFACTS / f"{market}.json", market, T)
            wallet, card = model.wallet, model.card
            empty = pd.DataFrame(columns=["stamp", "ended"])
            model.verify(empty, model.cutoff, rolling=True)
            self.assertEqual(model.card, card)
            self.assertEqual(model.wallet, wallet)
            model.verify(empty, model.cutoff + 50 * DAY, rolling=True)
            self.assertFalse(model.ready)
            self.assertFalse(model.card)
            model.history[0][1] = model.cutoff + 1
            with self.assertRaisesRegex(ValueError, "boundary"):
                model.verify(empty, model.cutoff + DAY, rolling=True)

    def test_first_week_excludes_old_target_observations(self):
        from strategies.lab.models import DAY
        from strategies.lab.rules import FEATURES
        from strategies.lab.selection import weekly

        sel = Selector(self.root, "crypto")
        journal = Journal(self.root, sel)
        model = sel.load_model(T)
        start = model.cutoff
        with closing(sqlite3.connect(journal.path)) as db, db:
            for i in range(8):
                stamp = start + i * DAY
                key = f"flush@{stamp}"
                db.execute(
                    """INSERT INTO opportunities(stamp,tag,pair,strategy,stake,entry_ask,exit_price,exit_at,net_usdt,reason)
                   VALUES(?,?,?,'flush',12,100,102,?,.2,'model_filter')""",
                    (stamp, key, PAIR, stamp + 1800),
                )
                db.execute(
                    "INSERT INTO decisions(tag,pair,features,gap,version) VALUES(?,?,?,?,?)",
                    (
                        key,
                        PAIR,
                        json.dumps(dict.fromkeys(FEATURES, 1.0)),
                        int(i == 1),
                        "short-v1-0" if i == 0 else "net3-v2-0",
                    ),
                )
        with patch.object(
            type(model), "verify", autospec=True, side_effect=type(model).verify
        ) as review:
            weekly(self.root, "crypto", start + 7 * DAY)
        frame = review.call_args.args[1]
        self.assertTrue((frame.stake == 1237.5).all())
        self.assertAlmostEqual(frame.value.iloc[0], 1237.5 * 1.02)
        self.assertAlmostEqual(frame.net.iloc[0], 100 * 0.2 / 12)
        with closing(sqlite3.connect(journal.path)) as db:
            self.assertEqual(
                db.execute("SELECT action,samples FROM reviews").fetchone(),
                ("rolling", 5),
            )
        self.assertTrue((self.root / "active-net3.json").exists())
        self.assertEqual(sel.load_model(start + 7 * DAY).cutoff, start)
