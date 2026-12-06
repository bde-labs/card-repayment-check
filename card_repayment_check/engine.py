"""Declared Appendix M1/M2 method and 12 CFR 1026.53 checks."""
from __future__ import annotations

from decimal import Decimal, InvalidOperation, ROUND_CEILING, ROUND_FLOOR, ROUND_HALF_UP, localcontext
from typing import Any
from .schema import InputError

D = Decimal
CENT = D('0.01')
MAX_SIMULATION_MONTHS = 24000


def rounded(value: Decimal, mode: str) -> Decimal:
    quantum = D('1') if mode == 'dollar' else CENT
    try:
        return value.quantize(quantum, rounding=ROUND_HALF_UP)
    except InvalidOperation:
        with localcontext() as ctx:
            ctx.prec = max(34, value.adjusted() + 6)
            ctx.rounding = ROUND_HALF_UP
            return value.quantize(quantum, rounding=ROUND_HALF_UP)


def precision(value: Decimal, mode: str) -> bool:
    places = 0 if mode == 'dollar' else 2
    _, digits, exp = value.as_tuple()
    if not isinstance(exp, int):
        return False
    if exp >= -places:
        return True
    excess = -exp - places
    return not any(digits[-excess:])


def total36_range(pay: Decimal, computed: Decimal, mode: str) -> tuple[Decimal, Decimal] | None:
    """Return the disclosed total36 values allowed for a stated pay36.

    An issuer may use its own 36-month payment within 10% of the computed
    cent amount. With cent rounding the stated pay36 is that amount. With
    whole-dollar rounding the cents are hidden: any cent amount that rounds
    to the stated dollar may lie behind it, also when the stated dollar
    equals the computed one, and total36 is 36 times that hidden amount,
    rounded. Return None when no cent amount within 10% of the computed
    amount gives the stated pay36.
    """
    with localcontext() as ctx:
        ctx.prec = max(34, max(pay.adjusted(), computed.adjusted()) + 8)
        tolerance = computed * D('0.10')
        floor = (computed - tolerance).quantize(CENT, rounding=ROUND_CEILING)
        ceiling = (computed + tolerance).quantize(CENT, rounding=ROUND_FLOOR)
        if mode == 'dollar':
            low, high = max(pay - D('0.50'), floor), min(pay + D('0.49'), ceiling)
        else:
            low = high = pay
        if not floor <= low <= high <= ceiling:
            return None
        low, high = low * 36, high * 36
    # A one-cent step changes 36 * amount by 0.36, so every whole dollar
    # between the two ends is reachable.
    return rounded(low, mode), rounded(high, mode)


def years(months: int) -> int:
    return int((D(months) / 12).quantize(D('1'), rounding=ROUND_HALF_UP))


def display(months: int) -> str:
    return '1 month' if months == 1 else f'{months} months' if months < 24 else f'{years(months)} years'


def _pvaf36(periodic: Decimal, total: Decimal) -> Decimal:
    """Compute the 36-month present value annuity factor without cancellation."""
    if periodic == 0:
        return D(36)
    with localcontext() as ctx:
        ctx.prec = max(60, total.adjusted() + 20)
        ctx.rounding = ROUND_HALF_UP
        inv = D(1) / (D(1) + periodic)
        term = D(1)
        pvaf = D(0)
        for _ in range(36):
            term *= inv
            pvaf += term
        return pvaf


def _diverging_suffix(prev_amounts: list[Decimal], amounts: list[Decimal], rates: list[Decimal], pct: Decimal, floor: Decimal) -> bool:
    """Return True when a high-rate suffix can never amortize under fixed rates."""
    active = sorted((i for i, a in enumerate(amounts) if a > 0), key=lambda i: (rates[i], i))
    for j in range(len(active)):
        suffix = active[j:]
        min_apr = rates[suffix[0]]
        if min_apr <= pct * 12:
            continue
        prev_suffix = sum((prev_amounts[i] for i in suffix), D(0))
        suffix_total = sum((amounts[i] for i in suffix), D(0))
        if suffix_total < prev_suffix:
            continue
        with localcontext() as ctx:
            ctx.prec = max(50, suffix_total.adjusted() + 12)
            min_interest = suffix_total * min_apr / 12 - D('0.005') * len(suffix)
            max_payment = max(suffix_total * pct + D('0.005'), floor)
            if min_interest > max_payment:
                return True
    return False


