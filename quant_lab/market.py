"""Public GET-only exchange adapter. Never reads exchange credentials."""
from datetime import datetime, timezone
from decimal import Decimal, ROUND_CEILING, ROUND_FLOOR
import json
import re
import ssl
import time
from urllib.parse import urlencode
from urllib.request import Request, build_opener, HTTPRedirectHandler, HTTPSHandler

BASE = 'https://external-api.kalshi.com/trade-api/v2'
SERIES = {'BTC': 'KXBTC15M', 'ETH': 'KXETH15M'}
D = lambda x: Decimal(str(x))


def timestamp(value):
    dt = datetime.fromisoformat(value.replace('Z', '+00:00'))
    if dt.tzinfo is None:
        raise ValueError('Timestamp has no timezone')
    return dt.timestamp()


def iso(ts=None):
    return datetime.fromtimestamp(time.time() if ts is None else ts, timezone.utc).isoformat()


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        raise ValueError('Redirect refused')


class Kalshi:
    def __init__(self):
        self.opener = build_opener(NoRedirect(), HTTPSHandler(context=ssl.create_default_context()))

    def get(self, path, **params):
        allowed = (r'/exchange/status', r'/series/KX(?:BTC|ETH)15M', r'/series/fee_changes',
                   r'/events/fee_changes', r'/markets', r'/markets/KX(?:BTC|ETH)15M-[A-Z0-9-]+(?:/orderbook)?',
                   r'/historical/cutoff', r'/historical/markets',
                   r'/historical/markets/KX(?:BTC|ETH)15M-[A-Z0-9-]+(?:/candlesticks)?',
                   r'/series/KX(?:BTC|ETH)15M/markets/KX(?:BTC|ETH)15M-[A-Z0-9-]+/candlesticks')
        if not any(re.fullmatch(p, path) for p in allowed):
            raise ValueError('Exchange path is outside the public data allowlist')
        req = Request(BASE + path + ('?' + urlencode(params) if params else ''),
                      headers={'Accept': 'application/json', 'User-Agent': 'QuantLab-Paper/0.1'}, method='GET')
        with self.opener.open(req, timeout=5) as response:
            raw = response.read(2_000_001)
            if len(raw) > 2_000_000:
                raise ValueError('Exchange response too large')
            return json.loads(raw, parse_float=Decimal)

    def pages(self, path, key, **params):
        cursor, seen, result = '', set(), []
        for _ in range(30):
            data = self.get(path, **params, **({'cursor': cursor} if cursor else {}))
            if not isinstance(data.get(key), list):
                raise ValueError('Missing paginated data')
            result.extend(data[key])
            cursor = data.get('cursor', '')
            if not cursor:
                return result
            if cursor in seen:
                break
            seen.add(cursor)
        raise ValueError('Pagination incomplete')


def validate_market(market, series, asset, now):
    """Reject changed or ambiguous contracts; never infer UP from a ticker alone."""
    if series.get('ticker') != SERIES[asset] or series.get('frequency') != 'fifteen_min':
        raise ValueError('Unverified fifteen-minute series')
    if not re.fullmatch(SERIES[asset] + r'-[A-Z0-9-]+', market.get('ticker', '')):
        raise ValueError('Unexpected ticker')
    if market.get('market_type') != 'binary' or market.get('notional_value_dollars') != '1.0000':
        raise ValueError('Unsupported payout')
    if market.get('strike_type') != 'greater_or_equal' or market.get('floor_strike') is None:
        raise ValueError('Target is unavailable or unsupported')
    if not D(market['floor_strike']).is_finite() or D(market['floor_strike']) <= 0:
        raise ValueError('Invalid target')
    rules = market.get('rules_primary', '') + ' ' + market.get('rules_secondary', '')
    text = rules.lower()
    index = 'brti' if asset == 'BTC' else 'ethusd_rti'
    if not all(s in text for s in ('simple average', 'sixty seconds', 'cf benchmarks', 'at least', index)):
        raise ValueError('Contract averaging, equality or settlement source changed')
    if not any(s.get('name') == 'CF Benchmarks' for s in series.get('settlement_sources', [])):
        raise ValueError('Unverified settlement source')
    opened, closed = timestamp(market['open_time']), timestamp(market['close_time'])
    if abs(closed - opened - 900) > 1 or not opened <= now < closed:
        raise ValueError('Market is outside its fifteen-minute trading window')
    if market.get('status') not in ('active', 'open') or market.get('result'):
        raise ValueError('Market is not active')
    if not market.get('price_ranges'):
        raise ValueError('Missing price increments')
    return closed


