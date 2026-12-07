"""Fixed-rule video experiments and a deterministic research supervisor.

No paid inference, exchange orders, automatic strategy promotion, or fabricated EV.
One shared $100 research account; original primary account remains separate.
"""
from datetime import datetime
from zoneinfo import ZoneInfo
import hashlib
import json
import math
import ssl
import time
from pathlib import Path
from urllib.parse import urlencode
from urllib.request import Request,build_opener,HTTPSHandler
from .db import dumps,units
from .market import D,NoRedirect,quote_fill,timestamp
from .paper import day_start,liquidation

POLICIES={
 'sweep-fvg-v1':{'name':'Video: sweep + gap reversal','cutoff':60,'max_ask':'.20','description':'20 closed 1m bars define liquidity; third-last bar sweeps the level and closes back inside; last three bars form a directional gap. Enter one contract <=20c.'},
 'opening-range-v1':{'name':'Video: opening range retest (crypto adaptation)','cutoff':60,'max_ask':'.90','description':'09:30–09:45 America/New_York range; completed 5m breakout; latest completed 1m bar retests the boundary. One contract. No averaging down.'},
 'final-minute-v1':{'name':'Video: benchmark-aware final minute','cutoff':15,'max_ask':'.98','description':'Blocked until a verified timestamped CF Benchmarks index feed and a pre-registered probability model exist. Coinbase candles cannot substitute for settlement observations.'},
 'favourite-control-v1':{'name':'Market favourite control','cutoff':60,'max_ask':'.97','description':'At 60–120 seconds remaining buy one contract on the side with bid >=80c, if ask <=97c. This is a control, not the benchmark-aware video strategy.'},
}
VERSION=hashlib.sha256(dumps(POLICIES).encode()+Path(__file__).read_bytes()).hexdigest()


def init(store):
 with store.tx() as db:
  db.executescript('''
  CREATE TABLE IF NOT EXISTS ql_research_candles(asset TEXT NOT NULL, at REAL NOT NULL, open REAL NOT NULL, high REAL NOT NULL, low REAL NOT NULL, close REAL NOT NULL, volume REAL NOT NULL, PRIMARY KEY(asset,at));
  CREATE TABLE IF NOT EXISTS ql_research_signals(strategy TEXT NOT NULL,ticker TEXT NOT NULL,asset TEXT NOT NULL,at REAL NOT NULL,side TEXT,state TEXT NOT NULL,reason TEXT NOT NULL,context TEXT NOT NULL,policy_hash TEXT NOT NULL,PRIMARY KEY(strategy,ticker));
  CREATE TABLE IF NOT EXISTS ql_research_trades(id INTEGER PRIMARY KEY,strategy TEXT NOT NULL,ticker TEXT NOT NULL,asset TEXT NOT NULL,opened REAL NOT NULL,side TEXT NOT NULL,quantity INTEGER NOT NULL,fill TEXT NOT NULL,state TEXT NOT NULL DEFAULT 'open',closed REAL,pnl INTEGER,payout INTEGER,UNIQUE(strategy,ticker));
  CREATE TABLE IF NOT EXISTS ql_research_ledger(event_key TEXT PRIMARY KEY,at REAL NOT NULL,delta INTEGER NOT NULL,kind TEXT NOT NULL);
  CREATE TABLE IF NOT EXISTS ql_research_equity(id INTEGER PRIMARY KEY,at REAL NOT NULL,equity INTEGER NOT NULL);
  ''')
  db.execute('BEGIN IMMEDIATE')
  db.execute('INSERT OR IGNORE INTO ql_research_ledger VALUES(?,?,?,?)',('initial',time.time(),units(store.config.bankroll),'initial'))
  db.execute('INSERT OR IGNORE INTO ql_state VALUES(?,?)',('research_enabled','false'))
  previous=db.execute("SELECT value FROM ql_state WHERE key='research_policy'").fetchone()
  if previous and json.loads(previous[0])!=VERSION:
   db.execute("UPDATE ql_state SET value='false' WHERE key='research_enabled'")
  old_config=db.execute("SELECT value FROM ql_state WHERE key='research_config'").fetchone()
  if old_config and json.loads(old_config[0])!=store.get('config_hash'):
   db.execute("UPDATE ql_state SET value='false' WHERE key='research_enabled'")
  store.set('research_config',store.get('config_hash'),db)
  store.set('research_policy',VERSION,db)


