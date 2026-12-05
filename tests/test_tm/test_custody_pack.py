"""Custody pack scenarios, sector profiles (upload columns -> attributes, XLSX template) and access packages:
pure tests, no database."""
import io
from datetime import datetime, timedelta

import pytest

from aml import tm_engine as E
from aml import tm_profiles as TP

T0 = datetime(2026, 11, 1, 10, 0, 0)
_id = [0]


def tx(cust, days=0, amount=10000, ttype='DIVIDEND_PAYOUT', attrs=None, **kw):
    _id[0] += 1
    d = dict(id=_id[0], customer_id=cust, amount=amount, transaction_type=ttype, currency='EGP',
             transaction_date=(T0 + timedelta(days=days)).strftime('%Y-%m-%d %H:%M:%S'), attributes=attrs or {})
    d.update(kw)
    return d


def run(code, txs, target, **rule_kw):
    import packs.custody_tm  # noqa: F401  (registers the rules)
    r = {'id': 1, 'rule_code': code, 'version': 1}
    r.update(rule_kw)
    return E.evaluate(r, target, E.History(txs), {}, E.Context())


def test_payout_to_someone_else():
    t = tx(1, attrs={'payout_to_owner': 'N', 'beneficiary_name': 'X'})
    assert run('CUS01', [t], t, threshold_value=0)
    own = tx(1, attrs={'payout_to_owner': 'Y'})
    assert not run('CUS01', [own], own, threshold_value=0)
    unknown = tx(1)                                   # field not given: no alert (no guess)
    assert not run('CUS01', [unknown], unknown, threshold_value=0)


@pytest.mark.parametrize('changed_days_before,fires', [(5, True), (30, True), (31, False), (-1, False)])
def test_bank_account_changed_before_payout(changed_days_before, fires):
    changed = (T0 - timedelta(days=changed_days_before)).strftime('%Y-%m-%d')
    t = tx(2, attrs={'bank_account_changed_date': changed})
    assert bool(run('CUS02', [t], t, threshold_value=0, time_period_days=30)) is fires


def test_frequent_transfers_between_custodians():
    moves = [tx(3, days=i * 10, ttype='SECURITIES_TRANSFER_OUT' if i % 2 else 'SECURITIES_TRANSFER_IN')
             for i in range(3)]
    assert run('CUS03', moves, moves[-1], threshold_value=3, time_period_days=90)
    assert not run('CUS03', moves[:2], moves[1], threshold_value=3, time_period_days=90)


@pytest.mark.parametrize('rel,fires', [('SPOUSE', False), ('GRANDCHILD', False), ('none', True), ('', True),
                                       ('Other relative', True)])
def test_off_market_transfer_relationship(rel, fires):
    t = tx(4, ttype='OFF_MARKET_TRANSFER_OUT', attrs={'relationship': rel})
    assert bool(run('CUS04', [t], t, threshold_value=0)) is fires


def test_third_party_deposit():
    t = tx(5, ttype='CASH_DEPOSIT', attrs={'depositor_is_owner': 'N', 'relationship': 'NONE'})
    assert run('CUS05', [t], t, threshold_value=0)
    rel = tx(5, ttype='CASH_DEPOSIT', attrs={'depositor_is_owner': 'N', 'relationship': 'PARENT'})
    assert not run('CUS05', [rel], rel, threshold_value=0)


@pytest.mark.parametrize('years,fires', [(4, False), (6, True)])
def test_power_of_attorney_age(years, fires):
    issued = (T0 - timedelta(days=int(years * 365.25))).strftime('%Y-%m-%d')
    t = tx(6, ttype='SECURITIES_SALE', attrs={'via_power_of_attorney': 'Y', 'poa_date': issued})
    assert bool(run('CUS06', [t], t, threshold_value=5)) is fires
    nodate = tx(6, ttype='SECURITIES_SALE', attrs={'via_power_of_attorney': 'Y'})
    assert run('CUS06', [nodate], nodate, threshold_value=5)


