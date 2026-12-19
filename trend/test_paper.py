import io
import json
import os
import tempfile
import unittest
from contextlib import redirect_stdout
from decimal import Decimal
from pathlib import Path
from unittest.mock import patch

import pandas as pd
from freqtrade.configuration.environment_vars import environment_vars_to_dict

from budget import allocation
from paper import (
    check_market,
    native_env,
    rate,
    telegram_credentials,
    verify_telegram,
    wallet,
    wallet_size,
)
from strategies.Signals import QuietBreakout
from study import monthly_returns

TOKEN = "12345:" + "x" * 35
CHAT = "918273"


class PaperSetup(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name) / "trend"
        self.root.mkdir()

    def test_env_is_data_and_codespace_has_priority(self):
        marker = self.root / "should-not-exist"
        (self.root.parent / ".env").write_text(
            f"OTHER=$(touch {marker})\nTG_CHAT=123\nTG_TOKEN='{TOKEN}'\n"
        )
        (self.root / ".env").write_text("TG_TOKEN=invalid\n")
        self.assertEqual(
            telegram_credentials({"TG_CHAT": CHAT}, self.root), (TOKEN, CHAT)
        )
        self.assertFalse(marker.exists())

    def test_require_private_credentials(self):
        for value in ("", "-123", "group", "0"):
            with self.assertRaises(ValueError):
                telegram_credentials({"TG_TOKEN": TOKEN, "TG_CHAT": value}, self.root)

    def test_native_telegram_config_and_no_live_overrides(self):
        env = native_env(
            {
                "FREQTRADE__DRY_RUN": "false",
                "FREQTRADE__EXCHANGE__KEY": "unused",
                "FREQTRADE__STAKE_AMOUNT": "1000",
                "TG_TOKEN": TOKEN,
            },
            54.19,
            4,
            (TOKEN, CHAT),
        )
        with patch.dict(os.environ, env, clear=True):
            config = environment_vars_to_dict()
        self.assertIs(config["dry_run"], True)
        self.assertNotIn("exchange", config)
        self.assertEqual(config["stake_amount"], 13.41)
        self.assertEqual(config["max_open_trades"], 4)
        tg = config["telegram"]
        self.assertIs(tg["enabled"], True)
        self.assertEqual(tg["token"], TOKEN)
        self.assertEqual(tg["chat_id"], CHAT)
        self.assertEqual(tg["authorized_users"], [CHAT])
        self.assertEqual(
            tg["notification_settings"], {"entry_fill": "on", "exit_fill": "on"}
        )
        self.assertIn("/monthly", tg["keyboard"][1])
        self.assertNotIn(TOKEN, str(native_env(env, 54.19, 4, None)))

    @patch("paper.urlopen")
    def test_check_reads_only_bot_webhook_and_chat(self, request):
        def reply(payload):
            return io.BytesIO(json.dumps({"ok": True, "result": payload}).encode())

        def responses(webhook="", kind="private"):
            return [
                reply({"is_bot": True}),
                reply({"url": webhook}),
                reply({"id": int(CHAT), "type": kind}),
            ]

        request.side_effect = responses()
        verify_telegram(TOKEN, CHAT)
        self.assertEqual(
            [c.args[0].split("/")[-1] for c in request.call_args_list],
            ["getMe", "getWebhookInfo", "getChat"],
        )
        request.side_effect = responses(webhook="active")
        with self.assertRaisesRegex(ValueError, "webhook"):
            verify_telegram(TOKEN, CHAT)
        request.side_effect = responses(kind="group")
        with self.assertRaisesRegex(ValueError, "private"):
            verify_telegram(TOKEN, CHAT)
        request.side_effect = OSError(TOKEN)
        with self.assertRaises(ValueError) as err:
            verify_telegram(TOKEN, CHAT)
        self.assertNotIn(TOKEN, str(err.exception))

    @patch("paper.rate", return_value=("92.26", "test", 123))
    def test_persist_budget_only_on_launch(self, fetch):
        with redirect_stdout(io.StringIO()):
            wallet(self.root, 1, True)
            self.assertFalse((self.root / "wallet.json").exists())
            self.assertEqual(wallet(self.root, None, False), (Decimal("54.19"), 4))
            fetch.reset_mock()
            self.assertEqual(wallet(self.root, None, False), (Decimal("54.19"), 4))
            fetch.assert_not_called()
            with self.assertRaises(ValueError):
                wallet(self.root, 1, False)

    def test_wallet_and_entry_costs_fit(self):
        for quote in ("92.26", "99.17", "87.83"):
            amount = wallet_size(quote)
            self.assertLessEqual(amount * Decimal(quote), 5000)
            for slots in (1, 4):
                stake = Decimal(allocation(amount, slots)["FREQTRADE__STAKE_AMOUNT"])
                self.assertLessEqual(stake * slots * Decimal("1.0065"), amount)
        with self.assertRaises(ValueError):
            allocation(54.19, 2)
        with self.assertRaises(ValueError):
            allocation(10, 4)

    @patch("paper.time.time", return_value=10000)
    @patch("paper.public_json")
    def test_refuse_stale_data(self, get, clock):
        get.side_effect = [
            {"tether": {"last_updated_at": 1000, "inr": 90}},
            {"usdtinr": {"at": 1000, "sell": 99}},
            {"lastPrice": "40000", "closeTime": 1000},
        ]
        with self.assertRaises(ValueError):
            rate()
        with self.assertRaises(ValueError):
            check_market(["BTC/USDT"])


class SignalsAndAccounting(unittest.TestCase):
    def test_prior_volatility_and_no_lookahead(self):
        strategy = QuietBreakout({"dry_run": True})
        prices = [90, 110] * 40 + [111] * 20 + [120]

        def signals(values):
            bars = pd.DataFrame({"close": values, "volume": 1})
            bars = strategy.populate_indicators(bars, {})
            bars = strategy.populate_entry_trend(bars, {})
            return strategy.populate_exit_trend(bars, {})

        before = signals(prices)
        after = signals(prices + [80, 200])
        self.assertEqual(before.enter_long.iloc[-1], 1)
        self.assertEqual(after.exit_long.iloc[-2], 1)
        pd.testing.assert_frame_equal(before, after.iloc[: len(before)])

    @patch("strategies.Channel.Trade.get_total_closed_profit", return_value=0)
    def test_cap_and_five_percent_freeze(self, closed):
        strategy = QuietBreakout(
            {"dry_run": True, "dry_run_wallet": 54.19, "stake_amount": 13.41}
        )
        self.assertFalse(strategy.confirm_trade_entry("BTC/USDT", amount=1, rate=14))
        self.assertTrue(strategy.confirm_trade_entry("BTC/USDT", amount=1, rate=13.41))
        closed.return_value = -2.71
        self.assertFalse(strategy.confirm_trade_entry("BTC/USDT", amount=1, rate=13.41))

    def test_returns_include_flat_months_and_first_month(self):
        dates = pd.date_range("2025-01-01", "2025-03-31", freq="D", tz="UTC")
        equity = pd.Series(105.0, index=dates)
        equity.iloc[-1] = 94.5
        self.assertEqual(monthly_returns(equity, 100).round(4).tolist(), [5, 0, -10])
