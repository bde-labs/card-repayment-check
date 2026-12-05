"""Strict input validation for synthetic statements."""
from __future__ import annotations

import json
import re
from collections.abc import Sequence
from decimal import Decimal
from typing import Any


class InputError(ValueError):
    pass


def _reject_constant(value: str) -> Any:
    raise InputError('invalid JSON constant: ' + value)


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    result: dict[str, Any] = {}
    for key, value in pairs:
        if key in result:
            raise InputError('duplicate key: ' + key)
        result[key] = value
    return result


def _check_json_depth(text: str, max_depth: int = 64) -> None:
    depth = 0
    in_string = False
    escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == '\\':
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in '{[':
            depth += 1
            if depth > max_depth:
                raise InputError('JSON nesting too deep')
        elif ch in '}]':
            depth -= 1


def loads(text: str) -> Any:
    _check_json_depth(text)
    try:
        return json.loads(text, parse_float=Decimal, parse_constant=_reject_constant,
                          object_pairs_hook=_reject_duplicates)
    except RecursionError as exc:
        raise InputError('JSON nesting too deep') from exc
    except (ValueError, TypeError) as exc:
        raise InputError(str(exc)) from exc


def obj(value: Any, required: Sequence[str], optional: Sequence[str] = ()) -> dict[str, Any]:
    if type(value) is not dict or not set(required) <= value.keys() or value.keys() - set(required) - set(optional):
        raise InputError('invalid object keys')
    return value


def string(value: Any) -> str:
    if type(value) is not str or not value or value != value.strip():
        raise InputError('invalid string')
    return value


def integer(value: Any) -> int:
    if type(value) is not int or value < 1:
        raise InputError('invalid positive integer')
    return value


def number(value: Any, minimum: int | Decimal | None = None, maximum: int | Decimal | None = None) -> Decimal:
    if type(value) is int:
        result = Decimal(value)
    elif type(value) is Decimal and value.is_finite():
        result = value
    elif type(value) is str and re.fullmatch(r'[+-]?(?:\d+(?:\.\d+)?|\.\d+)', value):
        result = Decimal(value)
    else:
        raise InputError('invalid decimal')
    if (minimum is not None and result < minimum) or (maximum is not None and result > maximum):
        raise InputError('decimal out of range')
    return result


def choice(value: Any, options: Sequence[str]) -> str:
    if type(value) is not str or value not in options:
        raise InputError('invalid option')
    return value


def validate(record: Any) -> dict[str, Any]:
    r = obj(record, ('method', 'balances', 'min_payment', 'cycle_min_payment', 'stated'), ('id', 'payment')).copy()
    r['id'] = None if r.get('id') is None else string(r['id'])
    m = obj(r['method'], ('days_per_month', 'promo_switch', 'year_rounding')).copy()
    choice(m['days_per_month'], ('365/12', '30'))
    choice(m['promo_switch'], ('from_expiry_month', 'after_expiry_month'))
    choice(m['year_rounding'], ('half_up',))
    r['method'] = m
    if type(r['balances']) is not list or not 1 <= len(r['balances']) <= 3:
        raise InputError('invalid balances')
    balances, ids = [], set()
    for original in r['balances']:
        b = obj(original, ('id', 'balance', 'apr'), ('promo', 'deferred_interest')).copy()
        b['id'] = string(b['id'])
        if b['id'] in ids:
            raise InputError('duplicate balance id')
        ids.add(b['id'])
        b['balance'] = number(b['balance'], 0)
        b['apr'] = number(b['apr'], 0, 1)
        if b.get('deferred_interest') is not None:
            d = obj(b['deferred_interest'], ('months_left',)).copy()
            integer(d['months_left'])
            b['deferred_interest'] = d
        else:
            b['deferred_interest'] = None
        if b.get('promo') is not None:
            p = obj(b['promo'], ('apr', 'last_month', 'then_apr')).copy()
            p['apr'] = number(p['apr'], 0, 1)
            p['then_apr'] = number(p['then_apr'], 0, 1)
            integer(p['last_month'])
            if p['apr'] != b['apr']:
                raise InputError('promo APR mismatch')
            b['promo'] = p
        else:
            b['promo'] = None
        balances.append(b)
    if not any(b['balance'] > 0 for b in balances):
        raise InputError('zero total balance')
    r['balances'] = balances
    mp = obj(r['min_payment'], ('pct', 'floor')).copy()
    mp['pct'] = number(mp['pct'], 0, 1)
    mp['floor'] = number(mp['floor'], 0)
    r['min_payment'] = mp
    r['cycle_min_payment'] = number(r['cycle_min_payment'], 0)
    if r.get('payment') is not None:
        r['payment'] = obj(r['payment'], ('amount',)).copy()
        r['payment']['amount'] = number(r['payment']['amount'], 0)
    else:
        r['payment'] = None
    s = obj(r['stated'], ('display', 'rounding'), ('months', 'never', 'total_cost', 'pay36', 'total36', 'savings36', 'allocation')).copy()
    string(s['display'])
    choice(s['rounding'], ('dollar', 'cent'))
    s['months'] = None if s.get('months') is None else integer(s['months'])
    s['never'] = s.get('never', False)
    if type(s['never']) is not bool or (s['months'] is None) != s['never']:
        raise InputError('inconsistent repayment mode')
    for key in ('total_cost', 'pay36', 'total36', 'savings36'):
        s[key] = None if s.get(key) is None else number(s[key], None if key == 'savings36' else 0)
    if s.get('allocation') is not None:
        if r['payment'] is None or type(s['allocation']) is not list:
            raise InputError('invalid allocation')
        seen, entries = set(), []
        for item in s['allocation']:
            a = obj(item, ('balance', 'amount')).copy()
            if type(a['balance']) is not str or a['balance'] not in ids or a['balance'] in seen:
                raise InputError('invalid allocation balance')
            seen.add(a['balance'])
            a['amount'] = number(a['amount'], 0)
            if a['amount'].as_tuple().exponent < -2 and a['amount'] != a['amount'].to_integral_value():
                # Trailing zeros do not change cent precision.
                digits = a['amount'].as_tuple().digits
                fractional = -a['amount'].as_tuple().exponent - 2
                if any(digits[-fractional:]):
                    raise InputError('invalid allocation precision')
            entries.append(a)
        s['allocation'] = entries
    else:
        s['allocation'] = None
    r['stated'] = s
    return r


def parse(text: str) -> tuple[list[dict[str, Any]], bool]:
    data = loads(text)
    is_array = type(data) is list
    if is_array:
        if not data:
            raise InputError('empty array')
        return [validate(item) for item in data], True
    return [validate(data)], False
