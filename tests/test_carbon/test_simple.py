"""Carbon simple company pages: the pure rules behind the bill grid, multi-month bills, unusual figures,
the to-do list and the stage of the file (carbon/simple.py)."""
import ast
import pathlib
from datetime import date

from carbon import simple as X

ELEC = {'scope': 'scope2', 'category': 'purchased_electricity', 'unit': 'kWh'}
PETROL = {'scope': 'scope1', 'category': 'mobile_combustion', 'unit': 'litre'}
GENSET = {'scope': 'scope1', 'category': 'stationary_combustion', 'unit': 'litre'}
GAS = {'scope': 'scope1', 'category': 'stationary_combustion', 'unit': 'm3'}
R410 = {'scope': 'scope1', 'category': 'fugitive_emissions', 'unit': 'kg'}
TRAVEL = {'scope': 'scope3', 'category': 'business_travel', 'unit': 'km'}


def test_kind_of_factor_rows():
    assert [X.kind_of(f) for f in (ELEC, PETROL, GENSET, GAS, R410, TRAVEL, None)] == \
        ['electricity', 'fuel', 'generator', 'gas', 'ac', None, None]


def test_month_span_and_split_by_days_add_up_exactly():
    assert X.month_span(date(2026, 1, 15), date(2026, 3, 2)) == [date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1)]
    assert X.month_span(date(2026, 3, 1), date(2026, 1, 1)) == [date(2026, 3, 1)]
    assert X.split_by_days(100, date(2026, 5, 1), None) == [(date(2026, 5, 1), 100.0)]
    parts = X.split_by_days(5900, date(2026, 1, 1), date(2026, 2, 1))        # 31 + 28 days
    assert [m for m, _ in parts] == [date(2026, 1, 1), date(2026, 2, 1)]
    assert abs(parts[0][1] - 5900 * 31 / 59) < 0.001
    assert round(sum(q for _, q in parts), 4) == 5900
    odd = X.split_by_days(1000, date(2026, 11, 1), date(2027, 1, 1))
    assert round(sum(q for _, q in odd), 4) == 1000 and len(odd) == 3


def _e(site, code, month, qty, status='measured', basis='location'):
    return {'site_id': site, 'factor_code': code, 'activity_month': month, 'quantity': qty, 'quantity_raw': qty,
            'data_status': status, 'basis': basis}


def test_reference_prefers_same_month_last_period_then_latest_earlier_month():
    prev = [_e(1, 'E', date(2025, 7, 1), 9000), _e(1, 'E', date(2025, 6, 1), 5000), _e(2, 'E', date(2025, 7, 1), 1)]
    cur = [_e(1, 'E', date(2026, 5, 1), 4000), _e(1, 'E', date(2026, 6, 1), 4200)]
    assert X.reference('E', date(2026, 7, 1), 1, cur, prev) == (9000.0, date(2025, 7, 1))   # summer vs summer
    assert X.reference('E', date(2026, 8, 1), 1, cur, prev) == (4200.0, date(2026, 6, 1))   # no August last year
    assert X.reference('E', date(2026, 5, 1), 3, cur, prev) is None                        # another site
    market = [_e(1, 'E', date(2026, 4, 1), 10, basis='market'), _e(1, 'E', date(2026, 3, 1), 0, status='not_applicable')]
    assert X.reference('E', date(2026, 5, 1), 1, market, []) is None


def test_outlier_uses_the_monthly_figure_of_a_multi_month_bill():
    ref = (2000.0, date(2026, 4, 1))
    assert X.outlier(4100, 2, ref, 50).get('ok')              # two months on one bill: 2050 a month is normal
    flagged = X.outlier(4100, 1, ref, 50)
    assert not flagged.get('ok') and flagged['change_pct'] == 105
    assert X.outlier(100, 1, None, 50) is None and X.outlier(100, 1, (0, None), 50) is None