def compute(r: dict[str, Any]) -> dict[str, Any]:
    with localcontext() as ctx:
        ctx.prec = 34
        ctx.rounding = ROUND_HALF_UP
        if r['method']['days_per_month'] == '365/12':
            days, year_days = D(365) / 12, D(365)
        else:
            days, year_days = D(30), D(360)

        def rate(apr: Decimal) -> Decimal:
            return apr / year_days * days

        bs: list[dict[str, Any]] = r['balances']
        initial_total: Decimal = sum((b['balance'] for b in bs), D(0))
        total: Decimal = initial_total
        with localcontext() as pay_ctx:
            pay_ctx.prec = max(60, initial_total.adjusted() + 20)
            pay_ctx.rounding = ROUND_HALF_UP
            if r['method']['days_per_month'] == '365/12':
                pay_days, pay_year_days = D(365) / 12, D(365)
            else:
                pay_days, pay_year_days = D(30), D(360)
            weighted = D(0)
            for b in bs:
                p = b['promo']
                if p:
                    k = D(min(p['last_month'], 36)) / 36
                    effective = (k * p['apr'] + (1 - k) * p['then_apr']) / pay_year_days * pay_days
                else:
                    effective = b['apr'] / pay_year_days * pay_days
                weighted += b['balance'] * effective
            periodic = weighted / total
            pvaf = _pvaf36(periodic, total)
            pay = rounded(total / pvaf, 'cent')
        amounts: list[Decimal] = [b['balance'] for b in bs]
        paid = D(0)
        max_pmt = D(0)
        never, month = False, 0
        seen_states: set[tuple[Decimal, ...]] = set()
        pct = r['min_payment']['pct']
        floor = r['min_payment']['floor']
        while total > 0:
            month += 1
            if month > MAX_SIMULATION_MONTHS:
                raise InputError('amortization exceeds supported simulation horizon')
            rates: list[Decimal] = []
            switched = True
            for b in bs:
                p = b['promo']
                switch = bool(p) and (month >= p['last_month'] if r['method']['promo_switch'] == 'from_expiry_month' else month > p['last_month'])
                if p and not switch:
                    switched = False
                rates.append(p['then_apr'] if switch else b['apr'])
            if switched and all(apr == 0 for apr in rates) and pct == 0:
                if floor == 0:
                    never = True
                    break
                quot, rem = divmod(total, floor)
                month += int(quot) + (1 if rem > 0 else 0) - 1
                paid += total
                max_pmt = max(max_pmt, min(floor, total))
                total = D(0)
                break
            prev_amounts = amounts
            if switched:
                seen_states.add(tuple(prev_amounts))
            pmt = max(rounded(pct * total, 'cent'), floor)
            amounts = [rounded(amount * (1 + rate(apr)), 'cent') for amount, apr in zip(amounts, rates)]
            with_interest: Decimal = sum(amounts, D(0))
            if pmt >= with_interest:
                pmt = with_interest
                amounts = [D(0)] * len(bs)
            else:
                left = pmt
                for i in sorted(range(len(bs)), key=lambda i: (rates[i], i)):
                    applied = min(left, amounts[i])
                    amounts[i] -= applied
                    left -= applied
            paid += pmt
            max_pmt = max(max_pmt, pmt)
            new_total: Decimal = sum(amounts, D(0))
            if switched and new_total > 0:
                prev_active = sum(1 for a in prev_amounts if a > 0)
                if (tuple(amounts) in seen_states
                        or (prev_active == 1 and new_total >= total and all(precision(a, 'cent') for a in prev_amounts))
                        or _diverging_suffix(prev_amounts, amounts, rates, pct, floor)):
                    never = True
                    break
            total = new_total
        return {'never': never, 'months': None if never else month, 'display': 'never' if never else display(month),
                'total_cost': paid, 'pay36': pay, 'total36': pay * 36,
                'initial_total': initial_total, 'max_pmt': max_pmt}


def check(r: dict[str, Any]) -> list[dict[str, Any]]:
    with localcontext() as ctx:
        ctx.prec = 34
        ctx.rounding = ROUND_HALF_UP
        return _check(r)


