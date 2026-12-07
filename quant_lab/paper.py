from datetime import datetime
from decimal import Decimal
import json
from zoneinfo import ZoneInfo
from .db import dumps, units
from .market import D, quote_fill, timestamp


def day_start(now, timezone):
    return datetime.fromtimestamp(now, ZoneInfo(timezone)).replace(hour=0,minute=0,second=0,microsecond=0).timestamp()


def plan(quote, probability, market, multiplier, config):
    if probability is None:
        return None
    p_yes=D(probability)
    if not p_yes.is_finite() or not 0<=p_yes<=1:
        return None
    choices = []
    for side, p in [('yes', p_yes), ('no', 1-p_yes)]:
        # Integer contract cap also prevents cheap-contract exposure explosions.
        for quantity in range(1, 21):
            try:
                fill = quote_fill(quote, side, quantity, multiplier, market['price_ranges'],
                                  config.slippage_reserve_per_contract)
            except ValueError:
                break
            if D(fill['risk']) > D(config.max_trade_risk):
                break
            ev = quantity*p - D(fill['risk'])
            if ev > quantity*D(config.minimum_edge):
                fill.update(ev=str(ev), multiplier=str(multiplier))
                choices.append(fill)
    return max(choices, key=lambda f:D(f['ev'])) if choices else None


def enter(store, asset, market, quote, probability, multiplier, now, exchange_checked):
    config = store.config
    if (not 0<=now-quote['received']<=config.max_quote_age_seconds or
        not 0<=quote['received']-quote['requested']<=config.max_quote_age_seconds):
        return 'Skipped: stale or slow quote'
    if not 0<=now-exchange_checked<=15:
        return 'Skipped: exchange status is stale'
    if timestamp(market['close_time'])-now < config.entry_cutoff_seconds:
        return 'Skipped: closing window'
    fill = plan(quote, probability, market, multiplier, config)
    if fill is None:
        return 'Skipped: no positive fee-adjusted edge within $2 risk'
    quote_rows = store.rows('SELECT id FROM ql_quotes WHERE ticker=? AND at=? ORDER BY id DESC LIMIT 1',
                            (market['ticker'], quote['received']))
    fill['quote_id'] = quote_rows[0]['id'] if quote_rows else None
    fill['config'] = store.get('config_hash')
    risk = units(fill['risk'])
    with store.tx() as db:
        enabled = db.execute("SELECT value FROM ql_state WHERE key='enabled'").fetchone()
        if not enabled or enabled['value'] != 'true':
            return 'Collection only: paper entries paused'
        if db.execute('SELECT 1 FROM ql_trades WHERE ticker=?', (market['ticker'],)).fetchone():
            return 'Skipped: duplicate market entry'
        open_trades = db.execute("SELECT * FROM ql_trades WHERE state='open'").fetchall()
        if any(t['asset']==asset for t in open_trades):
            return 'Skipped: asset has unsettled exposure'
        exposure = sum(units(json.loads(t['fill'])['risk']) for t in open_trades)
        research_exists=db.execute("SELECT 1 FROM sqlite_master WHERE name='ql_research_trades'").fetchone()
        if research_exists:
            research_open=db.execute("SELECT fill FROM ql_research_trades WHERE state='open'").fetchall()
            exposure+=sum(units(json.loads(t['fill'])['risk']) for t in research_open)
        if exposure+risk > units(config.max_exposure):
            return 'Skipped: aggregate exposure limit'
        losses = db.execute('SELECT COALESCE(-SUM(pnl),0) FROM ql_trades WHERE closed>=? AND pnl<0',
                            (day_start(now,config.timezone),)).fetchone()[0]
        if research_exists:
            losses+=db.execute('SELECT COALESCE(-SUM(pnl),0) FROM ql_research_trades WHERE closed>=? AND pnl<0',(day_start(now,config.timezone),)).fetchone()[0]
        if losses+exposure+risk > units(config.max_daily_loss):
            return 'Skipped: daily loss budget reserved or exhausted'
        cash = db.execute('SELECT SUM(delta) FROM ql_ledger').fetchone()[0]
        if risk>cash:
            return 'Skipped: insufficient simulated cash'
        cursor = db.execute('INSERT INTO ql_trades(ticker,asset,opened,side,quantity,fill,probability) VALUES(?,?,?,?,?,?,?)',
                            (market['ticker'],asset,now,fill['side'],fill['quantity'],dumps(fill),float(probability)))
        db.execute('INSERT INTO ql_ledger(event_key,at,delta,kind,trade_id) VALUES(?,?,?,?,?)',
                   ('entry:'+market['ticker'],now,-units(D(fill['cost'])+D(fill['fees'])),'entry',cursor.lastrowid))
    return 'Paper entry filled; holding to official settlement'


def liquidation(trade, quote):
    """Conservative executable bid mark, after estimated liquidation fees."""
    remain, value = D(trade['quantity']), D(0)
    multiplier = D(json.loads(trade['fill'])['multiplier'])
    for price, size in quote[trade['side']]:
        take = min(remain, D(size).to_integral_value(rounding='ROUND_FLOOR'))
        p = D(price)
        value += (take*p-D('.07')*multiplier*take*p*(1-p)).quantize(D('.01'),rounding='ROUND_FLOOR')
        remain -= take
        if not remain:
            return max(0,units(value))
    return None
