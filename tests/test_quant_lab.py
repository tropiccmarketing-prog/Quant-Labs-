import dataclasses
from decimal import Decimal
import json
from pathlib import Path
import tempfile
import threading
import time
import unittest
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request, urlopen

from quant_lab.config import Config
from quant_lab.db import Store,units
from quant_lab.market import Kalshi,book,iso,validate_market,quote_fill,fee_multiplier
from quant_lab.models import comparisons,features
from quant_lab.paper import enter,day_start
from quant_lab.metrics import snapshot


def contract(now,asset='BTC'):
    ticker=f'KX{asset}15M-TEST-45'
    index='BRTI' if asset=='BTC' else 'ETHUSD_RTI'
    return {'ticker':ticker,'event_ticker':f'KX{asset}15M-TEST','market_type':'binary',
            'notional_value_dollars':'1.0000','floor_strike':80000,'strike_type':'greater_or_equal',
            'status':'active','result':'','open_time':iso(now-350),'close_time':iso(now+550),
            'rules_primary':f'If the simple average of the sixty seconds of CF Benchmarks\' {index} before the close is at least the start average, then Yes.',
            'rules_secondary':'The final value is rounded to 2 decimal places.',
            'price_ranges':[{'start':'0','end':'1','step':'0.001'}]}


def series(asset='BTC'):
    return {'ticker':f'KX{asset}15M','frequency':'fifteen_min','fee_type':'quadratic',
            'fee_multiplier':1,'settlement_sources':[{'name':'CF Benchmarks'}]}


def quote(now):
    return book({'orderbook_fp':{'yes_dollars':[['.40','10']],'no_dollars':[['.55','10']]}},now,now-.1)