def _check(r: dict[str, Any]) -> list[dict[str, Any]]:
    c, s = compute(r), r['stated']
    findings: list[dict[str, Any]] = []

    def add(check_id: str, message: str, expected: Any, stated: Any) -> None:
        findings.append({'check_id': check_id, 'severity': 'error', 'message': message, 'expected': expected, 'stated': stated})

    def fmt(v: Any) -> str:
        return str(v)

    mode: str = s['rounding']
    exp_pay, exp_total = rounded(c['pay36'], mode), rounded(c['total36'], mode)
    exp_min = rounded(c['total_cost'], mode)
    months_ok = False
    if not c['never'] and not s['never']:
        sm, cm = s['months'], c['months']
        months_ok = abs(sm - cm) <= 2 or (cm >= 24 and sm >= 24 and years(sm) == years(cm) and s['display'] == c['display'])
    disclosed_months = s['months'] if months_ok else c['months']
    skip = False if c['never'] else disclosed_months < 24 or years(disclosed_months) <= 3 or exp_pay < r['cycle_min_payment']
    if c['never'] != s['never']:
        expected = 'never' if c['never'] else f"{c['months']} months"
        stated = 'never' if s['never'] else f"{s['months']} months"
        add('min-payment-estimate', f'repayment status mismatch (expected {expected}, stated {stated})', expected, stated)
    elif c['never']:
        if s['total_cost'] is not None:
            add('min-payment-estimate', f"total_cost must be null (expected null, stated {s['total_cost']})", None, fmt(s['total_cost']))
    else:
        sm, cm = s['months'], c['months']
        if not months_ok:
            expected, stated = f'{cm} months / {c["display"]}', f'{sm} months / {s["display"]}'
            add('min-payment-estimate', f'repayment estimate outside 2-month and displayed-year tolerance (expected {expected}, stated {stated})', expected, stated)
        v = s['total_cost']
        min_principal = rounded(c['initial_total'], mode)
        if sm == cm or not months_ok:
            cost_ok = v == exp_min
        else:
            cost_tol = rounded(max(D(abs(sm - cm)) * c['max_pmt'] * D('1.25'), D('1') if mode == 'dollar' else CENT), mode)
            cost_ok = v is not None and v >= min_principal and abs(v - exp_min) <= cost_tol
        if v is None or not precision(v, mode) or not cost_ok:
            add('min-payment-estimate', f'total_cost mismatch or invalid precision (expected {exp_min}, stated {v})', fmt(exp_min), None if v is None else fmt(v))
    if c['never']:
        if s['display'] != 'never':
            add('display-and-skip', f"display mismatch for never-pays-off account (expected 'never', stated {s['display']!r})", 'never', s['display'])
        if s['pay36'] is None:
            add('display-and-skip', 'pay36 required (expected non-null, stated null)', 'non-null', None)
        if s['total36'] is None:
            add('display-and-skip', 'total36 required (expected non-null, stated null)', 'non-null', None)
        if s['savings36'] is not None:
            add('display-and-skip', f"savings36 must be null (expected null, stated {s['savings36']})", None, fmt(s['savings36']))
    else:
        expected_display = display(s['months']) if s['months'] is not None else c['display']
        if s['display'] != expected_display:
            add('display-and-skip', f"display mismatch (expected {expected_display!r}, stated {s['display']!r})", expected_display, s['display'])
        keys = ('pay36', 'total36', 'savings36')
        wrong = [k for k in keys if (s[k] is not None) == skip]
        if wrong:
            kind = 'absent' if skip else 'present'
            state = 'non-null' if skip else 'null'
            add('display-and-skip', f"36-month block must be {kind} (expected all {'null' if skip else 'non-null'}, stated {state}: {', '.join(wrong)})", 'all null' if skip else 'all non-null', wrong)
    if c['never'] or not skip:
        pay = s['pay36']
        allowed = total36_range(pay, c['pay36'], mode) if pay is not None else None
        within = allowed is not None
        if pay is not None:
            if not precision(pay, mode):
                add('pay36', f'pay36 invalid precision (expected {mode}, stated {pay})', mode, fmt(pay))
            if not within:
                add('pay36', f'pay36 outside 10% tolerance (expected {exp_pay}, stated {pay})', fmt(exp_pay), fmt(pay))
        total = s['total36']
        low, high = allowed or (exp_total, exp_total)
        target = str(low) if low == high else f'{low} to {high}'
        if total is not None and (not precision(total, mode) or not low <= total <= high):
            add('pay36', f'total36 mismatch or invalid precision (expected {target}, stated {total})', target, fmt(total))
        savings = s['savings36']
        if not c['never'] and savings is not None:
            target_savings = s['total_cost'] - total if s['total_cost'] is not None and total is not None else None
            if not precision(savings, mode) or target_savings is None or savings != target_savings or (s['months'] == c['months'] and total is not None and savings != exp_min - total):
                expected = target_savings if target_savings is not None else 'available total_cost and total36'
                add('pay36', f'savings36 mismatch (expected {expected}, stated {savings})', fmt(expected), fmt(savings))
    if r['payment'] is not None:
        bs = r['balances']
        allocatable = min(max(D('0.00'), r['payment']['amount'] - r['cycle_min_payment']), sum((b['balance'] for b in bs), D(0)))
        actual: dict[str, Decimal] = {b['id']: D('0.00') for b in bs}
        if s['allocation'] is not None:
            actual.update({a['balance']: a['amount'] for a in s['allocation']})
        expected_alloc: dict[str, Decimal] = {b['id']: D('0.00') for b in bs}

        def tier(b: dict[str, Any]) -> int:
            d = b['deferred_interest']
            return 0 if d and d['months_left'] in (1, 2) else 1

        ordered = sorted(bs, key=lambda b: (tier(b), -b['apr']))
        left = allocatable
        groups: dict[tuple[int, Decimal], list[dict[str, Any]]] = {}
        for b in ordered:
            amount = min(left, b['balance'])
            expected_alloc[b['id']] = amount
            left -= amount
            groups.setdefault((tier(b), b['apr']), []).append(b)
        invalid = (allocatable > 0 and s['allocation'] is None) or sum(actual.values(), D(0)) != allocatable or any(actual[b['id']] > b['balance'] for b in bs)
        invalid = invalid or any(sum((actual[b['id']] for b in group), D(0)) != sum((expected_alloc[b['id']] for b in group), D(0)) for group in groups.values())
        if invalid:
            e = {k: f'{v:.2f}' for k, v in expected_alloc.items()}
            a = {k: f'{v:.2f}' for k, v in actual.items()}
            add('allocation', f'excess payment allocation violates 1026.53 (expected {e}, stated {a})', e, a)
    return findings
