"""Carbon stage files and the report timeline (carbon/stages.py, carbon/stage_export.py)."""
import io
from datetime import date, datetime

from openpyxl import load_workbook

from carbon import stage_export as SX
from carbon import stages as ST


def test_inventory_hash_is_order_free_and_changes_with_a_figure():
    a = [{'id': 1, 'factor_code': 'E', 'site_id': 3, 'activity_month': date(2026, 1, 1), 'quantity': 100, 'unit': 'kWh', 'tco2e': 0.045},
         {'id': 2, 'factor_code': 'D', 'site_id': 3, 'activity_month': date(2026, 1, 1), 'quantity': 10, 'unit': 'litre', 'tco2e': 0.027}]
    assert ST.inventory_hash(a) == ST.inventory_hash(list(reversed(a)))
    b = [dict(a[0], quantity=101), a[1]]
    assert ST.inventory_hash(a) != ST.inventory_hash(b)
    assert len(ST.inventory_hash(a)) == 64


def test_timeline_is_newest_first_and_a_date_sorts_at_the_end_of_its_day():
    items = [{'at': datetime(2026, 11, 3, 10, 0), 'kind': 'a'}, {'at': date(2026, 11, 3), 'kind': 'b'},
             {'at': datetime(2026, 11, 5, 9, 0), 'kind': 'c'}, {'at': None, 'kind': 'd'}]
    assert [i['kind'] for i in ST.merge_timeline(items)] == ['c', 'b', 'a', 'd']


def test_offset_deadline_counts_from_the_submission_date():
    assert ST.offset_deadline(date(2026, 12, 31), 90) == date(2027, 3, 31)
    assert ST.offset_deadline(None, 90) is None and ST.offset_deadline(date(2026, 1, 1), None) is None


def test_dates_stay_dates_in_cairo_time():
    assert ST.fmt_time(date(2026, 12, 1)) == '2026-12-01'
    assert ST.fmt_time(None) == ''
    assert len(ST.fmt_time(datetime(2026, 12, 1, 12, 0))) == 16


def test_every_event_kind_has_a_label_and_a_stage_rule():
    for k in ST.EVENT_STAGE:
        assert k in ST.EVENT_LABEL
    from carbon import simple as X
    for s in X.STAGES:
        assert s in ST.STAGE_LABEL


def test_stage_workbook_is_bilingual_filterable_frozen_and_right_to_left():
    doc = {'summary': [(('Bills required', 'الفواتير المطلوبة'), 36)],
           'sections': [ST.section(('Branches × months', 'الفروع × الشهور'), [('Branch', 'الفرع'), ('tCO2e', 'طن')],
                                   [('HQ (example)', 1.5), ('Branch (example)', 2.25)], numeric=(1,))]}
    data = SX.workbook(doc, [(('Exported at (Cairo time)', 'وقت التصدير (توقيت القاهرة)'), '2026-12-01 14:00')], rtl=True)
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames[0] == 'About'
    about = wb['About']
    assert about['A2'].value == 'Exported at (Cairo time) / وقت التصدير (توقيت القاهرة)'
    sh = wb[wb.sheetnames[1]]
    assert sh['A1'].value == 'Branch / الفرع' and sh['B1'].value == 'tCO2e / طن'
    assert sh.freeze_panes == 'A2' and sh.auto_filter.ref and sh.sheet_view.rightToLeft
    assert sh['B3'].number_format == '#,##0.000'
    assert sum(sh.cell(r, 2).value for r in range(2, sh.max_row + 1)) == 3.75


def test_sheet_titles_are_unique_and_valid():
    used = set()
    a = SX._title(('Data: quality / checks?', 'x'), used)
    b = SX._title(('Data: quality / checks?', 'x'), used)
    assert a != b and all(ch not in a for ch in '[]:*?/\\') and len(a) <= 31 and len(b) <= 31


def test_naive_server_time_is_shown_in_cairo_time():
    from zoneinfo import ZoneInfo
    t = datetime(2026, 12, 1, 10, 0)
    assert ST.fmt_time(t) == t.astimezone(ZoneInfo('Africa/Cairo')).strftime('%Y-%m-%d %H:%M')
    assert ST.fmt_time(datetime(2026, 12, 1, 10, 0, tzinfo=ZoneInfo('UTC'))) == '2026-12-01 12:00'


def test_pdf_header_text_is_a_safe_css_string():
    v = str(ST.css_string('Example & Co "x" \\ </style>\nnext'))
    assert '"' not in v.replace('\\22 ', '') and '<' not in v and '\n' not in v
    assert '&' in v and '&amp;' not in v


def test_typed_text_never_becomes_an_excel_formula():
    from decimal import Decimal
    from carbon.stage_export import cell, workbook
    assert cell('=HYPERLINK("http://x","click")').startswith("'=")
    assert cell('@SUM(A1)').startswith("'") and cell('note\x07here') == 'notehere'
    assert cell(('Done', 'تم')) == 'Done / تم' and cell(Decimal('1.5')) == 1.5 and cell(3) == 3
    doc = {'summary': [(('Total', 'الإجمالي'), Decimal('2.25'))],
           'sections': [{'title': ('Notes', 'ملاحظات'), 'columns': [('Note', 'ملاحظة')], 'rows': [['=1+1'], ['bad\x01']], 'numeric': ()}]}
    import io
    from openpyxl import load_workbook
    wb = load_workbook(io.BytesIO(workbook(doc, [(('Company', 'الشركة'), 'Example Co')])))
    assert wb['Notes']['A2'].value == "'=1+1" and wb['Notes']['A2'].data_type == 's'


def test_egypt_grid_factor_recomputes_from_eehc_fuel_mix():
    """The seeded EG_GRID_EEHC value follows from the documented EEHC 2023/24 inputs and IPCC 2006 defaults (AR5)."""
    import os
    import re
    fuels = {'gas': (29758, 56.1, 1, 0.1), 'hfo': (5705, 77.4, 3, 0.6), 'lfo': (105, 74.1, 3, 0.6)}   # ktoe, t/TJ, kg/TJ
    t = sum(k * 41.868 * (c + m * 28 / 1000 + n * 265 / 1000) for k, c, m, n in fuels.values())
    value = round(t / 229088.23 / 1000, 3)             # t / GWh = kg / MWh -> kg / kWh
    sql = open(os.path.join(os.path.dirname(__file__), '..', '..', 'database', 'migrations',
                            '20261203_carbon_eg_grid_factor.sql'), encoding='utf-8').read()
    assert value == 0.388 and re.search(r"'kWh',\s*0\.388,", sql)