class SpotFeed:
 """Coinbase public candles are features, never the Kalshi settlement index."""
 def __init__(self):self.opener=build_opener(NoRedirect(),HTTPSHandler(context=ssl.create_default_context()))
 def candles(self,asset,now):
  if asset not in ('BTC','ETH'):raise ValueError('Unsupported spot asset')
  req=Request('https://api.exchange.coinbase.com/products/'+asset+'-USD/candles?'+urlencode({'granularity':60}),headers={'Accept':'application/json','User-Agent':'QuantLab-Paper/0.2'},method='GET')
  with self.opener.open(req,timeout=5) as response:
   raw=response.read(200001)
   if len(raw)>200000:raise ValueError('Spot response too large')
   return validate_candles(json.loads(raw),now)


def validate_candles(raw,now):
 if not isinstance(raw,list):raise ValueError('Spot candles unavailable')
 result=[];seen=set()
 for row in raw:
  if not isinstance(row,list) or len(row)!=6:raise ValueError('Malformed spot candle')
  at,low,high,opened,closed,volume=map(float,row)
  if not all(math.isfinite(x) for x in (at,low,high,opened,closed,volume)):raise ValueError('Non-finite candle')
  if at%60 or at in seen or min(low,high,opened,closed)<=0 or low>min(opened,closed) or high<max(opened,closed) or volume<0:raise ValueError('Invalid candle')
  seen.add(at)
  if at+60<=now:result.append({'at':at,'open':opened,'high':high,'low':low,'close':closed,'volume':volume})
 result.sort(key=lambda c:c['at'])
 if not result or not 0<=now-(result[-1]['at']+60)<=90:raise ValueError('Stale spot candles')
 return result


def sweep_signal(candles):
 if len(candles)<23:return None,'Need 23 completed one-minute candles'
 c=candles[-23:]
 if any(b['at']-a['at']!=60 for a,b in zip(c,c[1:])):return None,'Candle gap; no signal'
 prior,a,b,z=c[:-3],c[-3],c[-2],c[-1]
 low=min(x['low'] for x in prior);high=max(x['high'] for x in prior)
 if a['low']<low and a['close']>low and z['low']>a['high']:return 'yes','Downside sweep followed by bullish three-candle gap'
 if a['high']>high and a['close']<high and z['high']<a['low']:return 'no','Upside sweep followed by bearish three-candle gap'
 return None,'No confirmed sweep plus gap'