class PaperTests(unittest.TestCase):
    def setUp(self):
        self.temp=tempfile.TemporaryDirectory()
        self.config=Config()
        self.path=Path(self.temp.name)/'quant.sqlite3'
        self.store=Store(self.path,self.config)
        self.now=time.time()
        self.market=contract(self.now)
        self.store.market('BTC',self.market)
        self.q=quote(self.now)
        self.store.quote(self.market['ticker'],self.q)
        self.store.set('enabled',True)

    def tearDown(self):
        self.temp.cleanup()

    def enter(self,market=None,probability=.85,now=None,q=None,asset='BTC'):
        return enter(self.store,asset,market or self.market,q or self.q,probability,'1',now or self.now,now or self.now)

    def test_limits_cannot_be_disabled_or_raised(self):
        for field,value in [('mode','live'),('max_trade_risk','3'),('max_daily_loss','6'),
                            ('bankroll','101'),('max_exposure','10'),('max_trade_risk','NaN'),
                            ('minimum_edge','NaN'),('poll_seconds',float('nan'))]:
            with self.subTest(field=field),self.assertRaises((ValueError,ArithmeticError)):
                Config(**{field:value})

    def test_integer_depth_fees_and_subcent_ticks(self):
        fill=quote_fill(self.q,'yes',4,'1',self.market['price_ranges'])
        self.assertEqual(Decimal(fill['cost']),Decimal('1.80'))
        self.assertGreater(Decimal(fill['fees']),0)
        self.assertLessEqual(Decimal(fill['risk']),2)
        with self.assertRaises(ValueError):
            quote_fill(self.q,'yes',11,'1',self.market['price_ranges'])
        tiny=book({'orderbook_fp':{'yes_dollars':[['.001','1']],'no_dollars':[['.998','1']]}},self.now)
        self.assertEqual(quote_fill(tiny,'yes',1,'1',self.market['price_ranges'])['cost'],'0.002')

    def test_multilevel_fill_charges_all_levels_and_fees(self):
        q=book({'orderbook_fp':{'yes_dollars':[['.4','10']],'no_dollars':[['.55','1'],['.5','2']]}},self.now)
        fill=quote_fill(q,'yes',3,'1',self.market['price_ranges'])
        self.assertEqual(Decimal(fill['cost']),Decimal('1.45'))
        self.assertEqual(Decimal(fill['fees']),Decimal('.06'))

    def test_missing_side_and_crossed_books_rejected(self):
        for payload in ({'yes_dollars':[['.4','1']]},
                        {'yes_dollars':[['.6','1']],'no_dollars':[['.5','1']]},
                        {'yes_dollars':[['NaN','1']],'no_dollars':[['.5','1']]}):
            with self.subTest(payload=payload),self.assertRaises(ValueError):
                book({'orderbook_fp':payload},self.now)

    def test_contract_verification_for_both_assets(self):
        for asset in ('BTC','ETH'):
            validate_market(contract(self.now,asset),series(asset),asset,self.now)
        for change in ({'strike_type':'greater'},{'rules_primary':'BTC goes up'},
                       {'floor_strike':None},{'notional_value_dollars':'2.0000'},
                       {'close_time':iso(self.now-1)}):
            with self.subTest(change=change),self.assertRaises(ValueError):
                validate_market({**self.market,**change},series(),'BTC',self.now)

    def test_fee_changes_and_cleared_override(self):
        sc=[{'fee_type':'quadratic','fee_multiplier':2,'scheduled_ts':iso(self.now-10)}]
        ec=[{'fee_type_override':'quadratic','fee_multiplier_override':3,'scheduled_ts':iso(self.now-5)},
            {'fee_type_override':None,'fee_multiplier_override':None,'scheduled_ts':iso(self.now-1)}]
        self.assertEqual(fee_multiplier(series(),sc,ec,self.now),'2')
        self.assertEqual(fee_multiplier(series(),sc,ec[:1],self.now),'3')
        with self.assertRaises(ValueError):
            fee_multiplier({**series(),'fee_type':'unknown'},[],[],self.now)

    def test_entry_settlement_restart_and_duplicate_accounting(self):
        self.assertTrue(self.enter().startswith('Paper entry'))
        self.assertIn('duplicate',self.enter())
        cash=self.store.rows('SELECT SUM(delta) AS cash FROM ql_ledger')[0]['cash']
        self.assertLess(cash,100_000_000)
        reopened=Store(self.path,self.config)
        self.assertEqual(reopened.rows('SELECT SUM(delta) AS cash FROM ql_ledger')[0]['cash'],cash)
        self.store.settle(self.market['ticker'],'yes',self.now+600)
        self.store.settle(self.market['ticker'],'yes',self.now+601)
        self.assertEqual(len(self.store.rows('SELECT * FROM ql_ledger')),3)
        self.assertGreater(snapshot(self.store,self.now+600)['metrics']['realized_pnl'],0)
        with self.assertRaises(ValueError):
            self.store.settle(self.market['ticker'],'no',self.now+602)

    def test_concurrent_entries_only_debit_once(self):
        results=[]
        threads=[threading.Thread(target=lambda:results.append(self.enter())) for _ in range(4)]
        for t in threads:t.start()
        for t in threads:t.join()
        self.assertEqual(sum(r.startswith('Paper entry') for r in results),1)
        self.assertEqual(len(self.store.rows('SELECT * FROM ql_trades')),1)

    def test_stale_slow_future_and_closing_quotes_rejected(self):
        self.assertIn('stale',self.enter(now=self.now+4))
        self.assertIn('stale',self.enter(q={**self.q,'received':self.now+1}))
        self.assertIn('stale',self.enter(q={**self.q,'requested':self.now-5}))
        self.assertIn('closing',self.enter(market={**self.market,'close_time':iso(self.now+30)}))

    def test_no_positive_edge_no_fill(self):
        self.assertIn('no positive',self.enter(probability=.425))
        self.assertFalse(self.store.rows('SELECT * FROM ql_trades'))

    def test_daily_budget_reserves_open_risk_before_settlement(self):
        start=day_start(self.now,self.config.timezone)
        with self.store.tx() as db:
            db.execute('INSERT INTO ql_trades(ticker,asset,opened,side,quantity,fill,probability,state,closed,pnl) VALUES(?,?,?,?,?,?,?,?,?,?)',
                       ('old','BTC',start,'yes',1,'{}',.5,'settled',self.now,-4_000_000))
        self.assertIn('daily loss',self.enter())

    def test_per_asset_exposure_blocks_second_unsettled_market(self):
        self.enter()
        other={**self.market,'ticker':'KXBTC15M-OTHER-45'}
        self.store.market('BTC',other)
        self.assertIn('unsettled',self.enter(market=other))

    def test_pausing_retains_positions_and_settlement(self):
        self.enter()
        self.store.set('enabled',False)
        self.store.settle(self.market['ticker'],'no',self.now+600)
        self.assertLess(snapshot(self.store,self.now+600)['metrics']['realized_pnl'],0)

    def test_missing_mark_is_unknown_not_zero(self):
        self.enter()
        metrics=snapshot(self.store,self.now+10)['metrics']
        self.assertIsNone(metrics['equity'])
        self.assertIsNone(metrics['net_pnl'])
        self.assertEqual(metrics['missing_marks'],[self.market['ticker']])

    def test_training_cannot_read_future_labels(self):
        f=features(self.q,500)
        self.store.prediction(self.market['ticker'],'market-v1',.5,f,{},'',self.now)
        self.store.settle(self.market['ticker'],'yes',self.now+600)
        self.assertEqual(self.store.training('BTC',self.now+100),[])
        self.assertEqual(len(self.store.training('BTC',self.now+601)),1)

    def test_warmup_model_abstains(self):
        result=comparisons(features(self.q,500),[],100)
        self.assertIsNone(result[-1][1])
        self.assertEqual(result[1][0],'market-v1')

    def test_config_change_pauses_entries_without_resetting_bankroll(self):
        self.enter()
        reopened=Store(self.path,dataclasses.replace(self.config,minimum_edge='.04'))
        self.assertFalse(reopened.get('enabled'))
        self.assertEqual(len(reopened.rows("SELECT * FROM ql_ledger WHERE kind='initial'")),1)
        self.assertEqual(len(reopened.rows('SELECT * FROM ql_trades')),1)

    def test_exchange_adapter_cannot_reach_private_paths(self):
        client=Kalshi()
        for path in ('/portfolio/orders','/portfolio/balance','/portfolio/intra_exchange_instance_transfer',
                     'https://evil.example/markets','/markets/../../portfolio/orders'):
            with self.subTest(path=path),self.assertRaises(ValueError):
                client.get(path)

    def test_replay_uses_post_latency_depth_and_separate_account(self):
        from quant_lab.backtest import replay
        f=features(self.q,500)
        meta={'market':self.market,'multiplier':'1','config_hash':self.store.get('config_hash'),
              'fee_valid_until':self.now+550}
        self.store.prediction(self.market['ticker'],'logistic-v1',.85,f,meta,'',self.now)
        self.store.quote(self.market['ticker'],quote(self.now+1.5))
        self.store.settle(self.market['ticker'],'yes',self.now+600)
        before=self.store.rows('SELECT * FROM ql_ledger')
        report=replay(self.store)
        self.assertEqual(report['metrics']['settled_trades'],1)
        self.assertGreater(report['metrics']['realized_pnl'],0)
        self.assertIsNone(report['metrics']['max_drawdown'])
        self.assertEqual(self.store.rows('SELECT * FROM ql_ledger'),before)

    def test_replay_refuses_ohlc_or_missing_depth(self):
        from quant_lab.backtest import replay
        self.store.prediction(self.market['ticker'],'logistic-v1',.85,features(self.q,500),{},'',self.now)
        report=replay(self.store)
        self.assertEqual(report['metrics']['settled_trades'],0)
        self.assertTrue(report['skips'])

    def test_collection_worker_records_models_without_trades(self):
        from quant_lab.worker import Worker
        class Client:
            def get(_self,path,**params):
                if path=='/exchange/status':return {'exchange_active':True,'trading_active':True}
                if path.startswith('/series/KX'):return {'series':series('BTC' if 'BTC' in path else 'ETH')}
                if path.endswith('/orderbook'):return {'orderbook_fp':{'yes_dollars':[['.4','10']],'no_dollars':[['.55','10']]}}
                if path=='/series/fee_changes':return {'series_fee_change_arr':[]}
                raise ValueError(path)
            def pages(_self,path,key,**params):
                if path=='/events/fee_changes':return []
                return [contract(self.now,'BTC' if 'BTC' in params['series_ticker'] else 'ETH')]
        self.store.set('enabled',False)
        Worker(self.store,threading.Event(),Client(),research=False).tick()
        self.assertEqual(len(self.store.rows('SELECT * FROM ql_predictions')),8)
        self.assertEqual(self.store.rows('SELECT * FROM ql_trades'),[])
        self.assertEqual(self.store.get('service')['state'],'running')


if __name__=='__main__':
    unittest.main()
