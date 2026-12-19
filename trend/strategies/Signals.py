"""Spot paper candidates. Signals are computed only from completed bars."""

if __package__:
    from .Channel import Channel
else:  # Freqtrade loads individual strategy files as top-level modules.
    from Channel import Channel


class BandTrend(Channel):
    """A buffer around a moving average reduces turnover in sideways markets."""

    stoploss = -0.10

    def populate_indicators(self, dataframe, metadata):
        close = dataframe["close"]
        mean = close.rolling(50).mean()
        dataframe["ceiling"] = mean * 1.03
        dataframe["floor"] = mean * 0.97
        dataframe["trend"] = close.rolling(100).mean()
        return dataframe


class SlowCross(Channel):
    stoploss = -0.10

    def populate_indicators(self, dataframe, metadata):
        close = dataframe["close"]
        dataframe["fast"] = close.rolling(20).mean()
        dataframe["slow"] = close.rolling(90).mean()
        return dataframe

    def populate_entry_trend(self, dataframe, metadata):
        bullish = dataframe["fast"] > dataframe["slow"]
        dataframe["enter_long"] = (bullish & (dataframe["volume"] > 0)).astype(int)
        return dataframe

    def populate_exit_trend(self, dataframe, metadata):
        dataframe["exit_long"] = (dataframe["fast"] < dataframe["slow"]).astype(int)
        return dataframe


class DualMomentum(Channel):
    """Require positive 60-day momentum at least as strong as BTC in an uptrend."""

    stoploss = -0.10

    def populate_indicators(self, dataframe, metadata):
        btc = self.dp.get_pair_dataframe(pair="BTC/USDT", timeframe=self.timeframe)
        benchmark = dataframe["date"].map(btc.set_index("date")["close"])
        market_up = benchmark > benchmark.rolling(100).mean()
        close = dataframe["close"]
        momentum = close / close.shift(60) - 1
        dataframe["eligible"] = (
            market_up
            & (momentum > 0)
            & (momentum >= benchmark / benchmark.shift(60) - 1)
        )
        dataframe["floor"] = close.rolling(50).mean()
        return dataframe

    def populate_entry_trend(self, dataframe, metadata):
        dataframe["enter_long"] = (
            dataframe["eligible"]
            & (dataframe["close"] > dataframe["floor"])
            & (dataframe["volume"] > 0)
        ).astype(int)
        return dataframe


class Dip(Channel):
    """Buy a pullback recovery in an uptrend, sell on a return to the mean."""

    stoploss = -0.08

    def populate_indicators(self, dataframe, metadata):
        close = dataframe["close"]
        mean = close.rolling(20).mean()
        lower = mean - 2 * close.rolling(20).std()
        dataframe["recovery"] = (close.shift() < lower.shift()) & (close >= lower)
        dataframe["mean"] = mean
        dataframe["trend"] = close.rolling(100).mean()
        return dataframe

    def populate_entry_trend(self, dataframe, metadata):
        dataframe["enter_long"] = (
            dataframe["recovery"]
            & (dataframe["close"] > dataframe["trend"])
            & (dataframe["volume"] > 0)
        ).astype(int)
        return dataframe

    def populate_exit_trend(self, dataframe, metadata):
        close = dataframe["close"]
        dataframe["exit_long"] = (
            (close >= dataframe["mean"]) | (close < dataframe["trend"])
        ).astype(int)
        return dataframe


class FastDip(Dip):
    timeframe = "4h"


class FastChannel(Channel):
    timeframe = "4h"
    stoploss = -0.08


class QuietBreakout(Channel):
    """Trade new highs only when recent volatility has contracted."""

    stoploss = -0.10

    def populate_indicators(self, dataframe, metadata):
        close = dataframe["close"]
        returns = close.pct_change(fill_method=None)
        quiet = returns.rolling(14).std().shift() < returns.rolling(60).std().shift()
        dataframe["ceiling"] = close.shift().rolling(20).max().where(quiet)
        dataframe["floor"] = close.shift().rolling(10).min()
        dataframe["trend"] = close.rolling(100).mean()
        return dataframe
