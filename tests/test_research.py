from datetime import datetime
from zoneinfo import ZoneInfo
import json
import threading
import unittest
import test_quant_lab as fixtures
from quant_lab import research as lab
from quant_lab.market import book,iso
from quant_lab.paper import enter


def candles(start,n,price=100):
 return [{'at':start+i*60,'open':price,'high':price+1,'low':price-1,'close':price,'volume':10} for i in range(n)]


class SignalTests(unittest.TestCase):
 def test_sweep_and_fvg_uses_completed_consecutive_bars(self):
  c=candles(1800000000,23)
  c[-3].update(low=98,high=102,close=100)
  c[-2].update(open=101,low=100,high=104,close=103)
  c[-1].update(open=104,low=103,high=105,close=104)
  self.assertEqual(lab.sweep_signal(c)[0],'yes')
  c[-2]['at']+=1
  self.assertIsNone(lab.sweep_signal(c)[0])
  self.assertIsNone(lab.sweep_signal(c[:10])[0])

 def test_orb_requires_complete_opening_and_completed_breakout(self):
  start=datetime(2026,12,7,9,30,tzinfo=ZoneInfo('America/New_York')).timestamp()
  c=candles(start,15)
  c+=candles(start+900,5,103)
  c+=[{'at':start+1200,'open':102,'high':104,'low':101,'close':103,'volume':10}]
  self.assertEqual(lab.orb_signal(c,start+1265)[0],'yes')
  self.assertIsNone(lab.orb_signal(c[1:],start+1265)[0])
  self.assertIsNone(lab.orb_signal(c,start+100)[0])

 def test_candle_validation_rejects_unfinished_stale_duplicate_and_nan(self):
  now=1800000160
  rows=[[1800000000,99,101,100,100,10],[1800000060,99,101,100,100,10],[1800000120,99,101,100,100,10]]
  result=lab.validate_candles(rows,now)
  self.assertEqual(len(result),2)
  for bad in (rows+rows,[[1800000060,99,101,100,float('nan'),10]],[[1799990000,99,101,100,100,10]]):
   with self.assertRaises(ValueError):lab.validate_candles(bad,now)

 def test_final_minute_never_uses_spot_proxy_as_benchmark(self):
  q=book({'orderbook_fp':{'yes_dollars':[['.4','10']],'no_dollars':[['.5','10']]}},100)
  side,reason=lab.direction('final-minute-v1',candles(0,30),q,{'close_time':iso(150)},100)
  self.assertIsNone(side);self.assertIn('CF Benchmarks',reason)

 def test_wilson_does_not_treat_win_streak_as_certainty(self):
  lo,hi=lab.wilson(20,20)
  self.assertLess(lo,.9);self.assertLess(hi,1.000001)
  self.assertIsNone(lab.wilson(0,0))


