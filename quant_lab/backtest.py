"""Replay captured observations, using only forecasts available at decision time."""
import hashlib
import json
from pathlib import Path
import tempfile
import time
from .db import Store, dumps
from .metrics import snapshot
from .paper import enter


def replay(source, model='logistic-v1'):
    if model not in ('logistic-v1','market-v1','coin-v1','frequency-v1') and not model.startswith('ai:'):
        raise ValueError('Unknown model')
    predictions=source.rows('SELECT * FROM ql_predictions WHERE model=? ORDER BY at,id',(model,))
    markets={m['ticker']:m for m in source.rows('SELECT * FROM ql_markets')}
    events=[]
    digest=hashlib.sha256()
    for p in predictions:
        metadata=json.loads(p['metadata'])
        ready=max(p['at'],metadata.get('completed_at',p['at']))+source.config.latency_seconds
        quotes=source.rows('SELECT * FROM ql_quotes WHERE ticker=? AND at>=? AND at<=? ORDER BY at LIMIT 1',
                           (p['ticker'],ready,ready+source.config.max_quote_age_seconds))
        record={'prediction':p,'quote':quotes[0] if quotes else None}
        digest.update(dumps(record).encode())
        events.append((quotes[0]['at'] if quotes else ready,0,record))
    for market in markets.values():
        if market['result'] and market['settled_at']:
            digest.update(dumps(market).encode())
            events.append((market['settled_at'],1,market))
    skips={}
    with tempfile.TemporaryDirectory(prefix='quant-replay-') as directory:
        target=Store(Path(directory)/'replay.sqlite3',source.config)
        target.set('enabled',True)
        for at,kind,data in sorted(events,key=lambda e:(e[0],e[1])):
            if kind==1:
                if target.rows('SELECT 1 FROM ql_markets WHERE ticker=?',(data['ticker'],)):
                    target.settle(data['ticker'],data['result'],at)
                continue
            p=data['prediction']
            meta=json.loads(p['metadata'])
            market=meta.get('market')
            if not market or p['probability'] is None or not data['quote'] or 'multiplier' not in meta:
                reason='Missing forecast, historical contract, fee snapshot, or post-latency depth'
            elif at>=meta.get('fee_valid_until',0):
                reason='Historical fee snapshot expired'
            elif meta.get('config_hash')!=source.get('config_hash'):
                reason='Configuration changed; replay requires the original configuration'
            else:
                asset=markets[p['ticker']]['asset']
                target.market(asset,market)
                quote=json.loads(data['quote']['payload'])
                target.quote(p['ticker'],quote)
                reason=enter(target,asset,market,quote,p['probability'],meta['multiplier'],at,at)
            if not reason.startswith('Paper entry'):
                skips[reason]=skips.get(reason,0)+1
        result=snapshot(target,max((e[0] for e in events),default=time.time()))
    report={'model':model,'mode':'captured-depth replay','predictions':len(predictions),
            'dataset_sha256':digest.hexdigest(),'config_hash':source.get('config_hash'),
            'config':source.get('config'),'metrics':result['metrics'],'skips':skips,
            'limitations':['Recorded forecasts only; no claim of profitability.',
                          'REST snapshots cannot establish actual queue position or fills.',
                          'Conservative cent-rounded taker fees; no rounding rebates.',
                          'Drawdown unavailable between recorded executable marks.',
                          'Historical AI forecasts may be contaminated; prospective records are stronger.']}
    # Replay has no continuous mark stream. Do not present a computed zero as drawdown evidence.
    report['metrics']['max_drawdown']=None
    with source.tx() as db:
        db.execute('INSERT INTO ql_runs(at,report) VALUES(?,?)',(time.time(),dumps(report)))
    return report
