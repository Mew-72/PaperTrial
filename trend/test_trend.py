import unittest
from unittest.mock import patch

import pandas as pd

from evaluate import metrics
from history import validate
from strategies.Channel import Channel, Hold, SmallChannel, Trade


class ChannelTest(unittest.TestCase):
    def setUp(self):
        self.strategy = Channel({"dry_run": True, "dry_run_wallet": 60})

    def signals(self, closes):
        bars = pd.DataFrame({"close": closes, "volume": 1})
        indicators = self.strategy.populate_indicators(bars, {})
        entries = self.strategy.populate_entry_trend(indicators, {})
        return self.strategy.populate_exit_trend(entries, {})

    def test_prior_range_and_trend(self):
        self.assertEqual(self.signals([100] * 100 + [101]).enter_long.iloc[-1], 1)
        self.assertEqual(self.signals([100] * 101).enter_long.iloc[-1], 0)
        self.assertEqual(
            self.signals([200] * 45 + [100] * 55 + [101]).enter_long.iloc[-1], 0
        )
        self.assertEqual(self.signals([100] * 100 + [99]).exit_long.iloc[-1], 1)
        self.assertEqual(self.signals([100] * 101).exit_long.iloc[-1], 0)

    def test_no_future_data(self):
        prices = [100] * 100 + [101, 102, 98]
        prefix = self.signals(prices)
        full = self.signals(prices + [200, 1])
        pd.testing.assert_frame_equal(prefix, full.iloc[: len(prices)])

    def test_small_stake_respects_market_limits(self):
        strategy = SmallChannel({"dry_run": True})

        def stake(minimum, maximum):
            return strategy.custom_stake_amount(
                "BTC/USDT", None, 100, 12, minimum, maximum, 1, None, "long"
            )

        self.assertEqual(stake(None, 60), 6)
        self.assertEqual(stake(6, 6), 6)
        self.assertEqual(stake(6.1, 60), 0)
        self.assertEqual(stake(5, 5.9), 0)

    def test_live_rejected(self):
        for strategy in Channel, SmallChannel, Hold:
            with self.assertRaises(ValueError):
                strategy({"dry_run": False}).bot_start()
            strategy({"dry_run": True}).bot_start()

    @patch.object(Trade, "get_total_closed_profit")
    def test_freeze(self, pnl):
        pnl.return_value = -2.99
        self.assertTrue(self.strategy.confirm_trade_entry("BTC/USDT"))
        pnl.return_value = -3
        self.assertFalse(self.strategy.confirm_trade_entry("BTC/USDT"))
        pnl.side_effect = RuntimeError("unavailable")
        with self.assertLogs(level="ERROR"):
            self.assertFalse(self.strategy.confirm_trade_entry("BTC/USDT"))

    def test_missing_or_invalid_bars_rejected(self):
        days = pd.date_range("2024-01-01", periods=2, tz="UTC")
        bars = pd.DataFrame(
            {"date": days, "open": 10, "close": 10, "high": 11, "low": 9, "volume": 1}
        )
        validate(bars, days, "BTC")
        for invalid in [
            bars.iloc[:1],
            bars.assign(high=9),
            bars.assign(volume=float("inf")),
            bars.assign(date=days[0]),
            bars.assign(close=float("nan")),
        ]:
            with self.assertRaises(ValueError):
                validate(invalid, days, "BTC")

    def test_drawdown_includes_open_position_and_fees(self):
        dates = pd.date_range("2024-01-01", periods=3, tz="UTC")
        prices = {"BTC/USDT": pd.Series([10, 5, 10], index=dates)}
        trade = {
            "pair": "BTC/USDT",
            "amount": 1,
            "open_rate": 10,
            "profit_abs": -0.2,
            "open_date": dates[0],
            "close_date": dates[-1],
            "fee_open": 0.01,
            "fee_close": 0.01,
        }
        result = {
            "backtest_start": "2024-01-01",
            "backtest_end": "2024-01-03",
            "starting_balance": 100,
            "final_balance": 99.8,
            "trades": [trade],
        }
        stats = metrics(result, prices, "20240101-20240103", 0.01)
        self.assertAlmostEqual(stats["drawdown_pct"], 5.15)
        self.assertAlmostEqual(stats["net_pct"], -0.2)
        with self.assertRaises(ValueError):
            metrics(result, prices, "20240101-20240104", 0.01)