def book(data, received, requested=None):
    source = data.get('orderbook_fp')
    if not isinstance(source, dict):
        raise ValueError('Missing fixed-point orderbook')
    result = {'received': received, 'requested': received if requested is None else requested}
    for side in ('yes', 'no'):
        levels = []
        for price, size in source.get(side + '_dollars', []):
            p, q = D(price), D(size)
            if not p.is_finite() or not q.is_finite() or not 0 < p < 1 or q <= 0:
                raise ValueError('Invalid depth')
            levels.append([str(p), str(q)])
        result[side] = sorted(levels, key=lambda level: D(level[0]), reverse=True)
    if not result['yes'] or not result['no']:
        raise ValueError('Two-sided depth is required')
    y, n = D(result['yes'][0][0]), D(result['no'][0][0])
    if y + n >= 1:
        raise ValueError('Crossed or locked book')
    return result


def fee_multiplier(series, series_changes, event_changes, now):
    kind, multiplier = series.get('fee_type'), series.get('fee_multiplier')
    for change in sorted(series_changes, key=lambda c: timestamp(c['scheduled_ts'])):
        if timestamp(change['scheduled_ts']) <= now:
            kind, multiplier = change['fee_type'], change['fee_multiplier']
    for change in sorted(event_changes, key=lambda c: timestamp(c['scheduled_ts'])):
        if timestamp(change['scheduled_ts']) <= now:
            kind = change.get('fee_type_override') or kind
            # A null override clears both overrides back to the series.
            if change.get('fee_multiplier_override') is None:
                kind, multiplier = series.get('fee_type'), series.get('fee_multiplier')
                for sc in sorted(series_changes, key=lambda c: timestamp(c['scheduled_ts'])):
                    if timestamp(sc['scheduled_ts']) <= now:
                        kind, multiplier = sc['fee_type'], sc['fee_multiplier']
            else:
                multiplier = change['fee_multiplier_override']
    if kind not in ('quadratic', 'quadratic_with_maker_fees'):
        raise ValueError('Unsupported fee model')
    m = D(multiplier)
    if not m.is_finite() or not 0 <= m <= 100:
        raise ValueError('Invalid fee multiplier')
    return str(m)


def quote_fill(snapshot, side, quantity, multiplier, ranges, reserve='0.01'):
    """Integer contracts, immediate depth-taking, conservative non-direct cent rounding.

    Per-fill rounding is conservatively charged without accumulator rebates.
    This overestimates rather than understates fees on multi-level fills.
    """
    remaining, cost, fees = D(quantity), D(0), D(0)
    if side not in ('yes', 'no') or quantity < 1 or int(quantity) != quantity:
        raise ValueError('Invalid paper order')
    for bid, depth in snapshot['no' if side == 'yes' else 'yes']:
        price = 1 - D(bid)
        if not any(D(r['start']) <= price <= D(r['end']) and
                   (price - D(r['start'])) % D(r['step']) == 0 for r in ranges):
            raise ValueError('Price does not match contract tick structure')
        take = min(remaining, D(depth).to_integral_value(rounding=ROUND_FLOOR))
        if take <= 0:
            continue
        notional = take * price
        model_fee = (D('0.07') * D(multiplier) * take * price * (1-price)).quantize(D('.000001'), rounding=ROUND_CEILING)
        total = (notional + model_fee).quantize(D('.01'), rounding=ROUND_CEILING)
        cost += notional
        fees += total - notional
        remaining -= take
        if not remaining:
            break
    if remaining:
        raise ValueError('Insufficient executable depth')
    cushion = D(reserve) * quantity
    return {'quantity': quantity, 'side': side, 'cost': str(cost), 'fees': str(fees),
            'reserve': str(cushion), 'risk': str(cost + fees + cushion),
            'average_price': str(cost / quantity), 'fee_version': 'quadratic-conservative-cent-v1'}
