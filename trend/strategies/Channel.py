"""Daily long-only paper experiment and its passive control."""

import logging
from typing import ClassVar

from freqtrade.persistence import Trade
from freqtrade.strategy import IStrategy


class PaperOnly:
    def bot_start(self, **kwargs):
        if self.config.get("dry_run") is not True:
            raise ValueError("PaperTrial requires dry_run")


class Channel(PaperOnly, IStrategy):
    ignore_buying_expired_candle_after = 300
    timeframe = "1d"
    startup_candle_count = 100
    minimal_roi: ClassVar[dict] = {}
    stoploss = -0.15
    order_types: ClassVar[dict] = {
        "entry": "market",
        "exit": "market",
        "stoploss": "market",
        "stoploss_on_exchange": False,
    }

    def populate_indicators(self, dataframe, metadata):
        close = dataframe["close"]
        dataframe["ceiling"] = close.shift().rolling(55).max()
        dataframe["floor"] = close.shift().rolling(20).min()
        dataframe["trend"] = close.rolling(100).mean()
        return dataframe

    def populate_entry_trend(self, dataframe, metadata):
        dataframe["enter_long"] = (
            (dataframe["close"] > dataframe["ceiling"])
            & (dataframe["close"] > dataframe["trend"])
            & (dataframe["volume"] > 0)
        ).astype(int)
        return dataframe

    def populate_exit_trend(self, dataframe, metadata):
        dataframe["exit_long"] = (dataframe["close"] < dataframe["floor"]).astype(int)
        return dataframe

    def confirm_trade_entry(self, pair, **kwargs):
        # Match the basket worker's 250-point realized loss entry freeze.
        # Freqtrade otherwise approves entry if this callback raises.
        try:
            if "amount" in kwargs:
                # Freqtrade may otherwise round a small order up to an exchange minimum.
                cost = kwargs["amount"] * kwargs["rate"]
                limit = float(self.config["stake_amount"])
                if not 0 < cost <= limit + 1e-8:
                    return False
            return (
                Trade.get_total_closed_profit() > -0.05 * self.config["dry_run_wallet"]
            )
        except Exception:
            logging.getLogger(__name__).exception(
                "Cannot check realized loss, skipping entry"
            )
            return False


class Hold(PaperOnly, IStrategy):
    timeframe = "1d"
    startup_candle_count = 100
    minimal_roi: ClassVar[dict] = {}
    stoploss = -0.999
    order_types = Channel.order_types.copy()

    def populate_indicators(self, dataframe, metadata):
        return dataframe

    def populate_entry_trend(self, dataframe, metadata):
        dataframe["enter_long"] = 1
        return dataframe

    def populate_exit_trend(self, dataframe, metadata):
        dataframe["exit_long"] = 0
        return dataframe


class SmallChannel(Channel):
    # Four stops at 10% plus modeled costs risk about 2.70 USDT before gaps.
    stoploss = -0.10

    def custom_stake_amount(
        self,
        pair,
        current_time,
        current_rate,
        proposed_stake,
        min_stake,
        max_stake,
        leverage,
        entry_tag,
        side,
        **kwargs,
    ):
        if (min_stake or 0) > 6 or max_stake < 6:
            return 0.0
        return 6.0
