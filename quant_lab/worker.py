"""One collector/paper worker per independent service, guarded by a file lock."""
import hashlib
import json
import time
from .db import dumps
from .market import Kalshi, SERIES, book, fee_multiplier, iso, timestamp, validate_market
from .models import comparisons, features, ai_predictions
from .paper import enter


class Worker:
    def __init__(self, store, stop, client=None, research=True):
        self.store,self.stop,self.client=store,stop,client or Kalshi()
        self.active={}
        self.discovery_at=0
        self.exchange_at=0
        self.cleanup_at=0
        self.equity_at=0
        self.assets={}
        from .research import Supervisor
        self.research=Supervisor(store) if research else None
        self.research_fees={}

    def quote(self, ticker):
        requested=time.time()
        data=self.client.get('/markets/'+ticker+'/orderbook',depth=20)
        q=book(data,time.time(),requested)
        self.store.quote(ticker,q)
        return q

    def settle_pending(self, now):
        pending=self.store.rows('SELECT ticker FROM ql_markets WHERE result IS NULL AND close_ts<=? '
                                'ORDER BY close_ts LIMIT 100',(now,))
        for row in pending:
            try:
                market=self.client.get('/markets/'+row['ticker'])['market']
            except Exception:
                market=self.client.get('/historical/markets/'+row['ticker'])['market']
            if market.get('ticker') != row['ticker']:
                raise ValueError('Settlement ticker mismatch')
            if market.get('status') in ('finalized','settled') and market.get('result') in ('yes','no'):
                self.store.settle(row['ticker'],market['result'],time.time())

    def discover(self, now):
        for asset, ticker in SERIES.items():
            try:
                series=self.client.get('/series/'+ticker)['series']
                markets=self.client.pages('/markets','markets',series_ticker=ticker,status='open',limit=100)
                valid=[]
                errors=[]
                for market in markets:
                    try:
                        closed=validate_market(market,series,asset,time.time())
                        valid.append((closed,market))
                    except ValueError as error:
                        errors.append(str(error))
                if not valid:
                    raise ValueError(errors[0] if errors else 'No open market')
                valid.sort(key=lambda r:r[0])
                if len(valid)>1:
                    raise ValueError('Ambiguous overlapping active markets')
                market=valid[0][1]
                self.active[asset]=(series,market)
                self.store.market(asset,market)
                self.assets[asset]={'state':'collecting','ticker':market['ticker'],'target':str(market['floor_strike']),
                                    'close_time':market['close_time'],'rules':market['rules_primary'],'checked_at':now}
            except Exception as error:
                self.active.pop(asset,None)
                self.assets[asset]={'state':'unavailable','reason':safe_error(error),'checked_at':now}
        self.discovery_at=now

    def research_multiplier(self,series,market,now):
        key=market['ticker'];cached=self.research_fees.get(key)
        if cached and now-cached['at']<30 and now<cached['until']:return cached['multiplier']
        try:
            sc=self.client.get('/series/fee_changes',series_ticker=series['ticker'])['series_fee_change_arr']
            ec=self.client.pages('/events/fee_changes','event_fee_changes',event_ticker=market['event_ticker'],limit=100)
            if any(c['series_ticker']!=series['ticker'] for c in sc) or any(c['event_ticker']!=market['event_ticker'] for c in ec):raise ValueError('Fee scope mismatch')
            m=fee_multiplier(series,sc,ec,now)
            future=[timestamp(c['scheduled_ts']) for c in sc+ec if timestamp(c['scheduled_ts'])>now]
            self.research_fees={k:v for k,v in self.research_fees.items() if v['until']>now}
            self.research_fees[key]={'at':now,'until':min(future) if future else timestamp(market['close_time']),'multiplier':m}
            return m
        except Exception:
            return None

    def tick(self):
        now=time.time()
        # A failed reconciliation stops entries; existing records are never discarded.
        self.settle_pending(now)
        exchange=self.client.get('/exchange/status')
        if exchange.get('exchange_active') is not True or exchange.get('trading_active') is not True:
            raise ValueError('Exchange is paused or status is unknown')
        self.exchange_at=time.time()
        if now-self.discovery_at>=20:
            self.discover(now)
        overdue=self.store.rows("SELECT ticker FROM ql_trades JOIN ql_markets USING(ticker) WHERE state='open' AND close_ts<=?",(now,))
        for asset,(series,market) in list(self.active.items()):
            try:
                closed=validate_market(market,series,asset,time.time())
                q=self.quote(market['ticker'])
                self.assets[asset].update(state='collecting',quote_at=q['received'],
                                           yes_bid=q['yes'][0][0],yes_ask=str(1-float(q['no'][0][0])))
                if self.research and 0<=time.time()-self.exchange_at<=15:
                    try:
                        research_multiplier=self.research_multiplier(series,market,time.time())
                        valid_until=self.research_fees.get(market['ticker'],{}).get('until',0)
                        self.research.observe(asset,market,q,research_multiplier,time.time(),valid_until,self.exchange_at)
                    except Exception as error:
                        self.store.set('research_service',{'state':'unavailable','reason':safe_error(error),'checked_at':time.time()})
                remaining=closed-time.time()
                if not self.store.config.entry_cutoff_seconds<=remaining<=self.store.config.entry_minutes_remaining*60:
                    continue
                if self.store.rows('SELECT 1 FROM ql_predictions WHERE ticker=? AND model=?',(market['ticker'],'market-v1')):
                    continue
                at=time.time()
                f=features(q,remaining)
                rows=self.store.training(asset,at)
                results=comparisons(f,rows,self.store.config.minimum_training_markets)
                quote_id=self.store.rows('SELECT id FROM ql_quotes WHERE ticker=? ORDER BY id DESC LIMIT 1',(market['ticker'],))[0]['id']
                metadata={'quote_id':quote_id,'market':market,'config_hash':self.store.get('config_hash')}
                multiplier=None
                try:
                    sc=self.client.get('/series/fee_changes',series_ticker=series['ticker'])['series_fee_change_arr']
                    ec=self.client.pages('/events/fee_changes','event_fee_changes',event_ticker=market['event_ticker'],limit=100)
                    if any(c['series_ticker']!=series['ticker'] for c in sc) or any(c['event_ticker']!=market['event_ticker'] for c in ec):
                        raise ValueError('Fee change scope mismatch')
                    multiplier=fee_multiplier(series,sc,ec,time.time())
                    # Do not cross a known fee change during latency/inference.
                    future=[timestamp(c['scheduled_ts']) for c in sc+ec if timestamp(c['scheduled_ts'])>time.time()]
                    metadata['fee_valid_until']=min(future) if future else closed
                    metadata.update(multiplier=multiplier,fee_snapshot={'series':series,'series_changes':sc,'event_changes':ec})
                except Exception as error:
                    metadata['fee_error']=safe_error(error)
                for model,p,meta,reason in results:
                    self.store.prediction(market['ticker'],model,p,f,{**metadata,**meta},reason,at)
                probability=next(p for model,p,_,_ in results if model==self.store.config.strategy)
                reason='Collection only: paper entries paused'
                if self.store.get('enabled',False):
                    if overdue:
                        reason='Skipped: prior exposure awaits settlement'
                    elif probability is None:
                        reason='Warming up: awaiting settled training markets'
                    elif multiplier is None:
                        reason='Skipped: fee schedule unavailable'
                    else:
                        # Fresh quote arrives after simulated latency; never fill on inference input.
                        if self.stop.wait(self.store.config.latency_seconds):
                            return
                        fresh_market=self.client.get('/markets/'+market['ticker'])['market']
                        validate_market(fresh_market,series,asset,time.time())
                        if fresh_market['floor_strike']!=market['floor_strike'] or fresh_market['rules_primary']!=market['rules_primary']:
                            raise ValueError('Contract changed after prediction')
                        fresh=self.quote(market['ticker'])
                        status=self.client.get('/exchange/status')
                        if not status.get('trading_active') or not status.get('exchange_active'):
                            raise ValueError('Exchange paused before paper fill')
                        checked=time.time()
                        if checked-at>10:
                            reason='Skipped: prediction exceeded ten-second entry deadline'
                        elif checked>=metadata['fee_valid_until']:
                            reason='Skipped: fee schedule changed during decision'
                        else:
                            reason=enter(self.store,asset,fresh_market,fresh,probability,multiplier,checked,checked)
                self.store.decision_reason(market['ticker'],reason)
                # Optional AI comparisons cannot delay or control primary-account entries.
                for model,p,meta,reason in ai_predictions(f,market):
                    self.store.prediction(market['ticker'],model,p,f,{**metadata,**meta,'completed_at':time.time()},reason,at)
            except Exception as error:
                self.assets[asset].update(state='unavailable',reason=safe_error(error))
                self.store.decision_reason(market['ticker'],'Skipped: '+safe_error(error))
        now=time.time()
        self.store.set('assets',self.assets)
        self.store.set('service',{'state':'running','heartbeat':now,'at':iso(now),
                                 'note':'Public REST data only. Experimental forecasts; no profitability established.'})
        if now-self.equity_at>=30:
            from .metrics import snapshot
            data=snapshot(self.store,now)
            if data['metrics']['equity'] is not None:
                from .db import units
                with self.store.tx() as db:
                    db.execute('INSERT INTO ql_equity(at,equity) VALUES(?,?)',(now,units(str(round(data['metrics']['equity'],6)))))
            if self.research:self.research.mark(now)
            self.equity_at=now
        if now-self.cleanup_at>=3600:
            self.store.cleanup(now)
            self.cleanup_at=now

    def run(self):
        failures=0
        while not self.stop.is_set():
            try:
                self.tick()
                failures=0
            except Exception as error:
                failures+=1
                # Persisted enabled intent is not a claim of readiness. No entries occur on this path.
                try:
                    self.store.set('service',{'state':'unavailable','heartbeat':time.time(),'error':safe_error(error),
                                             'failures':failures,'note':'Entries blocked until data and reconciliation recover.'})
                    if failures==1:
                        self.store.event('service',safe_error(error))
                except Exception:
                    pass
            self.stop.wait(min(60,self.store.config.poll_seconds*2**min(failures,5)))


def safe_error(error):
    from urllib.error import HTTPError, URLError
    if isinstance(error,HTTPError):
        return f'Market-data HTTP {error.code}; check network access and public API availability'
    if isinstance(error,URLError):
        return 'Market-data connection failed; check outbound HTTPS access'
    if isinstance(error,ValueError):
        return str(error)[:180]
    return type(error).__name__+'; entries blocked'
