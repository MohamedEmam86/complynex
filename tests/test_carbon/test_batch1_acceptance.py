"""Carbon batch 1 — acceptance tests (pure functions, no database).

Each test reproduces a case from the carbon implementation specification (Q1, Q3, Q5, Q6, Q7, Q10)
or a figure from the training workbook, so a later change that breaks them is caught before deploy."""

from datetime import date, timedelta

import pytest

from carbon import accounting as A
from carbon.engine import (compute_entry_emissions, compute_scope_totals, convert_quantity, regulator_declared_total,
                           threshold_status)


# ---------------------------------------------------------------- Q1 boundary
class TestBoundary:
    @pytest.mark.parametrize('gross,own,equity,control', [(2500, 49, 1225, 2500), (10000, 60, 6000, 10000)])
    def test_equity_and_control(self, gross, own, equity, control):
        ent = {'ownership_pct': own, 'operational_control': True, 'financial_control': True}
        assert gross * A.inclusion_share(ent, 'equity_share') == pytest.approx(equity)
        assert gross * A.inclusion_share(ent, 'operational_control') == control
        assert gross * A.inclusion_share(dict(ent, operational_control=False), 'operational_control') == 0


# ---------------------------------------------------------------- Q3 units
class TestUnits:
    def test_kwh_and_mwh_give_the_same_result(self):
        f = 0.38086   # kgCO2e per kWh (= 380.86 kg per MWh)
        q_kwh, err = A.to_factor_unit(751_300, 'kWh', 'kWh')
        q_mwh, err2 = A.to_factor_unit(751.3, 'MWh', 'kWh')
        assert err is None and err2 is None and q_kwh == pytest.approx(q_mwh)
        assert compute_entry_emissions(q_mwh, f) == pytest.approx(286.140118, abs=1e-6)

    def test_factor_per_mwh(self):
        q, err = A.to_factor_unit(751_300, 'kWh', 'MWh')
        assert err is None and compute_entry_emissions(q, 380.86) == pytest.approx(286.140118, abs=1e-6)

    def test_litres_against_m3_refused(self):
        q, err = A.to_factor_unit(100, 'litre', 'm3')
        assert q is None and 'm3' in err

    def test_aliases_and_mass(self):
        assert convert_quantity(1, 'tonnes', 'kg') == 1000
        assert convert_quantity(5, 'Liters', 'litre') == 5
        assert convert_quantity(1, 'km', 'passenger-km') is None


# ---------------------------------------------------------------- Q5 no double counting
def _s2(site, month, qty, unit, t, basis):
    return {'scope': 'scope2', 'site_id': site, 'activity_month': month, 'quantity': qty, 'unit': unit, 'tco2e': t,
            'basis': basis}


class TestScope2:
    M = date(2026, 1, 1)

    def test_partial_coverage(self):
        rows = [_s2(1, self.M, 100, 'MWh', 40.0, 'location'), _s2(1, self.M, 30, 'MWh', 0.0, 'market')]
        t = compute_scope_totals(rows)
        assert t['scope2_location'] == 40.0 and t['scope2_market'] == 28.0

    def test_partial_coverage_mixed_units(self):
        rows = [_s2(1, self.M, 100_000, 'kWh', 40.0, 'location'), _s2(1, self.M, 30, 'MWh', 0.0, 'market')]
        assert compute_scope_totals(rows)['scope2_market'] == 28.0

    def test_full_coverage_and_uncovered_site(self):
        rows = [_s2(1, self.M, 100, 'MWh', 40.0, 'location'), _s2(1, self.M, 100, 'MWh', 0.0, 'market'),
                _s2(2, self.M, 50, 'MWh', 20.0, 'location')]
        t = compute_scope_totals(rows)
        assert t['scope2_location'] == 60.0 and t['scope2_market'] == 20.0

    def test_over_coverage_is_critical(self):
        rows = [dict(_s2(1, self.M, 100, 'MWh', 40.0, 'location'), id=1), dict(_s2(1, self.M, 101, 'MWh', 0.0, 'market'), id=2)]
        issues = A.dq_issues(rows, date(2026, 1, 1), date(2026, 1, 31))
        assert any(i['code'] == 'over_covered' and i['severity'] == 'critical' for i in issues)

    def test_instrument_without_consumption_warns(self):
        rows = [dict(_s2(1, self.M, 30, 'MWh', 0.0, 'market'), id=1)]
        issues = A.dq_issues(rows, date(2026, 1, 1), date(2026, 1, 31))
        assert any(i['code'] == 'instrument_without_consumption' for i in issues)


# ---------------------------------------------------------------- Q6 applicability
class TestApplicability:
    TH = 100_000_000

    def test_exactly_at_the_threshold_is_out_when_strict(self):
        assert threshold_status([100_000_000, 100_000_000], self.TH, strict=True) is False
        assert threshold_status([100_000_000, 100_000_000], self.TH, strict=False) is True

    def test_one_value_above_is_enough(self):
        assert threshold_status([100_000_001, 50_000_000], self.TH, strict=True) is True
        assert threshold_status([None, 100_000_001], self.TH, strict=True) is True

    def test_below_and_missing_needs_data(self):
        assert threshold_status([60_000_000, None], self.TH, strict=True) is None

    def test_no_regulation(self):
        assert threshold_status([500_000_000, None], None) is False


