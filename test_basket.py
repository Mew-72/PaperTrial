import unittest
from unittest.mock import patch
import basket


@patch.object(basket, "FEE", .006)
class Basket(unittest.TestCase):
    def setUp(self):
        self.s = basket.fresh()

    def step(self, pair, t=121, bid=99.99, volume=10, age=0):
        return basket.process(self.s, pair, (t,bid,bid+.01,volume,10),
                              {pair:(60,True,120)}, t+age)

    def test_shared(self):
        for pair in basket.PAIRS:
            self.step(pair)
        self.assertEqual(self.s["cash"],1000)
        self.assertEqual(len(self.s["positions"]),4)
        self.step("BTC-USD",122,103)
        self.assertAlmostEqual(self.s["cash"],1000+1000*1.03*.994/1.006)

    def test_stop(self):
        self.step("BTC-USD")
        self.step("BTC-USD",122,98,.00001)
        self.assertEqual(self.s["positions"]["BTC-USD"]["exit"],"stop")
        self.assertIn("stop",self.step("BTC-USD",123,100)[0])
        self.assertFalse(self.s["positions"])

    def test_stale_and_delay(self):
        self.step("BTC-USD",121,age=5)
        self.step("BTC-USD",120)
        self.assertEqual(self.s["cash"],5000)
        self.step("BTC-USD")
        self.assertEqual(self.s["cash"],4000)

    def test_pause(self):
        self.step("BTC-USD")
        self.s["paused"] = True
        self.step("ETH-USD")
        self.step("BTC-USD",122,98)
        self.assertFalse(self.s["positions"])
        self.assertFalse(self.s["pending"])

    @patch("bot.CHAT","123")
    def test_private(self):
        import control, time
        def call(chat,cmd):
            update = dict(message=dict(chat=chat,text=cmd,date=time.time()))
            return control.command(update,self.s,{}, {},lambda:"")
        self.assertIsNone(call(dict(id=123,type="group"),"/pause"))
        self.assertIsNone(call(dict(id=999,type="private"),"/pause"))
        self.assertFalse(self.s.get("paused"))
        chat = dict(id=123,type="private")
        call(chat,"/pause")
        self.assertIn("paused",call(chat,"/status"))
        call(chat,"/resume")
        self.assertFalse(self.s["paused"])

    def test_missing_duplicate_and_unfinished_candles(self):
        rows = [[i*60, 0, 0, 0, 100] for i in range(22)]
        rows[-1][4] = 101
        self.assertFalse(basket.breakout(rows, 1200))
        self.assertTrue(basket.breakout(rows, 1260))
        with self.assertRaisesRegex(ValueError, "Duplicate"):
            basket.breakout(rows + [rows[2]], 1200)
        with self.assertRaisesRegex(ValueError, "Missing candle"):
            basket.breakout(rows[1:], 1200)

    def test_feed_check_requires_recent_data_for_all_markets(self):
        signals = dict.fromkeys(basket.PAIRS, (120, True, 180))
        last = dict.fromkeys(basket.PAIRS, 180)
        self.assertFalse(basket.missing_feeds(last, signals, 181))
        signals["BTC-USD"] = (60, True, 120)
        last["DOGE-USD"] = 100
        self.assertEqual(basket.missing_feeds(last, signals, 181), ["BTC-USD", "DOGE-USD"])