def orb_signal(candles,now):
 et=ZoneInfo('America/New_York');today=datetime.fromtimestamp(now,et)
 start=today.replace(hour=9,minute=30,second=0,microsecond=0).timestamp();end=start+900
 if not end<=now<today.replace(hour=16,minute=0,second=0,microsecond=0).timestamp():return None,'Outside fixed New York session'
 opening=[c for c in candles if start<=c['at']<end]
 if len(opening)!=15 or [c['at'] for c in opening]!=[start+i*60 for i in range(15)]:return None,'Incomplete opening range'
 high=max(c['high'] for c in opening);low=min(c['low'] for c in opening)
 latest=candles[-1] if candles else None
 if not latest or not 0<=now-(latest['at']+60)<=90:return None,'Stale retest bar'
 buckets={}
 for c in candles:
  if end<=c['at']<latest['at']:buckets.setdefault(int(c['at']//300)*300,[]).append(c)
 completed=[]
 for at,bars in sorted(buckets.items()):
  if len(bars)==5 and [b['at'] for b in bars]==[at+i*60 for i in range(5)] and at+300<=latest['at']:completed.append((at,bars[-1]['close']))
 # Fixed 30-minute validity prevents cherry-picking an old breakout.
 for at,closed in reversed(completed):
  if latest['at']-(at+300)>1800:break
  if closed>high and latest['low']<=high and latest['close']>high:return 'yes','Completed upside breakout and retest'
  if closed<low and latest['high']>=low and latest['close']<low:return 'no','Completed downside breakout and retest'
 return None,'No completed breakout and retest'


def direction(strategy,candles,quote,market,now):
 remaining=timestamp(market['close_time'])-now
 if strategy=='final-minute-v1':return None,'Blocked: exact CF Benchmarks feed and settlement-average model not available'
 if not 60<=remaining<=600:return None,'Outside pre-registered entry window'
 if strategy=='sweep-fvg-v1':return sweep_signal(candles)
 if strategy=='opening-range-v1':return orb_signal(candles,now)
 if strategy=='favourite-control-v1':
  if not 60<=remaining<=120:return None,'Control waits for 60–120 seconds remaining'
  for side in ('yes','no'):
   if D(quote[side][0][0])>=D('.80'):return side,'Market-favourite control condition'
  return None,'No >=80c favourite bid'
 raise ValueError('Unknown research strategy')


def context(candles,quote,market,now):
 spread=1-float(quote['yes'][0][0])-float(quote['no'][0][0])
 tail=candles[-21:]
 returns=[math.log(b['close']/a['close']) for a,b in zip(tail,tail[1:]) if b['at']-a['at']==60]
 rms=math.sqrt(sum(r*r for r in returns)/len(returns)) if returns else None
 return {'remaining_seconds':timestamp(market['close_time'])-now,'spread':spread,
         'spread_bin':'narrow' if spread<=.02 else 'wide','minute_bucket':int((timestamp(market['close_time'])-now)//60),
         'recent_spot_rms':rms,'volatility_bin':'unknown' if rms is None else 'low' if rms<.001 else 'high',
         'spot_source':'Coinbase BTC/ETH USD, proxy only','spot_last_closed_at':candles[-1]['at']+60 if candles else None,
         'policy_version':VERSION,'contract':market,'input_quote':quote,'input_candles':candles[-60:]}


def record(store,strategy,market,asset,side,reason,ctx,now):
 with store.tx() as db:
  old=db.execute('SELECT state FROM ql_research_signals WHERE strategy=? AND ticker=?',(strategy,market['ticker'])).fetchone()
  if old and old['state']!='observing':return
  db.execute('INSERT INTO ql_research_signals VALUES(?,?,?,?,?,?,?,?,?) ON CONFLICT(strategy,ticker) DO UPDATE SET at=excluded.at,side=excluded.side,state=excluded.state,reason=excluded.reason,context=excluded.context,policy_hash=excluded.policy_hash',
             (strategy,market['ticker'],asset,now,side,'pending' if side else 'observing',reason,dumps(ctx),VERSION))


def settle(store,now):
 with store.tx() as db:
  rows=db.execute("SELECT t.*,m.result,m.settled_at FROM ql_research_trades t JOIN ql_markets m USING(ticker) WHERE t.state='open' AND m.result IN ('yes','no')").fetchall()
  for t in rows:
   fill=json.loads(t['fill']);payout=units(t['quantity']) if t['side']==t['result'] else 0
   pnl=payout-units(D(fill['cost'])+D(fill['fees']))
   db.execute("UPDATE ql_research_trades SET state='settled',closed=?,pnl=?,payout=? WHERE id=?",(t['settled_at'],pnl,payout,t['id']))
   db.execute('INSERT OR IGNORE INTO ql_research_ledger VALUES(?,?,?,?)',('settle:'+str(t['id']),now,payout,'settlement'))


def fill_pending(store,asset,market,quote,multiplier,now,allowed=None):
 """Research has no invented probability: one contract tests a frozen rule."""
 for signal in store.rows("SELECT * FROM ql_research_signals WHERE asset=? AND ticker=? AND state='pending' ORDER BY at,strategy",(asset,market['ticker'])):
  if allowed is not None and signal['strategy'] not in allowed:continue
  reason='';policy=POLICIES[signal['strategy']]
  original=json.loads(signal['context'])['contract']
  if original.get('floor_strike')!=market.get('floor_strike') or original.get('rules_primary')!=market.get('rules_primary'):reason='Skipped: contract changed after signal'
  if now-signal['at']<store.config.latency_seconds or quote['received']<signal['at']+store.config.latency_seconds:continue
  if now-signal['at']>10:reason='Skipped: signal expired after 10 seconds'
  if not 0<=now-quote['received']<=store.config.max_quote_age_seconds or not 0<=quote['received']-quote['requested']<=store.config.max_quote_age_seconds:reason='Skipped: stale/slow book'
  if timestamp(market['close_time'])-now<policy['cutoff']:reason='Skipped: closing cutoff'
  fill=None
  if not reason:
   try:
    fill=quote_fill(quote,signal['side'],1,multiplier,market['price_ranges'],store.config.slippage_reserve_per_contract)
    if D(fill['average_price'])>D(policy['max_ask']):reason='Skipped: entry price above frozen cap'
    if D(fill['risk'])>D(store.config.max_trade_risk):reason='Skipped: trade risk cap'
   except (ValueError,ArithmeticError):reason='Skipped: unavailable executable depth'
  with store.tx() as db:
   current=db.execute('SELECT state FROM ql_research_signals WHERE strategy=? AND ticker=?',(signal['strategy'],market['ticker'])).fetchone()
   if not current or current['state']!='pending':continue
   enabled=db.execute("SELECT value FROM ql_state WHERE key='research_enabled'").fetchone()
   if not enabled or enabled[0]!='true':continue
   if signal['policy_hash']!=VERSION:reason='Skipped: policy changed'
   if not reason:
    opened=db.execute("SELECT * FROM ql_research_trades WHERE state='open'").fetchall()
    primary=db.execute("SELECT * FROM ql_trades WHERE state='open'").fetchall()
    exposure=sum(units(json.loads(t['fill'])['risk']) for t in [*opened,*primary])
    start=day_start(now,store.config.timezone)
    loss=sum(db.execute('SELECT COALESCE(-SUM(pnl),0) FROM '+table+' WHERE closed>=? AND pnl<0',(start,)).fetchone()[0] for table in ('ql_trades','ql_research_trades'))
    risk=units(fill['risk']);cash=db.execute('SELECT SUM(delta) FROM ql_research_ledger').fetchone()[0]
    if exposure+risk>units(store.config.max_exposure):reason='Skipped: combined $4 exposure cap'
    elif loss+exposure+risk>units(store.config.max_daily_loss):reason='Skipped: combined daily loss budget'
    elif risk>cash:reason='Skipped: insufficient research cash'
    elif any(t['asset']==asset and t['strategy']==signal['strategy'] for t in opened):reason='Skipped: strategy/asset exposure outstanding'
   if not reason:
    fill.update(multiplier=str(multiplier),policy_hash=VERSION,config_hash=store.get('config_hash'),probability=None,ev=None,
                explanation='Unvalidated fixed-rule experiment; expected value is not yet estimated',quote=quote)
    cursor=db.execute('INSERT INTO ql_research_trades(strategy,ticker,asset,opened,side,quantity,fill) VALUES(?,?,?,?,?,?,?)',
                      (signal['strategy'],market['ticker'],asset,now,signal['side'],1,dumps(fill)))
    db.execute('INSERT INTO ql_research_ledger VALUES(?,?,?,?)',('entry:'+str(cursor.lastrowid),now,-units(D(fill['cost'])+D(fill['fees'])),'entry'))
    reason='Paper-only research fill; no profitability assumed'
   db.execute('UPDATE ql_research_signals SET state=?,reason=? WHERE strategy=? AND ticker=?',('filled' if reason.startswith('Paper-only') else 'skipped',reason,signal['strategy'],market['ticker']))


def wilson(wins,n):
 if not n:return None
 z=1.96;p=wins/n;den=1+z*z/n
 center=(p+z*z/(2*n))/den;radius=z*math.sqrt(p*(1-p)/n+z*z/(4*n*n))/den
 return [max(0,center-radius),min(1,center+radius)]


def report(store,now):
 # A small deterministic supervisor: report evidence, do not tune/promote rules.
 tables=store.rows("SELECT name FROM sqlite_master WHERE type='table' AND name='ql_research_trades'")
 if not tables:return {'enabled':False,'status':'Research supervisor not initialized','strategies':[],'patterns':[],'winner':None}
 trades=store.rows('SELECT * FROM ql_research_trades ORDER BY id')
 equity=store.rows('SELECT equity FROM ql_research_equity ORDER BY id')
 peak=units(store.config.bankroll);drawdown=0
 for row in equity:peak=max(peak,row['equity']);drawdown=max(drawdown,peak-row['equity'])
 strategies=[];patterns=[]
 for key,policy in POLICIES.items():
  ts=[t for t in trades if t['strategy']==key and json.loads(t['fill']).get('policy_hash')==VERSION and json.loads(t['fill']).get('config_hash')==store.get('config_hash')];closed=[t for t in ts if t['state']=='settled'];n=len(closed)
  wins=sum(t['pnl']>0 for t in closed);net=sum(t['pnl'] for t in closed)/1e6
  fees=sum(float(json.loads(t['fill'])['fees']) for t in ts)
  running=peak_pnl=dd=0
  for t in sorted(closed,key=lambda t:t['closed']):
   running+=t['pnl']/1e6;peak_pnl=max(peak_pnl,running);dd=max(dd,peak_pnl-running)
  mean=net/n if n else None
  signals=store.rows('SELECT * FROM ql_research_signals WHERE strategy=? AND policy_hash=?',(key,VERSION))
  strategies.append({'id':key,'name':policy['name'],'description':policy['description'],'trades':len(ts),'settled':n,'wins':wins,
                     'win_rate':wins/n if n else None,'win_rate_interval':wilson(wins,n),'net_pnl':net,'fees':fees,
                     'realized_drawdown':dd,'net_per_trade':mean,'exploratory_mean_bounds':None if n<30 else [mean-2*math.sqrt(math.log(2*len(POLICIES)/.05)/(2*n)),mean+2*math.sqrt(math.log(2*len(POLICIES)/.05)/(2*n))],
                     'decision_count':len(signals),'skipped':sum(s['state']=='skipped' for s in signals),
                     'evidence':'Insufficient evidence' if n<100 else 'Exploratory only; fresh holdout still required',
                     'blocker':'Exact benchmark feed/model missing' if key=='final-minute-v1' else None})
  bykey={s['ticker']:s for s in signals}
  groups={}
  for t in closed:
   c=json.loads(bykey[t['ticker']]['context']);group=(t['asset'],c['volatility_bin'],c['spread_bin'])
   groups.setdefault(group,[]).append(t['pnl']/1e6)
  for group,values in groups.items():
   patterns.append({'strategy':key,'asset':group[0],'volatility':group[1],'spread':group[2],'n':len(values),
                    'average_net':sum(values)/len(values),'status':'Exploratory association; no predictive claim'})
 cash=store.rows('SELECT SUM(delta) AS cash FROM ql_research_ledger')[0]['cash']/1e6
 marks=0;missing=[]
 for trade in (t for t in trades if t['state']=='open'):
  rows=store.rows('SELECT payload FROM ql_quotes WHERE ticker=? ORDER BY at DESC LIMIT 1',(trade['ticker'],))
  q=json.loads(rows[0]['payload']) if rows else None
  value=liquidation(trade,q) if q and 0<=now-q['received']<=store.config.max_quote_age_seconds else None
  if value is None:missing.append(trade['ticker'])
  else:marks+=value/1e6
 current_equity=None if missing else cash+marks
 history=[]
 for trade in reversed(trades[-100:]):
  history.append({**trade,'fill':json.loads(trade['fill']),'pnl':None if trade['pnl'] is None else trade['pnl']/1e6})
 ranked=sorted((s for s in strategies if s['settled']),key=lambda s:s['net_per_trade'],reverse=True)
 return {'enabled':store.get('research_enabled',False),'status':store.get('research_service',{}),'policy_hash':VERSION,
         'cash':cash,'equity':current_equity,'missing_marks':missing,'history':history,'total_trades':len(trades),
         'net_pnl':None if current_equity is None else current_equity-float(store.config.bankroll),'realized_pnl':sum(t['pnl'] or 0 for t in trades)/1e6,'open_trades':sum(t['state']=='open' for t in trades),
         'max_drawdown':drawdown/1e6,'strategies':strategies,'patterns':patterns,'winner':None,
         'provisional_net_leader':ranked[0]['id'] if ranked else None,
         'provisional_win_rate_leader':max((s for s in strategies if s['settled']>=30),key=lambda s:s['win_rate'],default={}).get('id'),
         'supervisor_note':'No winner declared. Win rate is not profitability. Candidate selection requires net-fee results and a new holdout; correlated outcomes and multiple testing limit these intervals.',
         'recent_decisions':store.rows('SELECT strategy,asset,ticker,at,state,reason FROM ql_research_signals ORDER BY at DESC LIMIT 15'),
         'account_note':'Separate $100 simulated research portfolio; all research strategies share it. Primary account is unchanged. Resource-limited skips can bias comparisons. Combined exposure/daily caps include the primary account.'}


class Supervisor:
 def __init__(self,store,feed=None):
  self.store=store;self.feed=feed or SpotFeed();self.cache={};self.checked={};init(store)
 def candles(self,asset,now):
  if now-self.checked.get(asset,0)>=30:
   self.checked[asset]=now
   try:
    candles=self.feed.candles(asset,now)
    with self.store.tx() as db:
     for c in candles:db.execute('INSERT OR REPLACE INTO ql_research_candles VALUES(?,?,?,?,?,?,?)',(asset,c['at'],c['open'],c['high'],c['low'],c['close'],c['volume']))
     db.execute('DELETE FROM ql_research_candles WHERE at<?',(now-30*86400,))
    self.cache[asset]=candles
    self.store.set('research_service',{'state':'collecting','checked_at':now,'note':'Read-only spot proxy, not the settlement index'})
   except Exception as error:
    self.cache.pop(asset,None)
    self.store.set('research_service',{'state':'unavailable','checked_at':now,'reason':'Spot feed unavailable: '+type(error).__name__})
  rows=self.store.rows('SELECT * FROM ql_research_candles WHERE asset=? AND at>=? AND at+60<=? ORDER BY at',(asset,now-86400,now))
  if not rows or now-rows[-1]['at']-60>90:return []
  return rows
 def observe(self,asset,market,quote,multiplier,now,fee_valid_until=0,exchange_checked=0):
  settle(self.store,now)
  candles=self.candles(asset,now)
  now=max(now,time.time())
  if candles and not 0<=now-candles[-1]['at']-60<=90:candles=[]
  fresh=0<=now-quote['received']<=self.store.config.max_quote_age_seconds
  for key in POLICIES:
   side,reason=direction(key,candles,quote,market,now)
   if key in ('sweep-fvg-v1','opening-range-v1') and not candles:side,reason=None,'Blocked: fresh completed spot candles unavailable'
   if not fresh:side,reason=None,'Blocked: input quote stale after feed collection'
   record(self.store,key,market,asset,side,reason,context(candles,quote,market,now),now)
  allowed={'favourite-control-v1'}|({'sweep-fvg-v1','opening-range-v1'} if candles else set())
  if multiplier is not None and now<fee_valid_until and 0<=now-exchange_checked<=15:fill_pending(self.store,asset,market,quote,multiplier,now,allowed)
 def mark(self,now):
  settle(self.store,now)
  opened=self.store.rows("SELECT * FROM ql_research_trades WHERE state='open'")
  cash=self.store.rows('SELECT SUM(delta) AS cash FROM ql_research_ledger')[0]['cash']
  marks=0
  for trade in opened:
   rows=self.store.rows('SELECT payload FROM ql_quotes WHERE ticker=? ORDER BY at DESC LIMIT 1',(trade['ticker'],))
   q=json.loads(rows[0]['payload']) if rows else None
   value=liquidation(trade,q) if q and 0<=now-q['received']<=self.store.config.max_quote_age_seconds else None
   if value is None:return
   marks+=value
  with self.store.tx() as db:db.execute('INSERT INTO ql_research_equity(at,equity) VALUES(?,?)',(now,cash+marks))