# ---------------------------------------------------------------- Q7 obligation and window
class TestOffsetObligation:
    def test_twenty_percent_of_scope1_and_2_only(self):
        totals = {'scope1': 600.0, 'scope2_location': 400.0, 'scope2_market': 300.0, 'scope3': 5000.0}
        assert regulator_declared_total(totals, 'location') == 1000.0
        assert regulator_declared_total(totals, 'market') == 900.0
        required = round(regulator_declared_total(totals) * 20 / 100, 3)
        assert required == 200.0
        assert required - 150 == 50.0

    def test_window_from_submission_date(self):
        assert date(2026, 12, 1) + timedelta(days=90) == date(2027, 3, 1)


# ---------------------------------------------------------------- gases outside the basket, data status
class TestGasesAndStatus:
    def test_hcfc22_disclosed_separately(self):
        # training workbook (Sheet1): 1,285.19878025 t with R-22 inside; 965.32678025 without it.
        rows = [{'scope': 'scope1', 'tco2e': 1285.19878025 - 319.872 - 286.140118},
                {'scope': 'scope1', 'tco2e': 319.872, 'reported_separately': True},
                {'scope': 'scope2', 'tco2e': 286.140118, 'basis': 'location'}]
        t = compute_scope_totals(rows)
        assert t['total_location_based'] == pytest.approx(965.327, abs=1e-3)
        assert t['separately_reported_tco2e'] == 319.872 and t['separately_reported_count'] == 1

    def test_r407c_blend(self):
        gwp = 0.52 * 1530 + 0.25 * 3740 + 0.23 * 771
        assert gwp == pytest.approx(1907.93) and compute_entry_emissions(282.5, gwp) == pytest.approx(538.990225)

    def test_r410a_gwp_sets(self):
        assert compute_entry_emissions(12, 2088) == 25.056    # AR4
        assert compute_entry_emissions(12, 1924) == 23.088    # AR5

    def test_reason_statuses_need_a_note_not_a_bill(self):
        rows = [{'id': 1, 'activity': 'Natural gas', 'quantity': 0, 'data_status': 'not_applicable', 'notes': ''},
                {'id': 2, 'activity': 'Natural gas', 'quantity': 0, 'data_status': 'not_applicable', 'notes': 'central cooling'},
                {'id': 3, 'activity': 'Electricity', 'quantity': 0, 'data_status': 'zero_documented'}]
        issues = A.dq_issues(rows, date(2026, 1, 1), date(2026, 1, 31), has_evidence=lambda e: False)
        codes = {(i['code'], i.get('entry_id')) for i in issues}
        assert ('no_reason', 1) in codes and ('no_reason', 2) not in codes
        assert ('unsupported', 1) not in codes and ('unsupported', 2) not in codes
        assert ('unsupported', 3) in codes     # a documented zero still needs the bill showing zero

    def test_out_of_boundary_not_counted(self):
        rows = [{'scope': 'scope1', 'tco2e': 5.0}, {'scope': 'scope1', 'tco2e': 0.0, 'data_status': 'out_of_boundary'}]
        t = compute_scope_totals(rows)
        assert t['scope1'] == 5.0 and t['separately_reported_count'] == 0


# ---------------------------------------------------------------- Q10 the calculation guide example still holds
def test_guide_worked_example():
    e = compute_entry_emissions
    m = date(2026, 3, 1)
    rows = [{'scope': 'scope1', 'tco2e': e(1200, 2.07)}, {'scope': 'scope1', 'tco2e': e(12, 2088)},
            {'scope': 'scope1', 'tco2e': e(1000, 2.66)},
            _s2('A', m, 80_000, 'kWh', e(80_000, 0.45), 'location'), _s2('B', m, 40_000, 'kWh', e(40_000, 0.45), 'location'),
            _s2('B', m, 40_000, 'kWh', 0.0, 'market'),
            {'scope': 'scope3', 'tco2e': e(6400, 0.246)}, {'scope': 'scope3', 'tco2e': e(20, 28.5)}]
    t = compute_scope_totals(rows)
    assert t['total_location_based'] == 86.344 and t['total_market_based'] == 68.344
    assert regulator_declared_total(t) == 84.2
    r = A.pcaf_exposure({'outstanding': 5_000_000, 'attribution_base': 50_000_000, 'method': 'reported',
                         'borrower_emissions_tco2e': 800})
    assert r['financed_tco2e'] == 80.0 and r['score'] == 2


# ---------------------------------------------------------------- review fixes
def test_negative_or_zero_equity_is_a_known_value():
    assert threshold_status([50e6, -5e6], 100e6) is False
    assert threshold_status([50e6, 0], 100e6) is False


def test_non_energy_scope2_is_not_reported_as_over_covered():
    m = date(2026, 1, 1)
    rows = [dict(_s2(1, m, 10, 't', 5.0, 'location'), id=1), dict(_s2(1, m, 20, 'MWh', 0.0, 'market'), id=2)]
    codes = {i['code'] for i in A.dq_issues(rows, date(2026, 1, 1), date(2026, 1, 31))}
    assert 'over_covered' not in codes and 'scope2_units_not_comparable' in codes


def test_charts_follow_the_location_based_inventory():
    from carbon import charts
    m = date(2026, 1, 1)
    rows = [_s2(1, m, 100, 'MWh', 40.0, 'location'), _s2(1, m, 30, 'MWh', 0.0, 'market'),
            {'scope': 'scope1', 'tco2e': 18.1, 'reported_separately': True, 'category': 'Fugitive', 'activity_month': m}]
    assert sum(charts._t(e) for e in rows) == 40.0
