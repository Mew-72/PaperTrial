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