def _checklist():
    months = [date(2026, 1, 1), date(2026, 2, 1), date(2026, 3, 1)]
    return {'rows': [
        {'code': 'E', 'activity': 'Grid', 'scope': 'scope2',
         'cells': [{'month': months[0], 'state': 'done', 'entry_ids': [1]},
                   {'month': months[1], 'state': 'no_evidence', 'entry_ids': [2]},
                   {'month': months[2], 'state': 'missing', 'entry_ids': []}]},
        {'code': 'R', 'activity': 'R-410A', 'scope': 'scope1',
         'cells': [{'month': months[0], 'state': 'not_applicable', 'entry_ids': [3]},
                   {'month': months[1], 'state': 'missing', 'entry_ids': []},
                   {'month': months[2], 'state': 'done', 'entry_ids': [4]}]}]}


KB = {'E': 'electricity', 'R': 'ac'}


def test_overlay_marks_waiting_bills_and_never_counts_them_done():
    bills = [{'id': 7, 'status': 'needs_help', 'kind': 'ac', 'factor_code': None, 'month_from': date(2026, 2, 1), 'month_to': None},
             {'id': 8, 'status': 'returned', 'kind': 'electricity', 'factor_code': 'E', 'month_from': date(2026, 1, 1), 'month_to': None},
             {'id': 9, 'status': 'recorded', 'kind': 'electricity', 'factor_code': 'E', 'month_from': date(2026, 3, 1), 'month_to': None}]
    g = X.overlay(_checklist(), bills, KB)
    e, r = g['rows']
    assert r['cells'][1]['state'] == X.HELP and r['cells'][1]['bill_id'] == 7
    assert e['cells'][0]['state'] == X.RETURNED and e['cells'][0]['bill_id'] == 8       # returned overrides "done"
    assert e['cells'][2]['state'] == 'missing'                                          # a recorded bill changes nothing here
    assert (g['done'], g['total'], g['missing']) == (2, 6, 4)                           # NA + done only


def test_overlay_adds_a_row_for_a_bill_of_a_source_the_site_never_reported():
    g = X.overlay(_checklist(), [{'id': 5, 'status': 'needs_help', 'kind': 'gas', 'factor_code': None,
                                  'month_from': date(2026, 2, 1), 'month_to': date(2026, 3, 1)}], KB)
    extra = g['rows'][-1]
    assert extra.get('extra') and extra['kind'] == 'gas'
    assert [c['state'] for c in extra['cells']] == ['missing', X.HELP, X.HELP]
    assert g['total'] == 9


def test_progress_is_one_definition_for_all_sites():
    a = {'done': 3, 'total': 4}
    b = {'done': 27, 'total': 32}
    assert X.progress([a, b]) == {'done': 30, 'total': 36, 'missing': 6, 'pct': 83}
    assert X.progress([]) == {'done': 0, 'total': 0, 'missing': 0, 'pct': None}


def test_stage_follows_the_workflow_and_the_regulator_status():
    assert X.stage(None, None) == 1
    assert X.stage('preparing', 'Draft') == 1
    assert X.stage('in_review', 'Draft') == 2
    assert X.stage('reviewed', 'Internal Review') == 3
    assert X.stage('approved', 'Sent to Verifier') == 4
    assert X.stage('approved', 'Certified') == 5
    assert X.stage('approved', 'Submitted') == 5


def test_todo_puts_returned_bills_first_then_missing_then_photos():
    g = X.overlay(_checklist(), [], KB)
    site = {'id': 1, 'name': 'Branch (example)'}
    t = X.todo([(site, g)], [{'id': 8, 'site_name': 'Branch (example)', 'site_id': 1, 'kind': 'electricity'}])
    assert [i['type'] for i in t] == ['returned', 'missing', 'missing', 'no_evidence']
    assert t[1]['month'] == date(2026, 2, 1) and t[1]['kind'] == 'ac'


def test_simple_module_never_computes_emissions_itself():
    """Every figure goes through service.add_entry (the consultant's engine): no factor arithmetic here."""
    src = pathlib.Path(X.__file__).read_text(encoding='utf-8')
    tree = ast.parse(src)
    names = {n.attr for n in ast.walk(tree) if isinstance(n, ast.Attribute)}
    assert 'add_entry' in names
    for banned in ('compute_activity', 'compute_entry_emissions', 'factor_kgco2e'):
        assert banned not in src