def test_minor_account_without_court_approval():
    t = tx(7, ttype='SECURITIES_SALE', attrs={'is_minor_account': 'Y'})
    assert run('CUS07', [t], t, threshold_value=0)
    ok = tx(7, ttype='SECURITIES_SALE', attrs={'is_minor_account': 'Y', 'guardian_court_approval': 'Y'})
    assert not run('CUS07', [ok], ok, threshold_value=0)


def test_certificate_deposit_then_quick_sale():
    dep = tx(8, days=0, ttype='CERTIFICATE_DEPOSIT')
    sale = tx(8, days=10, ttype='SECURITIES_SALE')
    assert run('CUS08', [dep, sale], sale, threshold_value=0, time_period_days=30)
    late = tx(8, days=45, ttype='SECURITIES_SALE')
    assert not run('CUS08', [dep, late], late, threshold_value=0, time_period_days=30)


def test_reactivated_dormant_account():
    t = tx(9, amount=200000, ttype='SALE_PROCEEDS_PAYOUT', attrs={'reactivation_date': (T0 - timedelta(days=3)).strftime('%Y-%m-%d')})
    assert run('CUS09', [t], t, threshold_value=100000, time_period_days=30)
    assert not run('CUS09', [t], t, threshold_value=300000, time_period_days=30)


def test_payouts_to_many_accounts():
    pays = [tx(10, days=i, attrs={'payout_account': f'ACC{i}'}) for i in range(3)]
    assert run('CUS10', pays, pays[-1], threshold_value=3, time_period_days=90)
    same = [tx(11, days=i, attrs={'payout_account': 'ACC'}) for i in range(3)]
    assert not run('CUS10', same, same[-1], threshold_value=3, time_period_days=90)


def test_attributes_as_json_text_are_read():
    t = tx(12, attrs=None)
    t['attributes'] = '{"payout_to_owner": "N"}'
    assert run('CUS01', [t], t, threshold_value=0)


# ---------------------------------------------------------------- sector profile
def test_profile_columns_and_cleaning():
    import packs.custody_tm  # noqa: F401
    prof = TP.get('custody')
    headers = ['customer_reference', 'Paid to the client\'s own bank account?', 'صلة الطرف الآخر بالعميل', 'poa_date',
               'الكود الموحد', 'unrelated']
    cmap = TP.column_map(prof, headers)
    assert cmap['payout_to_owner'] == headers[1]
    assert cmap['relationship'] == headers[2]
    assert cmap['investor_code'] == 'الكود الموحد'
    row = {headers[1]: 'لا', headers[2]: 'spouse', 'poa_date': '10/03/2019', 'الكود الموحد': '123', 'unrelated': 'x'}
    a = TP.attributes(prof, row, cmap)
    assert a == {'payout_to_owner': 'N', 'relationship': 'SPOUSE', 'poa_date': '2019-03-10', 'investor_code': '123'}


def test_profile_template_xlsx():
    import packs.custody_tm  # noqa: F401
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(TP.template_xlsx(TP.get('custody'))))
    head = [c.value for c in wb['transactions'][1]]
    assert head[:4] == ['customer_reference', 'customer_name', 'transaction_date', 'transaction_type']
    assert 'payout_to_owner' in head and 'poa_date' in head
    assert wb['transactions'].max_row >= 3 and 'guide' in wb.sheetnames


# ---------------------------------------------------------------- access packages
def test_package_presets_resolve_patterns(monkeypatch):
    from access import packages as P
    from access import registry as R
    import packs.sector_packages  # noqa: F401

    class _F:
        def __init__(self, k):
            self.key, self.requires = k, ()
    fake = {k: _F(k) for k in ('screening.name.view', 'screening.name.screen', 'aml.customers.view',
                               'aml.monitoring.view', 'cases.view', 'general.search')}
    monkeypatch.setattr(R, 'FEATURES', fake)
    got = P.resolve(P.PRESETS['sector_custody'].features)
    assert {'screening.name.view', 'screening.name.screen', 'aml.customers.view', 'aml.monitoring.view',
            'cases.view', 'general.search'} == got
    assert P.resolve(['lending.*']) == set()           # a module this installation lacks is left out