class ResearchTests(unittest.TestCase):
 setUp=fixtures.PaperTests.setUp
 tearDown=fixtures.PaperTests.tearDown
 def prepare(self):
  lab.init(self.store);self.store.set('research_enabled',True)
  self.q=book({'orderbook_fp':{'yes_dollars':[['.10','10']],'no_dollars':[['.85','10']]}},self.now,self.now-.1)
  ctx=lab.context([],self.q,self.market,self.now-2)
  lab.record(self.store,'sweep-fvg-v1',self.market,'BTC','yes','test signal',ctx,self.now-2)
 def fill(self):lab.fill_pending(self.store,'BTC',self.market,self.q,'1',self.now)

 def test_research_account_is_separate_and_duplicate_safe(self):
  self.prepare();before=self.store.rows('SELECT SUM(delta) AS cash FROM ql_ledger')[0]['cash']
  self.fill();self.fill()
  self.assertEqual(len(self.store.rows('SELECT * FROM ql_research_trades')),1)
  self.assertEqual(self.store.rows('SELECT SUM(delta) AS cash FROM ql_ledger')[0]['cash'],before)
  trade=self.store.rows('SELECT * FROM ql_research_trades')[0]
  fill=json.loads(trade['fill'])
  self.assertIsNone(fill['probability']);self.assertIsNone(fill['ev']);self.assertGreater(float(fill['fees']),0)
  self.assertEqual(trade['quantity'],1)

 def test_pause_missing_depth_and_expired_signal_block_entries(self):
  self.prepare();self.store.set('research_enabled',False);self.fill()
  self.assertEqual(self.store.rows('SELECT * FROM ql_research_trades'),[])
  self.store.set('research_enabled',True)
  lab.fill_pending(self.store,'BTC',self.market,{**self.q,'received':self.now-10},'1',self.now)
  self.assertEqual(self.store.rows('SELECT * FROM ql_research_trades'),[])

 def test_old_input_quote_cannot_fill_after_decision(self):
  self.prepare()
  lab.fill_pending(self.store,'BTC',self.market,{**self.q,'received':self.now-1.5},'1',self.now)
  self.assertEqual(self.store.rows('SELECT * FROM ql_research_trades'),[])

 def test_settlement_is_idempotent_and_net_of_fees(self):
  self.prepare();self.fill();self.store.settle(self.market['ticker'],'yes',self.now+600)
  lab.settle(self.store,self.now+600);lab.settle(self.store,self.now+601)
  t=self.store.rows('SELECT * FROM ql_research_trades')[0]
  self.assertEqual(t['state'],'settled');self.assertLess(t['pnl'],1000000)
  self.assertEqual(len(self.store.rows('SELECT * FROM ql_research_ledger')),3)
  report=lab.report(self.store,self.now+601)
  self.assertIsNone(report['winner'])
  self.assertEqual(report['strategies'][0]['settled'],1)
  self.assertEqual(report['strategies'][0]['evidence'],'Insufficient evidence')
  self.assertIsNone(report['strategies'][0]['exploratory_mean_bounds'])

 def test_research_respects_existing_primary_exposure(self):
  self.prepare()
  with self.store.tx() as db:
   db.execute("INSERT INTO ql_trades(ticker,asset,opened,side,quantity,fill,probability) VALUES(?,?,?,?,?,?,?)",('primary','ETH',self.now,'yes',1,json.dumps({'risk':'3.99'}),.5))
  self.fill()
  self.assertEqual(self.store.rows('SELECT * FROM ql_research_trades'),[])
  self.assertIn('exposure',self.store.rows('SELECT reason FROM ql_research_signals')[0]['reason'])

 def test_combined_daily_loss_budget_is_enforced(self):
  self.prepare()
  with self.store.tx() as db:
   db.execute("INSERT INTO ql_trades(ticker,asset,opened,side,quantity,fill,probability,state,closed,pnl) VALUES(?,?,?,?,?,?,?,?,?,?)",('loss','ETH',self.now,'yes',1,'{}',.5,'settled',self.now,-4990000))
  self.fill()
  self.assertEqual(self.store.rows('SELECT * FROM ql_research_trades'),[])

 def test_supervisor_no_inference_or_fake_results(self):
  class Feed:
   def candles(self,*args):raise ValueError('offline')
  supervisor=lab.Supervisor(self.store,Feed())
  self.assertEqual(supervisor.candles('BTC',self.now),[])
  report=lab.report(self.store,self.now)
  self.assertEqual(report['cash'],100)
  self.assertIsNone(report['winner'])
  self.assertTrue(all(s['settled']==0 for s in report['strategies']))

 def test_concurrent_research_fill_is_at_most_once(self):
  self.prepare()
  threads=[threading.Thread(target=self.fill) for _ in range(3)]
  for t in threads:t.start()
  for t in threads:t.join()
  self.assertEqual(len(self.store.rows('SELECT * FROM ql_research_trades')),1)

 def test_primary_entries_share_research_risk_and_loss_caps(self):
  self.prepare()
  with self.store.tx() as db:
   db.execute("INSERT INTO ql_research_trades(strategy,ticker,asset,opened,side,quantity,fill) VALUES(?,?,?,?,?,?,?)",('test','other','ETH',self.now,'yes',1,json.dumps({'risk':'3.99'})))
  reason=enter(self.store,'BTC',self.market,self.q,.85,'1',self.now,self.now)
  self.assertIn('exposure',reason)
  with self.store.tx() as db:
   db.execute("UPDATE ql_research_trades SET state='settled',closed=?,pnl=-4990000",(self.now,))
  reason=enter(self.store,'BTC',self.market,self.q,.85,'1',self.now,self.now)
  self.assertIn('daily loss',reason)
  from quant_lab.metrics import snapshot
  self.assertAlmostEqual(snapshot(self.store,self.now)['metrics']['daily_remaining'],.01)

 def test_implementation_change_pauses_without_resetting_cash(self):
  self.prepare();self.fill()
  cash=self.store.rows('SELECT SUM(delta) AS cash FROM ql_research_ledger')[0]['cash']
  self.store.set('research_policy','old-version')
  lab.init(self.store)
  self.assertFalse(self.store.get('research_enabled'))
  self.assertEqual(self.store.rows('SELECT SUM(delta) AS cash FROM ql_research_ledger')[0]['cash'],cash)
  self.assertEqual(len(self.store.rows('SELECT * FROM ql_research_trades')),1)

 def test_missing_marks_are_unknown_and_history_has_economics(self):
  self.prepare();self.fill()
  result=lab.report(self.store,self.now+5)
  self.assertIsNone(result['equity'])
  self.assertIsNone(result['net_pnl'])
  self.assertEqual(len(result['history']),1)
  self.assertGreater(float(result['history'][0]['fill']['fees']),0)

 def test_supervisor_blocks_pending_fills_on_missing_feed_or_expired_fees(self):
  from unittest.mock import patch
  self.prepare()
  class Feed:
   def candles(inner,*args):return []
  supervisor=lab.Supervisor(self.store,Feed())
  with patch('quant_lab.research.time.time',return_value=self.now):
   supervisor.observe('BTC',self.market,self.q,'1',self.now,self.now+30,self.now)
   self.assertEqual(self.store.rows('SELECT * FROM ql_research_trades'),[])
   bars=candles(int(self.now//60)*60-23*60,23)
   with patch.object(supervisor,'candles',return_value=bars):
    supervisor.observe('BTC',self.market,self.q,'1',self.now,self.now-1,self.now)
    self.assertEqual(self.store.rows('SELECT * FROM ql_research_trades'),[])
    supervisor.observe('BTC',self.market,self.q,'1',self.now,self.now+30,self.now)
    self.assertEqual(len(self.store.rows('SELECT * FROM ql_research_trades')),1)
