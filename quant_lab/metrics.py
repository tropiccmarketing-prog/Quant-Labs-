import json
import math
from .db import units
from .market import D
from .paper import day_start, liquidation


def model_scores(store):
    rows = store.rows('SELECT p.model,p.probability,m.result FROM ql_predictions p '
                      'JOIN ql_markets m USING(ticker) WHERE p.probability IS NOT NULL AND m.result IS NOT NULL')
    groups = {}
    for r in rows:
        groups.setdefault(r['model'], []).append((r['probability'], int(r['result']=='yes')))
    scores = []
    for model, pairs in groups.items():
        n = len(pairs)
        bins = []
        for low in range(0,10):
            subset = [(p,y) for p,y in pairs if low/10<=p<(low+1)/10 or (low==9 and p==1)]
            if subset:
                bins.append({'from':low/10,'n':len(subset),'forecast':sum(p for p,_ in subset)/len(subset),
                             'observed':sum(y for _,y in subset)/len(subset)})
        scores.append({'model':model,'n':n,'brier':sum((p-y)**2 for p,y in pairs)/n,
                       'log_loss':-sum(y*math.log(max(1e-6,p))+(1-y)*math.log(max(1e-6,1-p)) for p,y in pairs)/n,
                       'accuracy':sum((p>=.5)==bool(y) for p,y in pairs)/n,'calibration':bins})
    return scores


def snapshot(store, now):
    config = store.config
    cash = store.rows('SELECT COALESCE(SUM(delta),0) AS cash FROM ql_ledger')[0]['cash']
    trades = store.rows('SELECT * FROM ql_trades ORDER BY id DESC')
    opened = [t for t in trades if t['state']=='open']
    settled = [t for t in trades if t['state']=='settled']
    marks, missing = 0, []
    for t in opened:
        rows = store.rows('SELECT payload FROM ql_quotes WHERE ticker=? ORDER BY at DESC LIMIT 1',(t['ticker'],))
        q = json.loads(rows[0]['payload']) if rows else None
        mark = liquidation(t,q) if q and 0<=now-q['received']<=config.max_quote_age_seconds else None
        if mark is None:
            missing.append(t['ticker'])
        else:
            marks += mark
    equity = None if missing else cash+marks
    realized = sum(t['pnl'] for t in settled)
    reserved = sum(units(json.loads(t['fill'])['risk']) for t in opened)
    daily = sum(-t['pnl'] for t in settled if t['closed']>=day_start(now,config.timezone) and t['pnl']<0)
    research_reserved=0
    if store.rows("SELECT 1 FROM sqlite_master WHERE name='ql_research_trades'"):
        research_open=store.rows("SELECT fill FROM ql_research_trades WHERE state='open'")
        research_reserved=sum(units(json.loads(t['fill'])['risk']) for t in research_open)
        daily+=store.rows('SELECT COALESCE(-SUM(pnl),0) AS loss FROM ql_research_trades WHERE closed>=? AND pnl<0',(day_start(now,config.timezone),))[0]['loss']
    curve = store.rows('SELECT at,equity FROM ql_equity ORDER BY id')
    peak, drawdown = units(config.bankroll), 0
    for point in curve:
        peak = max(peak,point['equity'])
        drawdown = max(drawdown,peak-point['equity'])
    current_peak = max(peak,equity) if equity is not None else peak
    if equity is not None:
        drawdown=max(drawdown,current_peak-equity)
    predictions = store.rows('SELECT p.*,m.asset,m.result FROM ql_predictions p JOIN ql_markets m USING(ticker) '
                             'ORDER BY p.at DESC,p.id DESC LIMIT 60')
    for p in predictions:
        p['metadata']=json.loads(p['metadata'])
        p['features']=json.loads(p['features'])
    history=trades[:100]
    for t in history:
        t['fill']=json.loads(t['fill'])
        t['pnl']=None if t['pnl'] is None else t['pnl']/1e6
        t['payout']=None if t['payout'] is None else t['payout']/1e6
    return {'mode':'PAPER ONLY','enabled':store.get('enabled',False),'config':store.get('config'),
            'service':store.get('service',{}),'assets':store.get('assets',{}),
            'metrics':{'initial_balance':float(config.bankroll),'cash':cash/1e6,
                       'reserved_risk':reserved/1e6,'daily_loss':daily/1e6,
                       'combined_reserved_risk':(reserved+research_reserved)/1e6,
                       'daily_remaining':max(0,units(config.max_daily_loss)-daily-reserved-research_reserved)/1e6,
                       'equity':None if equity is None else equity/1e6,
                       'net_pnl':None if equity is None else equity/1e6-float(config.bankroll),
                       'realized_pnl':realized/1e6,
                       'unrealized_pnl':None if equity is None else equity/1e6-float(config.bankroll)-realized/1e6,
                       'win_rate':sum(t['pnl']>0 for t in settled)/len(settled) if settled else None,
                       'settled_trades':len(settled),'open_trades':len(opened),
                       'max_drawdown':drawdown/1e6,'missing_marks':missing,
                       'drawdown_note':'Sampled executable marks; gaps are excluded, not zeroed.'},
            'predictions':predictions,'history':history,'total_trades':len(trades),
            'models':model_scores(store),
            'equity_curve':[{'at':r['at'],'equity':r['equity']/1e6} for r in curve[-1000:]],
            'events':store.rows('SELECT * FROM ql_events ORDER BY id DESC LIMIT 15'),
            'backtests':store.rows('SELECT * FROM ql_runs ORDER BY id DESC LIMIT 5')}
