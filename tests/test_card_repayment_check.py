import contextlib
import copy
import io
import json
import unittest
from decimal import Decimal as D
from pathlib import Path
from unittest.mock import patch

from card_repayment_check import cli
from card_repayment_check.engine import check, compute, display, rounded
from card_repayment_check.schema import InputError, loads, parse, validate


SAMPLES = json.loads(Path('samples/valid.json').read_text())


def single(amount, apr, floor='20', cycle='20', mode='cent'):
    r = copy.deepcopy(SAMPLES[2])
    r['balances'] = [{'id': 'card', 'balance': str(amount), 'apr': str(apr)}]
    r['min_payment'] = {'pct': '0.02', 'floor': floor}
    r['cycle_min_payment'] = cycle
    r['stated'] = {'months': 1, 'display': '1 month', 'rounding': mode}
    return r


def findings(r):
    return check(validate(r))


def run_cli(args):
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        status = cli.main(args)
    return status, out.getvalue(), err.getvalue()


class CardTests(unittest.TestCase):
    def assert_reference(self, r, months, cost, pay, total):
        c = compute(validate(r))
        self.assertEqual((c['months'], c['total_cost'], c['pay36'], c['total36']), (months, D(cost), D(pay), D(total)))
        return c

    def test_m2_sample_from_expiry_month(self):
        r = copy.deepcopy(SAMPLES[0])
        self.assert_reference(r, 94, '1872.38', '35.45', '1276.20')
        self.assertEqual(findings(r), [])
        r['stated'].update(rounding='cent', total_cost='1872.38', pay36='35.45', total36='1276.20', savings36='596.18')
        self.assertEqual(findings(r), [])

    def test_m2_sample_after_expiry_month(self):
        r = copy.deepcopy(SAMPLES[0]); r['method']['promo_switch'] = 'after_expiry_month'
        self.assert_reference(r, 93, '1850.02', '35.45', '1276.20')
        r['stated'].update(months=93, total_cost='1850', savings36='574')
        self.assertEqual(findings(r), [])

    def test_single_apr_reference_cases(self):
        for amount, apr, months, cost, pay, total, savings in [('1000','.18',94,'1862.18','36.15','1301.40','561'),('3000','.18',313,'9861.93','108.46','3904.56','5957'),('700','.15',47,'926.37','24.27','873.72','52')]:
            with self.subTest(amount=amount):
                r = single(amount, apr, mode='dollar')
                c = self.assert_reference(r, months, cost, pay, total)
                self.assertEqual(rounded(c['total_cost'], 'dollar') - rounded(c['total36'], 'dollar'), D(savings))

    def test_days_per_month_30(self):
        r = single(1000, '.18'); r['method']['days_per_month'] = '30'
        c = self.assert_reference(r, 94, '1862.18', '36.15', '1301.40')
        self.assertEqual(c['total_cost'] - c['total36'], D('560.78'))

    def test_skip_rules_and_month_display(self):
        for amount, apr, months, label in [(500,'.12',29,'2 years'),(400,'.12',23,'23 months'),(15,'.18',1,'1 month'),(510,'.12',30,'3 years'),(635,'.15',41,'3 years'),(645,'.15',42,'4 years')]:
            r = single(amount, apr); c = compute(validate(r))
            self.assertEqual((c['months'], c['display']), (months, label))
            r['stated'].update(months=months, display=label, total_cost=str(c['total_cost']))
            ids = [f['check_id'] for f in findings(r)]
            self.assertEqual('display-and-skip' in ids, amount == 645)
        r = copy.deepcopy(SAMPLES[2]); r['stated']['pay36'] = '16.61'
        self.assertIn('display-and-skip', [x['check_id'] for x in findings(r)])
        r = single(400, '.12'); r['stated'].update(months=23, display='2 years')
        self.assertIn('display-and-skip', [x['check_id'] for x in findings(r)])
        r = single(635, '.15'); c = compute(validate(r))
        r['stated'].update(months=42, display='4 years', total_cost=str(c['total_cost']))
        self.assertIn('display-and-skip', [x['check_id'] for x in findings(r)])
        r['stated'].update(pay36=str(c['pay36']), total36=str(c['total36']), savings36=str(c['total_cost'] - c['total36']))
        self.assertEqual(findings(r), [])
        r = single(645, '.15'); c = compute(validate(r))
        r['stated'].update(months=41, display='3 years', total_cost=str(c['total_cost']))
        self.assertEqual(findings(r), [])
        r['stated'].update(pay36=str(c['pay36']), total36=str(c['total36']), savings36=str(c['total_cost'] - c['total36']))
        self.assertIn('display-and-skip', [x['check_id'] for x in findings(r)])

    def test_zero_apr_and_negative_savings(self):
        r = single(1000, 0, floor='24', cycle='24'); r['min_payment']['pct'] = '0'
        self.assert_reference(r, 42, '1000', '27.78', '1000.08')
        r['stated'].update(months=42, display='4 years', total_cost='1000', pay36='27.78', total36='1000.08', savings36='-0.08')
        self.assertEqual(findings(r), [])
        for tiny_apr in ('0.00000000000000000000000000000001', '0.0000000000000000000000000000000000000001'):
            with self.subTest(apr=tiny_apr):
                r['balances'][0]['apr'] = tiny_apr
                self.assert_reference(r, 42, '1000', '27.78', '1000.08')
                self.assertEqual(findings(r), [])
        long_zero = single(2000, 0, floor='1', cycle='1'); long_zero['min_payment']['pct'] = '0'
        lc = compute(validate(long_zero))
        self.assertFalse(lc['never'])
        self.assertEqual((lc['months'], lc['total_cost']), (2000, D('2000')))

    def test_multi_balance_transient_flat_or_rising_total_still_amortizes(self):
        # Month 1 leaves total unchanged at $0.75 ($0.50 -> $0.49, $0.25 -> $0.26),
        # then lower cent-rounded interest lets the account pay off in 64 months for $1.28.
        r = copy.deepcopy(SAMPLES[2])
        r['balances'] = [
            {'id': 'low', 'balance': '0.50', 'apr': '0.12'},
            {'id': 'high', 'balance': '0.25', 'apr': '0.24'},
        ]
        r['min_payment'] = {'pct': '0', 'floor': '0.02'}
        r['cycle_min_payment'] = '0.02'
        c = compute(validate(r))
        self.assertFalse(c['never'])
        self.assertEqual((c['months'], c['total_cost'], c['display']), (64, D('1.28'), '5 years'))
        r['stated'] = {
            'display': '5 years', 'rounding': 'cent', 'months': 64, 'never': False,
            'total_cost': '1.28', 'pay36': str(c['pay36']), 'total36': str(c['total36']),
            'savings36': str(D('1.28') - c['total36']),
        }
        self.assertEqual(findings(r), [])
        # Account that transiently grows before converging to a stationary cycle
        # (a0 pays off, leaving a1=$0.59 where $0.01 interest == $0.01 payment)
        # is detected via cycle tracking rather than hitting the simulation horizon.
        r2 = copy.deepcopy(r)
        r2['balances'] = [
            {'id': 'a', 'balance': '0.25', 'apr': '0.24'},
            {'id': 'b', 'balance': '0.25', 'apr': '0.24'},
        ]
        r2['min_payment'] = {'pct': '0.025', 'floor': '0'}
        c2 = compute(validate(r2))
        self.assertTrue(c2['never'])
        self.assertIsNone(c2['months'])
        # Genuinely non-amortizing multi-balance account still reports never=True.
        r3 = copy.deepcopy(r)
        r3['balances'] = [
            {'id': 'low', 'balance': '100', 'apr': '0.12'},
            {'id': 'high', 'balance': '5000', 'apr': '0.2499'},
        ]
        r3['min_payment'] = {'pct': '0.02', 'floor': '35'}
        c3 = compute(validate(r3))
        self.assertTrue(c3['never'])
        self.assertIsNone(c3['months'])
        # Exact stationary cycle where interest equals payment reports never=True.
        r4 = single(1000, '0.18', floor='0', cycle='15')
        r4['min_payment'] = {'pct': '0.015', 'floor': '0'}
        c4 = compute(validate(r4))
        self.assertTrue(c4['never'])
        self.assertIsNone(c4['months'])

    def test_tolerances_months_and_pay36(self):
        r = single(1000, '.18'); r['stated'].update(months=94, display='8 years', total_cost='1862.18', pay36='36.15', total36='1301.40', savings36='560.78')
        for month in (96,100):
            r['stated']['months'] = month; self.assertEqual(findings(r), [])
        bad_cost = copy.deepcopy(r); bad_cost['stated'].update(months=96, total_cost='0', savings36='-1301.40')
        self.assertIn('min-payment-estimate', [x['check_id'] for x in findings(bad_cost)])
        r['stated'].update(months=110, display='9 years')
        self.assertIn('min-payment-estimate', [x['check_id'] for x in findings(r)])
        r = copy.deepcopy(SAMPLES[0]); r['stated'].update(rounding='cent', total_cost='1872.38', pay36='38.00', total36='1368.00', savings36='504.38')
        self.assertEqual(findings(r), [])
        for key, value in [('pay36','39.00'),('total36','1367.00'),('savings36','1')]:
            q = copy.deepcopy(r); q['stated'][key] = value
            self.assertIn('pay36', [x['check_id'] for x in findings(q)])
        r = copy.deepcopy(SAMPLES[1]); r['stated']['savings36'] = '53'
        self.assertIn('pay36', [x['check_id'] for x in findings(r)])
        r['stated']['pay36'] = '24.27'
        self.assertIn('pay36', [x['check_id'] for x in findings(r)])

    def test_whole_dollar_total36_keeps_hidden_cents(self):
        # Computed pay36 is 35.45 (disclosed $35). A tolerant alternative of
        # 35.55 is disclosed as $36, and its total36 is 36 * 35.55 = 1279.80,
        # disclosed as $1,280.
        base = copy.deepcopy(SAMPLES[0])
        self.assertEqual((base['stated']['rounding'], compute(validate(base))['pay36']), ('dollar', D('35.45')))
        def stated(pay, total):
            r = copy.deepcopy(base)
            r['stated'].update(pay36=pay, total36=total, savings36=str(D(r['stated']['total_cost']) - D(total)))
            return r
        for pay, total in [('36', '1280'), ('36', '1278'), ('36', '1296'), ('36', '1314'), ('32', '1149'), ('32', '1170'), ('38', '1350'), ('38', '1386')]:
            self.assertEqual(findings(stated(pay, total)), [], (pay, total))
        for pay, total, expected in [('36', '1277', '1278 to 1314'), ('36', '1315', '1278 to 1314'), ('32', '1148', '1149 to 1170'), ('38', '1387', '1350 to 1386')]:
            f, = findings(stated(pay, total))
            self.assertEqual((f['check_id'], f['expected'], f['stated']), ('pay36', expected, total))
        fs = findings(stated('36', '1280.5'))
        self.assertTrue(any(f['message'].startswith('total36 mismatch or invalid precision') for f in fs), fs)

    def test_whole_dollar_pay36_needs_a_tolerant_hidden_amount(self):
        # Computed pay36 is 9.50 (disclosed $10). A stated $11 passes a 10%
        # test on the rounded dollars, but every cent amount that rounds to
        # $11 (10.50 or more) is above the 10% limit (10.45).
        r = single('262.64', '.18', floor='1', cycle='1', mode='dollar')
        c = compute(validate(r))
        self.assertEqual((c['pay36'], c['total36'], c['display']), (D('9.50'), D('342.00'), '35 years'))
        r['stated'].update(months=c['months'], display=c['display'], total_cost='943')
        def stated(pay, total):
            q = copy.deepcopy(r)
            q['stated'].update(pay36=pay, total36=total, savings36=str(D('943') - D(total)))
            return q
        fs = findings(stated('11', '342'))
        self.assertIn(('pay36', '10', '11'), [(f['check_id'], f['expected'], f['stated']) for f in fs])
        self.assertEqual(findings(stated('10', '342')), [])
        self.assertEqual(findings(stated('10', '376')), [])
        self.assertIn('pay36', [f['check_id'] for f in findings(stated('10', '377'))])

    def test_whole_dollar_hidden_cents_when_pay36_matches(self):
        # Computed pay36 is 35.45 (disclosed $35). $35 may also hide 34.50,
        # whose total36 is 1242.
        base = copy.deepcopy(SAMPLES[0])
        def stated(total):
            q = copy.deepcopy(base)
            q['stated'].update(pay36='35', total36=total, savings36=str(D(q['stated']['total_cost']) - D(total)))
            return q
        for total in ('1242', '1276', '1278'):
            self.assertEqual(findings(stated(total)), [], total)
        for total in ('1241', '1279'):
            f, = findings(stated(total))
            self.assertEqual((f['check_id'], f['expected']), ('pay36', '1242 to 1278'))

    def test_never_pays_off_branch_and_mode_mismatches(self):
        r = copy.deepcopy(SAMPLES[3]); self.assertTrue(compute(validate(r))['never']); self.assertEqual(findings(r), [])
        r['stated'].update(never=False, months=120, display='10 years')
        self.assertEqual([f['check_id'] for f in findings(r)], ['min-payment-estimate','display-and-skip'])
        r = copy.deepcopy(SAMPLES[0]); r['stated'].update(never=True, months=None, display='never')
        self.assertEqual([f['check_id'] for f in findings(r)], ['min-payment-estimate', 'display-and-skip'])
        r = copy.deepcopy(SAMPLES[3]); r['stated'].update(pay36=None, total_cost='1', savings36='1')
        self.assertEqual(len(findings(r)), 3)
        r = copy.deepcopy(SAMPLES[3]); del r['stated']['total36']
        fs = findings(r)
        self.assertEqual([(f['check_id'], f['expected'], f['stated']) for f in fs], [('display-and-skip', 'non-null', None)])
        self.assertIn('total36 required', fs[0]['message'])
        with patch.object(Path, 'read_text', return_value=json.dumps(r)):
            self.assertEqual(run_cli(['missing_total36.json'])[0], 1)
        r = copy.deepcopy(SAMPLES[3]); r['stated'].update(pay36=None, total36=None)
        self.assertEqual(
            [f['message'] for f in findings(r)],
            ['pay36 required (expected non-null, stated null)', 'total36 required (expected non-null, stated null)'],
        )

    def test_allocation_1026_53_all_branches(self):
        r = copy.deepcopy(SAMPLES[4])
        r['balances'][0].update(apr='0', deferred_interest=None)
        r['stated']['allocation'] = [{'balance':'high','amount':'500'}, {'balance':'mid','amount':'25'}]
        self.assertNotIn('allocation', [f['check_id'] for f in findings(r)])
        r = copy.deepcopy(SAMPLES[4]); self.assertEqual(findings(r), [])
        r['balances'][0]['deferred_interest']['months_left'] = 3
        r['stated']['allocation'] = [{'balance':'high','amount':'500'}, {'balance':'mid','amount':'25'}]
        self.assertEqual(findings(r), [])
        for allocation in ([{'balance':'mid','amount':'525'}], None):
            r['stated']['allocation'] = allocation
            self.assertIn('allocation', [f['check_id'] for f in findings(r)])
        r['payment']['amount'] = '75'; r['stated']['allocation'] = [{'balance':'mid','amount':'1'}]
        self.assertIn('allocation', [f['check_id'] for f in findings(r)])
        r['balances'][1]['apr'] = r['balances'][2]['apr']; r['payment']['amount'] = '600'
        r['stated']['allocation'] = [{'balance':'high','amount':'200'}, {'balance':'mid','amount':'325'}]
        self.assertNotIn('allocation', [f['check_id'] for f in findings(r)])
        r['payment']['amount'] = '10000'; r['stated']['allocation'] = [{'balance':b['id'], 'amount':b['balance']} for b in r['balances']]
        self.assertNotIn('allocation', [f['check_id'] for f in findings(r)])

    def test_fail_closed_schema_and_validation_exit2(self):
        base = copy.deepcopy(SAMPLES[0])
        for path in [('method',),('balances',),('min_payment',),('cycle_min_payment',),('stated',),('method','days_per_month'),('method','promo_switch'),('method','year_rounding'),('stated','display'),('stated','rounding')]:
            r = copy.deepcopy(base); obj = r
            for key in path[:-1]: obj = obj[key]
            del obj[path[-1]]
            with self.subTest(path=path), self.assertRaises(InputError): validate(r)
        cases = []
        def change(fn):
            r = copy.deepcopy(base); fn(r); cases.append(r)
        change(lambda r: r.update(extra=1))
        change(lambda r: r['balances'][0].update(balance='-1'))
        change(lambda r: r['balances'][0].update(apr='2'))
        change(lambda r: r['min_payment'].update(pct='1.1'))
        change(lambda r: r.update(balances=[]))
        change(lambda r: r['balances'].append(copy.deepcopy(r['balances'][0])))
        change(lambda r: r['balances'][0]['promo'].update(apr='.1'))
        change(lambda r: r['balances'][0].update(balance=True))
        change(lambda r: r['stated'].update(months=True))
        change(lambda r: r['stated'].update(months=D('6.0')))
        change(lambda r: r['method'].update(days_per_month='31'))
        change(lambda r: r['stated'].update(rounding='other'))
        change(lambda r: r['stated'].update(never=True))
        change(lambda r: r['stated'].update(allocation=[]))
        change(lambda r: r.update(payment={'amount':'-1'}))
        change(lambda r: r['balances'].append({'id':'fourth', 'balance':'1', 'apr':'0'}))
        change(lambda r: [b.update(balance='0') for b in r['balances']])
        change(lambda r: r['balances'][1].update(id=r['balances'][0]['id']))
        change(lambda r: r['balances'][0].update(extra=1))
        change(lambda r: r['min_payment'].update(extra=1))
        change(lambda r: r['stated'].update(extra=1))
        change(lambda r: r['balances'][0]['promo'].pop('last_month'))
        change(lambda r: r['balances'][0].pop('apr'))
        change(lambda r: r['min_payment'].pop('floor'))
        change(lambda r: r.update(payment={}))
        change(lambda r: r.update(payment={'amount':'5', 'extra':0}))
        change(lambda r: r.update(payment={'amount':'5'}) or r['stated'].update(allocation=[{'balance':'missing', 'amount':'1'}]))
        change(lambda r: r.update(payment={'amount':'5'}) or r['stated'].update(allocation=[{'balance':'promo', 'amount':'1.001'}]))
        change(lambda r: r.update(payment={'amount':'5'}) or r['stated'].update(allocation=[{'balance':'promo', 'amount':'1'}, {'balance':'promo', 'amount':'1'}]))
        change(lambda r: r['balances'][0].update(deferred_interest={'months_left':0}))
        change(lambda r: r['balances'][0].update(deferred_interest={'months_left':True}))
        change(lambda r: r['balances'][0].update(balance='1e2'))
        change(lambda r: r['balances'][0].update(balance=' 1'))
        for r in cases:
            with self.subTest(record=r), self.assertRaises(InputError): validate(r)
        for text in ('[]', '{"a":1,"a":2}', 'NaN', 'Infinity', '-Infinity'):
            with self.subTest(text=text), self.assertRaises(InputError): parse(text)
        deep = '[' * 10000 + '0' + ']' * 10000
        with self.assertRaises(InputError): parse(deep)
        with patch.object(Path, 'read_text', return_value=deep):
            status, output, error = run_cli(['nested.json'])
        self.assertEqual((status, output), (2, ''))
        self.assertIn('nesting too deep', error)
        r = single('100000000000000000000000000000000', '0', floor='100000000000000000000000000000000')
        r['stated'].update(total_cost='100000000000000000000000000000000')
        self.assertEqual(findings(r), [])
        with patch.object(Path, 'read_text', return_value=json.dumps(r)):
            self.assertEqual(run_cli(['large.json'])[:2], (0, ''))
        r34 = single('3730000000000000000000000000000', '0.18')
        # Exact unrounded 36-month payment is ...353.85498..., which rounds half-up to .85.
        self.assertEqual(compute(validate(r34))['pay36'], D('134848435348969801047938117353.85'))
        for name in ('invalid_json','negative_apr','four_balances'):
            self.assertEqual(run_cli(['tests/fixtures/'+name+'.json'])[:2], (2,''))

    def test_cli_samples_json_flags_and_atomicity(self):
        self.assertEqual(run_cli(['samples/valid.json'])[:2], (0,''))
        status, output, _ = run_cli(['--json','samples/valid.json'])
        self.assertEqual((status, json.loads(output)['summary']), (0, {'files':1,'records':5,'errors':0}))
        status, output, _ = run_cli(['--json','samples/fail.json'])
        self.assertEqual(status, 1)
        self.assertEqual([f['check_id'] for f in json.loads(output)['findings']], ['min-payment-estimate','min-payment-estimate','display-and-skip','pay36','pay36','display-and-skip','allocation'])
        for args in ([], ['--bogus'], ['--j'], ['-h'], ['missing'], ['samples'], ['samples/valid.json','tests/fixtures/negative_apr.json']):
            with self.subTest(args=args): self.assertEqual(run_cli(args)[:2], (2,''))


if __name__ == '__main__':
    unittest.main()
