"""Sector TM packs (custody, brokerage, insurance, finance): every scenario fires on its own demonstration story,
and only where expected. Pure tests, no database: the demo stories are run through the engine in memory."""
from datetime import datetime, timedelta

import pytest

from aml import tm_engine as E
from aml import tm_profiles as TP
from aml.tm_demo import _attrs

import packs.custody_tm      # noqa: F401
import packs.brokerage_tm    # noqa: F401
import packs.insurance_tm    # noqa: F401
import packs.finance_tm      # noqa: F401

NOW = datetime(2026, 12, 5, 10, 0)


def _rules_of(pack):
    import importlib
    mod = importlib.import_module(f'packs.{pack}.rules')
    return [dict(r, id=i, version=1) for i, r in enumerate(mod.RULES, 1)]


def _demo_txs(profile):
    cust = {c['ref']: i for i, c in enumerate(profile.demo['customers'], 1)}
    out = []
    for i, t in enumerate(profile.demo['transactions'], 1):
        day = NOW - timedelta(days=t['days_ago'])
        ts = day.replace(hour=t.get('hour', 10), minute=(i * 7) % 60)
        out.append({'id': i, 'customer_id': cust[t['customer']], 'transaction_type': t['type'], 'amount': t['amount'],
                    'currency': 'EGP', 'transaction_date': ts.strftime('%Y-%m-%d %H:%M:%S'),
                    'counterparty_name': t.get('counterparty_name'), 'attributes': _attrs(t.get('attrs'), day),
                    'demo_customer': t['customer']})
    return out


def _fired(profile, pack):
    txs = _demo_txs(profile)
    hist = E.History(txs)
    fired = {}
    for tx in hist.txs:
        for r in _rules_of(pack):
            if E.evaluate(r, tx, hist, {}, E.Context()):
                fired.setdefault(r['rule_code'], set()).add(tx['demo_customer'])
    return fired


@pytest.mark.parametrize('code,pack', [('custody', 'custody_tm'), ('brokerage', 'brokerage_tm'),
                                       ('insurance', 'insurance_tm'), ('finance', 'finance_tm')])
def test_every_scenario_fires_on_the_demo(code, pack):
    prof = TP.get(code)
    assert prof and prof.demo and prof.rule_codes
    fired = _fired(prof, pack)
    missing = set(prof.rule_codes) - set(fired)
    assert not missing, f'{code}: no demo story fires {sorted(missing)}'
    n = len(prof.demo['transactions'])
    assert 10 <= n <= 20, f'{code}: {n} demo transactions'


EXPECTED = {
    'custody': {'CUS01': ['C01'], 'CUS02': ['C01'], 'CUS03': ['C03'], 'CUS04': ['C02'], 'CUS05': ['C02'],
                'CUS06': ['C02'], 'CUS07': ['C04'], 'CUS08': ['C03'], 'CUS09': ['C05'], 'CUS10': ['C01']},
    'brokerage': {'BRK01': ['B01'], 'BRK02': ['B02'], 'BRK03': ['B02'], 'BRK04': ['B03'], 'BRK05': ['B03'],
                  'BRK06': ['B01'], 'BRK07': ['B02'], 'BRK08': ['B04']},
    'insurance': {'INS01': ['I01'], 'INS02': ['I01'], 'INS03': ['I02'], 'INS04': ['I01'], 'INS05': ['I01'],
                  'INS06': ['I03'], 'INS07': ['I03'], 'INS08': ['I02']},
    'finance': {'FIN01': ['F01'], 'FIN02': ['F01', 'F02'], 'FIN03': ['F02'], 'FIN04': ['F01'], 'FIN05': ['F04'],
                'FIN06': ['F03'], 'FIN07': ['F02'], 'FIN08': ['F03']},
}


@pytest.mark.parametrize('code', sorted(EXPECTED))
def test_each_story_fires_exactly_its_scenarios(code):
    got = {k: sorted(v) for k, v in _fired(TP.get(code), f'{code}_tm').items()}
    assert got == EXPECTED[code]


def test_brokerage_same_day_loss_needs_same_security():
    import packs.brokerage_tm.rules  # noqa: F401
    buy = {'id': 1, 'customer_id': 1, 'transaction_type': 'SECURITIES_PURCHASE', 'amount': 1000, 'currency': 'EGP',
           'transaction_date': '2026-12-01 10:00:00', 'attributes': {'isin': 'A', 'price': 10}}
    sell_other = {'id': 2, 'customer_id': 1, 'transaction_type': 'SECURITIES_SALE', 'amount': 800, 'currency': 'EGP',
                  'transaction_date': '2026-12-01 12:00:00', 'attributes': {'isin': 'B', 'price': 8}}
    h = E.History([buy, sell_other])
    r = {'id': 1, 'rule_code': 'BRK07', 'version': 1, 'threshold_value': 5}
    assert not E.evaluate(r, sell_other, h, {}, E.Context())
    sell_same = dict(sell_other, id=3, attributes={'isin': 'A', 'price': 8})
    h = E.History([buy, sell_same])
    assert E.evaluate(r, sell_same, h, {}, E.Context())


def test_templates_build_for_every_sector():
    import io
    from openpyxl import load_workbook
    for code in ('custody', 'brokerage', 'insurance', 'finance'):
        wb = load_workbook(io.BytesIO(TP.template_xlsx(TP.get(code))))
        assert 'guide' in wb.sheetnames and wb['transactions'].max_row >= 3
