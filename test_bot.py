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


class WorkerRegression(unittest.TestCase):
    def setUp(self):
        self.now = time.time()
        self.state = dict(
            last=0, start=self.now, day='', positions={}, pending={},
            bots={'Momentum': 0, 'Hold': 0}, bar=10**10, pause=False,
            n=0, shadow=0, why={},
        )

    def step(self, bid, ask, bids, asks, delay=0):
        book = (self.now + delay, bid, ask, bids, asks)
        with patch.object(bot, 'quote', return_value=book):
            bot.tick(None, self.state, lambda *args: None)

    def test_old_command_cannot_resume(self):
        self.state['pause'] = True
        bot.entry_command(self.state, dict(text='/resume', date=self.now-121))
        self.assertTrue(self.state['pause'])
        bot.entry_command(self.state, dict(text='/resume', date=self.now))
        self.assertFalse(self.state['pause'])

    def test_bad_prices_and_sizes(self):
        self.assertFalse(bot.valid_book(100, 101, 1, float('nan')))
        self.assertFalse(bot.valid_book(100, float('inf'), 1, 1))
        self.assertFalse(bot.valid_closes([100, 0, 101]))
        self.assertFalse(bot.valid_closes([100, float('nan')]))
        self.assertRaises(ValueError, bot.upstox.timestamp, '2026-12-01T12:00:00')

    @patch.object(bot, 'NSE', True)
    @patch.object(bot, 'FEE', 0.0015)
    def test_unfilled_stock_order_keeps_budget(self):
        self.state['pending']['Momentum'] = dict(
            t=self.now-1, stake=1000, reject=False, why='test'
        )
        self.step(300, 300.01, 10, 1)
        self.assertEqual(self.state['pending']['Momentum']['stake'], 1000)
        self.step(310, 310.01, 10, 3, 0.1)
        self.assertEqual(self.state['positions']['Momentum']['qty'], 3)

    def test_stop_survives_insufficient_depth(self):
        self.state['positions']['Momentum'] = dict(
            t=self.now-20, stake=1000, qty=1, price=100, fee=0, reject=False, why='test'
        )
        self.step(98, 98.01, 0.1, 1)
        self.assertEqual(self.state['positions']['Momentum']['exit'], 'stop')
        self.step(100, 100.01, 1, 1, 0.1)
        self.assertFalse(self.state['positions'])

    def test_paid_round_reserved_before_interruption(self):
        import json
        import os
        import sqlite3
        from contextlib import closing

        self.state['bar'] = 0
        with (
            closing(sqlite3.connect(':memory:')) as db,
            patch.dict(os.environ, OPENAI_API_KEY='fixture'),
            patch.object(bot, 'quote', return_value=(self.now, 100, 100.01, 1, 1)),
            patch.object(bot, 'candles', return_value=(1234, [100]*30 + [101])),
            patch.object(bot, 'filters', side_effect=KeyboardInterrupt),
        ):
            db.execute('CREATE TABLE state(id INTEGER PRIMARY KEY, data TEXT)')
            with self.assertRaises(KeyboardInterrupt):
                bot.tick(db, self.state, lambda *args: None)
            db.rollback()
            saved = json.loads(db.execute('SELECT data FROM state').fetchone()[0])
            self.assertEqual(saved['calls'], 1)
