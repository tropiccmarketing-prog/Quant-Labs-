"""A separate SQLite ledger; never imports or opens Walmart storage."""
from contextlib import contextmanager, closing
from dataclasses import asdict
from decimal import Decimal
import hashlib
import json
from pathlib import Path
import sqlite3
import time


def dumps(value):
    return json.dumps(value, default=str, allow_nan=False, separators=(',', ':'))


def units(value):
    n = Decimal(str(value)) * 1_000_000
    if not n.is_finite() or n != n.to_integral_value():
        raise ValueError('Money exceeds microdollar precision')
    return int(n)


class Store:
    def __init__(self, path, config):
        self.path = Path(path).resolve()
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.config = config
        with self.tx() as db:
            db.executescript('''
            CREATE TABLE IF NOT EXISTS ql_state(key TEXT PRIMARY KEY, value TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ql_markets(ticker TEXT PRIMARY KEY, asset TEXT NOT NULL,
                close_ts REAL NOT NULL, payload TEXT NOT NULL, result TEXT, settled_at REAL);
            CREATE TABLE IF NOT EXISTS ql_quotes(id INTEGER PRIMARY KEY, ticker TEXT NOT NULL,
                at REAL NOT NULL, payload TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS ql_quotes_market_time ON ql_quotes(ticker,at);
            CREATE TABLE IF NOT EXISTS ql_predictions(id INTEGER PRIMARY KEY, ticker TEXT NOT NULL,
                model TEXT NOT NULL, at REAL NOT NULL, probability REAL, features TEXT NOT NULL,
                metadata TEXT NOT NULL, reason TEXT NOT NULL, UNIQUE(ticker,model));
            CREATE TABLE IF NOT EXISTS ql_trades(id INTEGER PRIMARY KEY, ticker TEXT UNIQUE NOT NULL,
                asset TEXT NOT NULL, opened REAL NOT NULL, side TEXT NOT NULL, quantity INTEGER NOT NULL,
                fill TEXT NOT NULL, probability REAL NOT NULL, state TEXT NOT NULL DEFAULT 'open',
                closed REAL, pnl INTEGER, payout INTEGER);
            CREATE TABLE IF NOT EXISTS ql_ledger(id INTEGER PRIMARY KEY, event_key TEXT UNIQUE NOT NULL,
                at REAL NOT NULL, delta INTEGER NOT NULL, kind TEXT NOT NULL, trade_id INTEGER);
            CREATE TABLE IF NOT EXISTS ql_events(id INTEGER PRIMARY KEY, at REAL NOT NULL,
                kind TEXT NOT NULL, message TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ql_equity(id INTEGER PRIMARY KEY, at REAL NOT NULL, equity INTEGER NOT NULL);
            CREATE TABLE IF NOT EXISTS ql_runs(id INTEGER PRIMARY KEY, at REAL NOT NULL, report TEXT NOT NULL);
            CREATE TABLE IF NOT EXISTS ql_archive(ticker TEXT PRIMARY KEY, payload TEXT NOT NULL,
                imported_at REAL NOT NULL);
            ''')
            # executescript commits its schema transaction; ledger initialization stays atomic.
            db.execute('BEGIN IMMEDIATE')
            db.execute('INSERT OR IGNORE INTO ql_ledger(event_key,at,delta,kind) VALUES(?,?,?,?)',
                       ('initial-bankroll', time.time(), units(config.bankroll), 'initial'))
            db.execute('INSERT OR IGNORE INTO ql_state VALUES(?,?)', ('enabled', 'false'))
            encoded = dumps(asdict(config))
            fingerprint = hashlib.sha256(encoded.encode()).hexdigest()
            old = db.execute("SELECT value FROM ql_state WHERE key='config_hash'").fetchone()
            if old and json.loads(old[0]) != fingerprint:
                db.execute("UPDATE ql_state SET value='false' WHERE key='enabled'")
                db.execute('INSERT INTO ql_events(at,kind,message) VALUES(?,?,?)',
                           (time.time(), 'config', 'Configuration changed; paper entries paused'))
            self.set('config_hash', fingerprint, db)
            self.set('config', asdict(config), db)

    @contextmanager
    def tx(self):
        db = sqlite3.connect(self.path, timeout=3, isolation_level=None)
        db.row_factory = sqlite3.Row
        db.execute('PRAGMA journal_mode=WAL')
        db.execute('PRAGMA foreign_keys=ON')
        db.execute('BEGIN IMMEDIATE')
        try:
            yield db
            if db.in_transaction:
                db.commit()
        except BaseException:
            if db.in_transaction:
                db.rollback()
            raise
        finally:
            db.close()

    def rows(self, sql, params=()):
        with closing(sqlite3.connect(self.path, timeout=3)) as db:
            db.row_factory = sqlite3.Row
            return [dict(r) for r in db.execute(sql, params)]

    def set(self, key, value, db=None):
        if db is None:
            with self.tx() as connection:
                self.set(key, value, connection)
        else:
            db.execute('INSERT INTO ql_state VALUES(?,?) ON CONFLICT(key) DO UPDATE SET value=excluded.value',
                       (key, dumps(value)))

    def get(self, key, default=None):
        rows = self.rows('SELECT value FROM ql_state WHERE key=?', (key,))
        return json.loads(rows[0]['value']) if rows else default

    def event(self, kind, message):
        with self.tx() as db:
            db.execute('INSERT INTO ql_events(at,kind,message) VALUES(?,?,?)', (time.time(), kind, message[:300]))
            db.execute('DELETE FROM ql_events WHERE id < (SELECT COALESCE(MAX(id),0)-1000 FROM ql_events)')

    def market(self, asset, market):
        from .market import timestamp
        with self.tx() as db:
            db.execute('INSERT INTO ql_markets(ticker,asset,close_ts,payload) VALUES(?,?,?,?) '
                       'ON CONFLICT(ticker) DO UPDATE SET payload=excluded.payload',
                       (market['ticker'], asset, timestamp(market['close_time']), dumps(market)))

    def quote(self, ticker, value):
        with self.tx() as db:
            db.execute('INSERT INTO ql_quotes(ticker,at,payload) VALUES(?,?,?)',
                       (ticker, value['received'], dumps(value)))

    def prediction(self, ticker, model, probability, features, metadata, reason, now):
        with self.tx() as db:
            db.execute('INSERT OR IGNORE INTO ql_predictions(ticker,model,at,probability,features,metadata,reason) '
                       'VALUES(?,?,?,?,?,?,?)', (ticker, model, now, probability, dumps(features), dumps(metadata), reason))

    def decision_reason(self, ticker, reason):
        with self.tx() as db:
            db.execute('UPDATE ql_predictions SET reason=? WHERE ticker=? AND model=?',
                       (reason, ticker, self.config.strategy))

    def settle(self, ticker, result, now):
        if result not in ('yes', 'no'):
            raise ValueError('Only final binary outcomes supported')
        with self.tx() as db:
            old = db.execute('SELECT result FROM ql_markets WHERE ticker=?', (ticker,)).fetchone()
            if old is None:
                raise ValueError('Unknown settlement')
            if old['result']:
                if old['result'] != result:
                    raise ValueError('Conflicting settlement; manual review required')
                return
            db.execute('UPDATE ql_markets SET result=?,settled_at=? WHERE ticker=?', (result, now, ticker))
            trade = db.execute("SELECT * FROM ql_trades WHERE ticker=? AND state='open'", (ticker,)).fetchone()
            if trade:
                fill = json.loads(trade['fill'])
                payout = units(trade['quantity']) if trade['side'] == result else 0
                pnl = payout - units(Decimal(fill['cost']) + Decimal(fill['fees']))
                db.execute("UPDATE ql_trades SET state='settled',closed=?,pnl=?,payout=? WHERE id=?",
                           (now, pnl, payout, trade['id']))
                db.execute('INSERT INTO ql_ledger(event_key,at,delta,kind,trade_id) VALUES(?,?,?,?,?)',
                           ('settle:' + ticker, now, payout, 'settlement', trade['id']))

    def training(self, asset, before):
        return self.rows('SELECT p.features,m.result FROM ql_predictions p JOIN ql_markets m USING(ticker) '
                         'WHERE m.asset=? AND p.model=? AND m.settled_at<? AND p.at<m.close_ts '
                         'ORDER BY p.at DESC LIMIT 2000', (asset, 'market-v1', before))

    def cleanup(self, now):
        with self.tx() as db:
            # Retain every quote used in a prediction or fill for reproducible replay.
            db.execute('DELETE FROM ql_quotes WHERE at<? AND id NOT IN '
                       "(SELECT json_extract(metadata,'$.quote_id') FROM ql_predictions WHERE json_extract(metadata,'$.quote_id') IS NOT NULL) "
                       "AND id NOT IN (SELECT json_extract(fill,'$.quote_id') FROM ql_trades)",
                       (now - self.config.quote_retention_days * 86400,))
