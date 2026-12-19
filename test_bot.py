import unittest, time
from unittest.mock import patch
import bot

class Safety(unittest.TestCase):
    def test_stale(self):
        with patch.object(bot,'fetch',return_value=dict(time='2020-01-01T00:00:00Z',bids=[[1,1]],asks=[[2,1]])):
            self.assertRaises(ValueError,bot.quote)
    def test_cost(self):
        self.assertAlmostEqual(bot.pnl(dict(stake=1000,fee=.01,price=1),1),-20/1.01)
    def test_shadow(self):
        now=time.time()
        s=dict(last=0,start=now,day='',positions={},pending={},bots={'A':0},bar=1e10,pause=False,n=0,shadow=0)
        key='REJECT A'
        s['pending'][key]=dict(t=now,stake=1000,reject=True,why='unit test')
        def step(t,size):
            with patch.object(bot,'quote',return_value=(t,100,100.01,1,size)):
                bot.tick(None,s,lambda *args:None)
        step(now-1,1)
        self.assertFalse(s['positions'])
        step(now-.1,1)
        s['pending'][key]['t']-=5
        step(now,.00001)
        self.assertFalse(s['positions'])
        step(now+.1,1)
        self.assertEqual(s['positions'][key]['price'],100.01)
        s['positions'][key]['t']-=3601
        step(now+.2,1)
        self.assertEqual(s['n'],1)
        self.assertEqual(s['bots']['A'],0)
        self.assertLess(s['shadow'],0)

class NSETests(unittest.TestCase):
    def test_book(self):
        import upstox, os
        key = 'NSE_EQ|INE848E01016'
        q = dict(instrument_token=key,timestamp='100000',depth=dict(
            buy=[dict(price=100,quantity=10)],sell=[dict(price=100.05,quantity=5)]))
        with patch.dict(os.environ,UPSTOX_TOKEN='test',UPSTOX_INSTRUMENT=key), patch.object(upstox,'get',return_value={'a':q}), patch.object(time,'time',return_value=101):
            self.assertEqual(upstox.book(),(100,100,100.05,10,5))
            q['timestamp']='1000'
            self.assertRaises(ValueError,upstox.book)

    def test_closed(self):
        import upstox
        with patch.object(upstox,'get',return_value={'status':'CLOSED'}):
            self.assertFalse(upstox.active())
