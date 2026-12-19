import io
import sqlite3
import tempfile
import unittest
from contextlib import closing, redirect_stdout
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import Mock, patch

import pandas as pd
from freqtrade.enums import RunMode

from multi_study import BASE, PAIRS, STRESS
from report import report
from signal_study import outcomes
from strategies.journal import Journal, quote
from strategies.MultiSignal import MultiSignal, Trade
from strategies.portfolio import RULES, Signal, daily_used, indicators, rank, signals

PAIR = "BTC/USDT"
OTHER = "ETH/USDT"
NOW = datetime(2026, 1, 1, 18, 30, tzinfo=UTC)  # midnight in India
STAMP = int(NOW.timestamp())
BOOK = {"asks": [[100, 5]], "bids": [[99.99, 4]]}
RISK = (set(), 0, 4, False)


def candles(prices, end=NOW, freq="5min"):
    frame = pd.DataFrame({"close": prices, "volume": 10})
    frame["open"] = frame["high"] = frame["low"] = frame.close
    frame["date"] = pd.date_range(end=end, periods=len(frame), freq=freq)
    return frame


def trade(when, opened=True):
    return SimpleNamespace(date_entry_fill_utc=when, is_open=opened, pair=PAIR)


class Rules(unittest.TestCase):
    def test_config(self):
        self.assertEqual((BASE, STRESS), (0.0015, 0.0065))
        self.assertEqual(len(set(PAIRS)), 20)
        self.assertTrue(all(pair.endswith("/USDT") for pair in PAIRS))
        with self.assertRaises(ValueError):
            MultiSignal({"dry_run": False}).bot_start()

    def test_daily_breakout_published_once_and_only_on_close(self):
        daily = candles(
            [90, 110] * 40 + [111] * 20 + [120], end=NOW - timedelta(days=1), freq="D"
        )
        base = candles([110] * 4, end=NOW + timedelta(minutes=5))
        df = indicators(base.copy(), lambda tf: daily if tf == "1d" else pd.DataFrame())
        self.assertEqual(df.trend.tolist(), [0, 1, 0, 0])
        future = pd.concat([daily, candles([12])], ignore_index=True)
        after = indicators(
            base.copy(), lambda tf: future if tf == "1d" else pd.DataFrame()
        )
        pd.testing.assert_frame_equal(df, after)

    def test_every_rule_fires_and_ignores_future_and_zero_volume(self):
        examples = {
            "trend": [90, 110] * 40 + [111] * 20 + [120],
            "swing": [90] * 85 + [110] * 19 + [109, 111],
            "momentum": [90] * 80 + [100] * 20 + [103],
            "reversion": [90] * 80 + [110] * 19 + [105, 108],
            "breakout": [100] * 100 + [102],
        }
        for name, prices in examples.items():
            with self.subTest(rule=name):
                bars = candles(prices)
                bars.loc[bars.index[-1], ["open", "volume"]] = [100, 30]
                entry, leave = signals(name, bars)
                self.assertGreater(entry.iloc[-1], 0)
                future = pd.concat([bars, candles([1, 1000])], ignore_index=True)
                for before, after in zip(
                    (entry, leave), signals(name, future), strict=True
                ):
                    pd.testing.assert_series_equal(before, after.iloc[:-2])
                bars.loc[bars.index[-1], "volume"] = 0
                self.assertEqual(signals(name, bars)[0].iloc[-1], 0)

    def test_limits_and_competition(self):
        a = Signal(PAIR, "swing", STAMP, 2)
        b = Signal(PAIR, "trend", STAMP, 3)
        c = Signal(OTHER, "breakout", STAMP, 1)
        batch = [a, c, b]
        decisions = rank(batch, set(), 3, 4, False, {})
        self.assertEqual(decisions, {a: "same_pair", b: "selected", c: "lower_rank"})
        self.assertEqual(decisions, rank(batch[::-1], set(), 3, 4, False, {}))
        self.assertEqual(rank(batch, {PAIR}, 1, 1, False, {})[c], "wallet_full")
        self.assertEqual(rank(batch, {PAIR}, 1, 4, False, {})[a], "already_open")
        self.assertEqual(rank(batch, set(), 0, 4, True, {})[b], "loss_freeze")
        self.assertEqual(
            rank(batch, set(), 0, 4, False, {PAIR: "wide_spread"})[c], "selected"
        )

    def test_fill_dates_survive_midnight_and_closed_trades(self):
        yesterday = NOW - timedelta(microseconds=1)
        records = [
            trade(yesterday),
            trade(NOW, False),
            trade(NOW),
            trade(None),
            trade(None, False),
        ]
        self.assertEqual(daily_used(records, NOW), 3)
        self.assertEqual(daily_used(records[:3], yesterday), 1)
        self.assertEqual(daily_used(records[:3], NOW + timedelta(days=1)), 0)

    def test_next_open_stop_gap_and_signal_exit(self):
        bars = pd.DataFrame(
            {
                "open": [10, 100, 98, 103],
                "low": [9, 99, 97, 102],
                "breakout": [1, 0, 0, 0],
                "exit_breakout": [False, False, True, False],
            }
        )
        self.assertEqual(list(outcomes(bars, "breakout")), [0.98])
        bars.loc[2, ["open", "low"]] = [101, 99]
        self.assertEqual(list(outcomes(bars, "breakout")), [1.03])

    def test_spread_and_depth(self):
        q = quote({"asks": [[100, 0.5], [101, 1]], "bids": [[99, 0.1]]}, 100)
        self.assertAlmostEqual(q.buy_impact_bps, 50)
        self.assertAlmostEqual(q.spread_bps, 10000 / 99.5)
        self.assertIsNone(q.sell_impact_bps)
        with self.assertRaises(ValueError):
            quote({"asks": [[100, 1]], "bids": [[101, 1]]}, 10)


class JournalTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.config = {
            "dry_run": True,
            "dry_run_wallet": 54.19,
            "stake_amount": 13.41,
            "max_open_trades": 4,
            "fee": BASE,
            "user_data_dir": self.root,
            "runmode": RunMode.DRY_RUN,
        }
        self.strategy = MultiSignal(self.config)
        self.strategy.bot_start()
        self.journal = self.strategy.journal
        self.s = Signal(PAIR, "breakout", STAMP, 3)
        self.row = {"low": 99, **{"exit_" + name: False for name in RULES}}

    def read(self):
        with closing(sqlite3.connect(self.journal.path)) as db:
            db.row_factory = sqlite3.Row
            return db.execute("SELECT * FROM opportunities").fetchall()

    def scan(self, signals=None, risk=RISK, stamp=STAMP, book=BOOK):
        signals = [self.s] if signals is None else signals
        with patch("strategies.journal.time.time", return_value=stamp + 1):
            return self.journal.scan(
                stamp, {PAIR: self.row}, signals, risk, lambda *_: book, 13.41, BASE
            )

    def test_daily_cap_shadow_exit_after_restart_and_fees(self):
        self.assertFalse(self.scan(risk=(set(), 4, 4, False)))
        self.journal = Journal(self.root / "runtime")
        self.assertFalse(self.scan())
        self.assertEqual(len(self.read()), 1)
        self.row["exit_breakout"] = True
        self.scan(
            [], stamp=STAMP + 300, book={"bids": [[101, 2]], "asks": [[101.01, 2]]}
        )
        record = self.read()[0]
        self.assertEqual(record["reason"], "daily_limit")
        self.assertEqual(record["exit_reason"], "breakout_exit")
        self.assertAlmostEqual(
            record["net_usdt"], 13.41 * (1.01 * (1 - BASE) - (1 + BASE))
        )

    def test_freeze_and_wallet_full_keep_tracking(self):
        for i, risk in enumerate([(set(), 0, 4, True), ({OTHER}, 0, 1, False)]):
            stamp = STAMP + i * 300
            signal = Signal(PAIR, "momentum", stamp, 3)
            self.assertFalse(self.scan([signal], risk, stamp))
        self.assertEqual(
            [o["reason"] for o in self.read()], ["loss_freeze", "wallet_full"]
        )

    def test_first_partial_candle_low_cannot_stop_out_shadow(self):
        self.scan()
        self.row["low"] = 90
        self.scan([], stamp=STAMP + 300)
        self.assertIsNone(self.read()[0]["exit_price"])
        self.scan([], stamp=STAMP + 600)
        self.assertEqual(self.read()[0]["exit_price"], 98.5)

    def test_bad_book_blocks_entry_and_unpriced_results(self):
        with self.assertLogs(level="WARNING"):
            self.assertFalse(self.scan(book={}))
        record = self.read()[0]
        self.assertEqual(record["reason"], "book_unavailable")
        self.assertIsNone(record["entry_ask"])
        self.assertIsNone(record["net_usdt"])

    def test_wide_spread_and_unfillable_depth(self):
        self.assertFalse(self.scan(book={"asks": [[100, 1]], "bids": [[99, 1]]}))
        self.assertFalse(
            self.scan(
                [Signal(PAIR, "trend", STAMP + 300, 1)],
                stamp=STAMP + 300,
                book={"asks": [[100, 0.01]], "bids": [[99.99, 1]]},
            )
        )
        self.assertEqual(
            [o["reason"] for o in self.read()], ["wide_spread", "insufficient_depth"]
        )

    def test_report_uses_only_filled_orders_and_never_double_counts(self):
        self.scan([self.s, Signal(PAIR, "swing", STAMP, 2)])
        directory = self.journal.path.parent
        with closing(sqlite3.connect(directory / "paper.sqlite")) as db:
            db.executescript("""
                CREATE TABLE trades(id, pair, enter_tag, open_rate, close_profit_abs, is_open);
                CREATE TABLE orders(ft_trade_id, ft_order_side, filled, order_filled_date);
                INSERT INTO orders VALUES (1,'buy',0.1,datetime('now')),(2,'buy',0,datetime('now'));
            """)
            db.executemany(
                "INSERT INTO trades VALUES (?,?,?,?,?,?)",
                [
                    (1, PAIR, self.s.tag, 100, 0.5, 0),
                    (2, PAIR, f"swing@{STAMP}", 100, 42, 0),
                ],
            )
            db.commit()
        with redirect_stdout(io.StringIO()) as output:
            report(directory, recent=2)
        self.assertIn("1/4 entries filled today", output.getvalue())
        self.assertIn("paper_fill", output.getvalue())
        self.assertIn("same_pair", output.getvalue())
        self.assertIn("paper   breakout", output.getvalue())
        self.assertIn("+0.50000", output.getvalue())
        self.assertNotIn("42.00000", output.getvalue())
        self.assertIn("shadow  swing", output.getvalue())
        self.assertNotIn("shadow  breakout", output.getvalue())

    @patch.object(Trade, "get_total_closed_profit", return_value=0)
    @patch.object(Trade, "get_trades_proxy", return_value=[])
    def test_confirmation_rechecks_cap_and_never_reuses_tag(self, query, pnl):
        s = self.strategy
        s.allowed = self.scan()
        params = {
            "pair": PAIR,
            "amount": 0.1,
            "rate": 100,
            "entry_tag": self.s.tag,
            "current_time": NOW,
            "side": "long",
        }
        self.assertFalse(
            s.confirm_trade_entry(
                **(params | {"current_time": NOW + timedelta(minutes=5)})
            )
        )
        self.assertTrue(s.confirm_trade_entry(**params))
        self.assertFalse(s.confirm_trade_entry(**params))
        self.assertFalse(self.journal.claim(PAIR, self.s.tag, "submitted"))
        self.assertEqual(self.read()[0]["reason"], "submitted")
        other = Signal(PAIR, "reversion", STAMP + 300, 2)
        s.allowed = self.scan([other], stamp=STAMP + 300)
        query.side_effect = [[], [trade(NOW, False)] * 4]
        self.assertFalse(
            s.confirm_trade_entry(
                **(
                    params
                    | {
                        "entry_tag": other.tag,
                        "current_time": NOW + timedelta(minutes=5),
                    }
                )
            )
        )
        self.assertEqual(self.read()[1]["reason"], "daily_limit")

    def test_exit_rule_and_original_trades(self):
        s = self.strategy
        s.dp = Mock()
        self.row["exit_breakout"] = True
        s.dp.get_analyzed_dataframe.return_value = (pd.DataFrame([self.row]), None)
        t = SimpleNamespace(enter_tag=self.s.tag, open_rate=100, open_date_utc=NOW)
        self.assertEqual(s.custom_exit(PAIR, t, NOW), "breakout_exit")
        self.assertAlmostEqual(s.custom_stoploss(PAIR, t, 100, True), 0.015)
        t.enter_tag = None
        self.assertIsNone(s.custom_exit(PAIR, t, NOW))
        self.assertAlmostEqual(s.custom_stoploss(PAIR, t, 100, True), 0.1)

    @patch("strategies.MultiSignal.datetime")
    @patch("strategies.Channel.IStrategy.analyze")
    def test_wait_for_slow_candles_then_log_signals_at_cap(self, parent, clock):
        s = self.strategy
        s.dp = Mock()
        clock.now.return_value = NOW
        s._risk = Mock(return_value=(set(), 4, 4, False))
        s.dp.orderbook.return_value = BOOK
        row = {
            "date": NOW - timedelta(minutes=5),
            **dict.fromkeys(RULES, 0),
            "trend": 1,
        }
        fresh = pd.DataFrame([row])
        s.dp.get_analyzed_dataframe.side_effect = [
            (fresh, None),
            (pd.DataFrame(), None),
            (fresh, None),
            (fresh, None),
        ]
        s.analyze([PAIR, OTHER])
        self.assertFalse(self.read())
        s.analyze([PAIR, OTHER])
        self.assertEqual(len(self.read()), 2)
        self.assertFalse(s.allowed)
        self.assertEqual({o["reason"] for o in self.read()}, {"daily_limit"})
