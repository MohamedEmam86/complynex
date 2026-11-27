"""Carbon batch 2: site checklist, calculation explanation, uncertainty, schedule vs reduction (pure functions)."""
from datetime import date

import pytest

from carbon import assist as X
from carbon.engine import compute_target_progress

M1, M2, M3 = date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1)


def _e(i, code, m, status='measured', site=1, scope='scope2', t=1.0, **kw):
    return dict(id=i, factor_code=code, activity_month=m, data_status=status, site_id=site, scope=scope, tco2e=t,
                activity=code, **kw)


class TestChecklist:
    def test_states_and_coverage(self):
        cur = [_e(1, 'ELEC', M1), _e(2, 'ELEC', M2), _e(3, 'GAS', M1, 'not_applicable', scope='scope1', notes='no gas'),
               _e(4, 'GAS', M2, 'zero_documented', scope='scope1')]
        ev = {1: True, 2: False, 3: False, 4: True}
        r = X.site_checklist(1, cur, [], [M1, M2, M3], lambda e: ev[e['id']])
        cells = {(row['code'], c['month']): c['state'] for row in r['rows'] for c in row['cells']}
        assert cells[('ELEC', M1)] == 'done' and cells[('ELEC', M2)] == 'no_evidence' and cells[('ELEC', M3)] == 'missing'
        assert cells[('GAS', M1)] == 'not_applicable' and cells[('GAS', M2)] == 'zero' and cells[('GAS', M3)] == 'missing'
        assert (r['done'], r['total']) == (3, 6) and r['coverage_pct'] == 50.0

    def test_expected_from_previous_period_and_other_sites_ignored(self):
        prev = [_e(9, 'DIESEL', date(2025, 5, 1), scope='scope1')]
        r = X.site_checklist(1, [_e(1, 'ELEC', M1, site=2)], prev, [M1], lambda e: True)
        assert [row['code'] for row in r['rows']] == ['DIESEL'] and r['rows'][0]['cells'][0]['state'] == 'missing'

    def test_months_stop_today(self):
        assert X.month_list(date(2026, 1, 1), date(2026, 12, 31), today=date(2026, 3, 15)) == [M1, M2, M3]


def test_explain_recomputes_the_stored_figure():
    e = {'quantity': 751300.0, 'unit': 'kWh', 'quantity_raw': 751.3, 'unit_raw': 'MWh', 'factor_kgco2e_used': 0.38086,
         'boundary_share': 1, 'tco2e': 286.140118, 'scope': 'scope2', 'basis': 'location', 'factor_code': 'EG_GRID'}
    x = X.explain_entry(e, coverage={'consumed': 751300, 'covered': 0})
    assert x['matches'] and [s['key'] for s in x['steps']] == ['record', 'convert', 'factor', 'gross', 'share', 'scope2']
    assert x['steps'][1]['ratio'] == 1000
    bad = X.explain_entry(dict(e, tco2e=290.0))
    assert not bad['matches']


class TestUncertainty:
    def test_product_rule(self):          # Q9: 3 % and 4 % on a product -> 5 %
        assert X.combine_product(3, 4) == pytest.approx(5.0)

    def test_independent_sources_and_shared_factor(self):
        rows = [_e(1, 'GRID', M1, site=1, t=100.0), _e(2, 'GRID', M1, site=2, t=100.0), _e(3, 'DIESEL', M1, scope='scope1', t=100.0)]
        a = {'GRID': {'activity_pct': 0, 'factor_pct': 10, 'note': 'x'}, 'DIESEL': {'activity_pct': 0, 'factor_pct': 10, 'note': 'y'}}
        u = X.uncertainty(rows, a, lambda e: True)
        # GRID is one correlated source of 200 t at 10 % (= 20 t), DIESEL 100 t at 10 % (= 10 t): sqrt(400+100)=22.36
        assert u['absolute_tco2e'] == pytest.approx(22.361, abs=1e-3) and u['pct'] == pytest.approx(7.45, abs=0.01)
        assert u['dominant']['code'] == 'GRID' and u['band'] == 'good' and u['defaults_used'] == 0

    def test_defaults_and_exclusions(self):
        rows = [_e(1, 'GRID', M1, t=50.0), _e(2, 'REC', M1, t=0.0, basis='market'), _e(3, 'R22', M1, scope='scope1', t=9.0,
                                                                                    reported_separately=True)]
        u = X.uncertainty(rows, {}, lambda e: False)
        assert [s['code'] for s in u['sources']] == ['GRID'] and u['sources'][0]['activity_pct'] == 20.0
        assert u['defaults_used'] == 1


def test_schedule_is_not_the_same_as_reduction():
    p = compute_target_progress(2026, 1000, 950, 50, 2030, current_year=2028)
    assert p['reduced_vs_base'] is True and p['path_tco2e'] == 750.0 and p['on_schedule'] is False and p['on_track'] is False
    q = compute_target_progress(2026, 1000, 700, 50, 2030, current_year=2028)
    assert q['on_schedule'] is True
    legacy = compute_target_progress(2026, 1000, 950, 50, 2030)
    assert legacy['on_schedule'] is None and legacy['on_track'] is True


def test_top_sources():
    rows = [_e(1, 'GRID', M1, t=70.0, site_name='HQ'), _e(2, 'GRID', M2, t=30.0, site_name='HQ'), _e(3, 'DIESEL', M1, site=2, t=25.0)]
    t = X.top_sources(rows)
    assert t[0]['code'] == 'GRID' and t[0]['tco2e'] == 100.0 and t[0]['share_pct'] == 80.0
