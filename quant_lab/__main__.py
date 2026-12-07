import argparse
import fcntl
import json
import os
from pathlib import Path
import signal
import threading
import time
from .config import load
from .db import Store,dumps
from .market import Kalshi,SERIES


def main():
    parser=argparse.ArgumentParser(description='Independent PAPER ONLY Quant Lab')
    parser.add_argument('command',choices=['serve','status','backtest','import-history','doctor'],nargs='?',default='serve')
    parser.add_argument('--config')
    parser.add_argument('--data-dir',default=os.environ.get('QUANT_LAB_DATA_DIR','data/quant-lab'))
    parser.add_argument('--host',default=os.environ.get('QUANT_LAB_HOST','127.0.0.1'))
    parser.add_argument('--port',type=int,default=int(os.environ.get('PORT','8766')))
    parser.add_argument('--model',default='logistic-v1')
    args=parser.parse_args()
    config=load(args.config)
    if args.command=='doctor':
        from .worker import safe_error
        client=Kalshi()
        checks={}
        for name,path in [('exchange','/exchange/status'),('BTC','/series/KXBTC15M'),('ETH','/series/KXETH15M')]:
            try:
                client.get(path)
                checks[name]='reachable'
            except Exception as error:
                checks[name]=safe_error(error)
        print(dumps({'mode':'paper','network':checks,'credentials_required':False}))
        return 0 if all(v=='reachable' for v in checks.values()) else 1
    data=Path(args.data_dir).resolve()
    data.mkdir(parents=True,exist_ok=True)
    # Prevent accidental use of either production Walmart data directory.
    if (data/'leads.sqlite3').exists() or (data/'tracking.sqlite3').exists():
        raise SystemExit('Quant Lab needs its own data directory')
    store=Store(data/'quant_lab.sqlite3',config)
    if args.command=='status':
        from .metrics import snapshot
        print(dumps(snapshot(store,time.time())))
        return 0
    if args.command=='backtest':
        from .backtest import replay
        print(dumps(replay(store,args.model)))
        return 0
    if args.command=='import-history':
        # Archive is label/candle research only. Never fabricate executable depth from OHLC.
        client=Kalshi()
        cutoff=client.get('/historical/cutoff')
        store.set('historical_cutoff',cutoff)
        count=0
        for ticker in SERIES.values():
            # A bounded first page is an explicit archive sample, not a complete-history claim.
            response=client.get('/historical/markets',series_ticker=ticker,limit=100)
            markets=response['markets']
            store.set('archive_cursor:'+ticker,response.get('cursor',''))
            with store.tx() as db:
                for m in markets:
                    if m.get('ticker','').startswith(ticker+'-'):
                        db.execute('INSERT OR REPLACE INTO ql_archive VALUES(?,?,?)',(m['ticker'],dumps(m),time.time()))
                        count+=1
        print(dumps({'imported_markets':count,'execution_backtest_ready':False,'complete_history':False,
                     'note':'Bounded archive sample (up to 100 markets per asset). Outcomes alone do not provide executable depth. Use captured-depth replay.'}))
        return 0
    lock=(data/'worker.lock').open('a')
    try:
        fcntl.flock(lock,fcntl.LOCK_EX|fcntl.LOCK_NB)
    except BlockingIOError:
        raise SystemExit('A Quant Lab service already owns this data directory')
    from .api import create_server
    from .worker import Worker
    server=create_server(store,args.host,args.port)
    stop=threading.Event()
    store.set('service',{'state':'starting','heartbeat':time.time(),'note':'Reconciliation precedes entries'})
    worker=threading.Thread(target=Worker(store,stop).run,name='quant-lab-paper',daemon=True)
    def shutdown(*_):
        stop.set()
        threading.Thread(target=server.shutdown,daemon=True).start()
    signal.signal(signal.SIGINT,shutdown)
    signal.signal(signal.SIGTERM,shutdown)
    worker.start()
    print('Quant Lab PAPER ONLY service started; no exchange credentials or execution client',flush=True)
    try:
        server.serve_forever()
    finally:
        stop.set()
        server.server_close()
        worker.join(timeout=15)
        store.set('service',{'state':'stopped','heartbeat':time.time()})
        lock.close()
    return 0


if __name__=='__main__':
    raise SystemExit(main())
