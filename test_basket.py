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
