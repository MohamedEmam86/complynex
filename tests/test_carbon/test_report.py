"""Company report, calculations workbook and evidence pack (pure parts: no database)."""
import io
import os
import shutil
import subprocess
import tempfile
import zipfile
from datetime import date

import pytest
from openpyxl import load_workbook

from carbon import calc_export as CX
from carbon import evidence as EV
from carbon import report as R
from carbon import service as S
from carbon import stages as ST
from carbon.engine import compute_scope_totals


def _entries():
    base = dict(unit='kWh', unit_raw='kWh', basis='location', boundary_share=1.0, data_status='measured', category='purchased_electricity')
    rows = []
    n = 0
    for site, name in ((1, 'Example branch A'), (2, '=فرع* تجريبي ب?')):
        for m in (1, 2, 3):
            n += 1
            q = 1234.5 * m + site
            rows.append(dict(base, id=n, site_id=site, site_name=name, activity_month=date(2026, m, 1), scope='scope2',
                             activity='Grid electricity', quantity=q, quantity_raw=q, factor_code='EG_GRID_EEHC',
                             factor_kgco2e_used=0.388, tco2e=round(round(q * 0.388 / 1000, 6) * 1.0, 6)))
            n += 1
            l = 101.3 * m
            rows.append(dict(id=n, site_id=site, site_name=name, activity_month=date(2026, m, 1), scope='scope1',
                             category='mobile_combustion', activity='Diesel', unit='litre', unit_raw='litre', quantity=l,
                             quantity_raw=l, factor_code='DIESEL', factor_kgco2e_used=2.6765, boundary_share=0.6,
                             basis='location', data_status='measured',
                             tco2e=round(round(l * 2.6765 / 1000, 6) * 0.6, 6)))
    # a market instrument covering half of branch A's January, and a gas reported separately
    rows.append(dict(base, id=100, site_id=1, site_name='Example branch A', activity_month=date(2026, 1, 1), scope='scope2',
                     basis='market', activity='REC', quantity=600.0, quantity_raw=600.0, factor_code='REC', factor_kgco2e_used=0.0,
                     tco2e=0.0))
    rows.append(dict(id=101, site_id=2, site_name='=فرع* تجريبي ب?', activity_month=date(2026, 2, 1), scope='scope1',
                     category='fugitive', activity='R-22', unit='kg', unit_raw='kg', quantity=2.0, quantity_raw=2.0,
                     factor_code='R22', factor_kgco2e_used=1810.0, boundary_share=1.0, basis='location', data_status='measured',
                     reported_separately=True, tco2e=3.62))
    return rows


def _inv():
    e = _entries()
    return {'entries': e, 'totals': compute_scope_totals(e), 'enabled': ['scope1', 'scope2'],
            'financed': {'financed_tco2e': 0.0}, 'dq': {'issues': [{'severity': 'warning', 'code': 'x', 'message': '=1+1'}]}}


def test_template_values_are_checked():
    class F(dict):
        def getlist(self, k):
            return self.get(k) or []
    ok = R.clean_template(F(name='Board', lang='both', primary_color='#0f7f74', sections=['summary', 'annex', 'nope'],
                            consultant_on='1', consultant_where='cover', classification='confidential'))
    assert ok['sections'] == ['summary', 'annex'] and ok['primary_color'] == '#0F7F74' and ok['consultant_on']
    assert ok['consultant_where'] == 'cover' and ok['lang'] == 'both' and not ok['cover']
    for bad in (F(name='', sections=['summary']), F(name='x', primary_color='red', sections=['summary']), F(name='x', sections=[])):
        with pytest.raises(S.CarbonError):
            R.clean_template(bad)


def test_logo_types_and_unsafe_svg():
    from PIL import Image
    for fmt, mime in (('PNG', 'image/png'), ('JPEG', 'image/jpeg')):
        b = io.BytesIO()
        Image.new('RGB', (40, 20), (15, 127, 116)).save(b, fmt)
        assert R.check_logo(b.getvalue(), 'logo')[0] == mime
    for broken in (b'\x89PNG\r\n\x1a\n' + b'0' * 10, b'\xff\xd8\xff' + b'0' * 10):
        with pytest.raises(S.CarbonError):
            R.check_logo(broken, 'a.png')
    assert R.check_logo(b'<svg xmlns="http://www.w3.org/2000/svg"><rect width="3" fill="url(#g)"/></svg>', 'a.svg')[0] == 'image/svg+xml'
    for bad in (b'<svg onload="x()"></svg>', b'<svg><script>x</script></svg>', b'<svg><image href="http://x/y.png"/></svg>',
                b'<svg><rect fill="url(http://169.254.169.254/x)"/></svg>', b'<svg><svg:script>x</svg:script></svg>',
                b'<svg><style>@import "http://x/a.css";</style></svg>', b'GIF89a', b'0' * (R.LOGO_MAX + 1)):
        with pytest.raises(S.CarbonError):
            R.check_logo(bad, 'a.svg')


def test_content_key_follows_what_the_pdf_shows():
    t = {'lang': 'ar', 'sections': ['summary'], 'consultant_on': True, 'name': 'A', 'updated_at': 1}
    k = R.content_key(t, 'f' * 64, 1, 'approved')
    assert k == R.content_key(dict(t, name='B', updated_at=2), 'f' * 64, 1, 'approved')
    assert k != R.content_key(dict(t, consultant_on=False), 'f' * 64, 1, 'approved')
    assert k != R.content_key(t, 'e' * 64, 1, 'approved')


def test_breakdown_leaves_out_market_and_separate():
    src, br = R.breakdown(_entries())
    tot = compute_scope_totals(_entries())
    assert round(sum(src.values()), 3) == round(tot['scope1'] + tot['scope2_location'], 3)
    assert round(sum(br.values()), 3) == round(tot['scope1'] + tot['scope2_location'], 3)


def _calc_bytes():
    inv = _inv()
    extra = {'about': [(('Version', 'الإصدار'), 1)], 'factors': [], 'sites': [], 'uncertainty': {}, 'obligation': (None, []),
             'offset_pct': 20, 'timeline': [('2026-12-01 10:00', 'x', ('Done', 'تم'), '', '=cmd')], 'evidence': {}}
    return inv, CX.workbook(inv, extra, R.source_label)


def test_factor_of_old_entries_reproduces_the_figure():
    old = {'quantity': 52000, 'tco2e': 23.4, 'factor_id': 6}
    assert CX.factor_of(old, {6: 0.45}) == 0.45
    assert CX.factor_of(old, {6: 0.5}) == pytest.approx(0.45)          # factor changed since: implied value
    assert CX.factor_of({'quantity': 0, 'tco2e': 0}) == 0.0
    assert CX.factor_of({'factor_kgco2e_used': 0.388, 'quantity': 1, 'tco2e': 9}) == 0.388


def test_calc_workbook_has_live_formulas():
    inv, data = _calc_bytes()
    wb = load_workbook(io.BytesIO(data))
    assert wb.sheetnames[0] == 'About' and 'Activity' in wb.sheetnames and 'Scope2 market' in wb.sheetnames
    act = wb['Activity']
    assert str(act['Q2'].value).startswith('=ROUND(') and str(act['P2'].value).startswith('=ROUND(')
    assert str(wb['Summary']['B2'].value).startswith('=ROUND(SUMIFS(')
    assert wb['Quality']['D2'].value == "'=1+1" and wb['Audit']['E2'].value == "'=cmd"


@pytest.mark.skipif(not shutil.which('soffice'), reason='LibreOffice is not installed here')
def test_calc_workbook_recalculates_to_the_system_totals():
    inv, data = _calc_bytes()
    d = tempfile.mkdtemp()
    src = os.path.join(d, 'calc.xlsx')
    with open(src, 'wb') as fh:
        fh.write(data)
    out = os.path.join(d, 'out')
    subprocess.run(['soffice', '--headless', f'-env:UserInstallation=file://{d}/lo', '--convert-to', 'xlsx', '--outdir', out, src],
                   check=True, capture_output=True, timeout=180)
    wb = load_workbook(os.path.join(out, 'calc.xlsx'), data_only=True)
    s = wb['Summary']
    t = inv['totals']
    got = {s.cell(r, 1).value.split(' / ')[0]: s.cell(r, 2).value for r in range(2, 9)}
    assert got['Scope 1'] == pytest.approx(t['scope1'], abs=1e-9)
    assert got['Scope 2 location-based'] == pytest.approx(t['scope2_location'], abs=1e-9)
    assert got['Scope 2 market-based'] == pytest.approx(t['scope2_market'], abs=1e-9)
    assert got['Total (location-based)'] == pytest.approx(t['total_location_based'], abs=1e-9)
    assert got['Total (market-based)'] == pytest.approx(t['total_market_based'], abs=1e-9)
    assert got['Reported separately (not in the totals)'] == pytest.approx(t['separately_reported_tco2e'], abs=1e-9)
    assert all(s.cell(r, 4).value == '✓' for r in range(2, 9))
    act = wb['Activity']
    assert all(abs(act.cell(r, 23).value or 0) < 1e-9 for r in range(2, act.max_row + 1))
    rest = [s.cell(r, 2).value for r in range(10, s.max_row + 1) if isinstance(s.cell(r, 2).value, (int, float))]
    loc = t['scope1'] + t['scope2_location']
    assert sum(rest) == pytest.approx(2 * loc, abs=0.002)     # by source + by branch, each adds up to the total


def test_evidence_pack_layout_and_index():
    root = tempfile.mkdtemp()
    os.makedirs(os.path.join(root, 'uploads', 'b'))
    with open(os.path.join(root, 'uploads', 'b', 'bill.jpg'), 'wb') as fh:
        fh.write(b'\xff\xd8\xffphoto')
    e = _entries()
    files = {1: [('bill.jpg', 'uploads/b/bill.jpg', '2026-02-01 10:00:00')], 2: [('x.pdf', '../etc/passwd', None)]}
    buf = io.BytesIO()
    st = EV.build(e, files, ('carbon_report_1_v2.pdf', b'%PDF-1.7'), root, R.source_label, [(('Version', 'الإصدار'), 3)], buf)
    z = zipfile.ZipFile(buf)
    names = z.namelist()
    assert 'Example branch A/2026-01/الكهرباء/1_bill.jpg' in names and 'index.xlsx' in names and 'carbon_report_1_v2.pdf' in names
    assert st == {'files': 1, 'missing': 1} and not any('passwd' in n for n in names)
    idx = load_workbook(io.BytesIO(z.read('index.xlsx')))['Files']
    assert idx.max_row == 1 + len(e)
    assert EV.safe_part('../a/b') == 'a b' and EV.safe_part('') == '-'


@pytest.mark.parametrize('lang', ['ar', 'both', 'en'])
def test_report_pdf_has_header_and_footer_on_every_page(lang):
    weasyprint = pytest.importorskip('weasyprint')
    from jinja2 import Environment, FileSystemLoader
    here = os.path.dirname(__file__)
    env = Environment(loader=FileSystemLoader(os.path.join(here, '..', '..', 'templates')), autoescape=True)
    e = _entries() * 6
    inv = _inv()
    t = {'lang': lang, 'company_name_ar': 'شركة مثال للتمويل', 'company_name_en': 'Example Finance', 'subtitle': None,
         'primary_color': '#0F7F74', 'footer_text': 'القاهرة · سجل تجاري 00000 (مثال)', 'page_numbers': True, 'issue_date': True,
         'classification': 'internal', 'sections': list(R.SECTION_KEYS), 'cover': True, 'consultant_on': True,
         'consultant_where': 'both', 'consultant_logo': False, 'consultant_about': True, 'consultant_name': 'Integrys Consulting',
         'consultant_about_text': 'Example text', 'consultant_reg': '123'}
    d = {'inv': inv, 'period': {'label': '2026', 'start_date': date(2026, 1, 1), 'end_date': date(2026, 12, 31)},
         'totals': inv['totals'], 'workflow': {}, 'locked': False, 'figures_hash': 'a' * 64,
         'by_source': R.pct_rows(R.breakdown(e)[0], 10), 'by_branch': R.pct_rows(R.breakdown(e)[1], 10),
         'progress': {'done': 30, 'total': 36, 'pct': 83}, 'branches': 2, 'approach': R.APPROACH_LABEL['operational_control'],
         'scopes': [R.SCOPE_LABEL['scope1']], 'factors': [{'source': 'EEHC', 'vintage': 2024, 'entries': 3}], 'gwp': ['AR5'],
         'dq_critical': [], 'dq_warnings': [], 'uncertainty': {'pct': 5.0, 'sources': []}, 'offset_pct': 20.0,
         'offset_required': 1.0, 'offset_estimated': True, 'offset_bought': 0, 'offset_retired': 0, 'offset_remaining': 1.0,
         'offset_deadline': None, 'offset_buys': [], 'signers': {k: (None, None) for k in ('prepared', 'reviewed', 'approved')},
         'annex': [(x['site_name'], '2026-01', R.source_label(x), x['quantity'], x['unit'], x['factor_kgco2e_used'], x['tco2e']) for x in e]}
    html = env.get_template('carbon/simple/report_pdf.html').render(
        d=d, t=t, mark='draft', version=3, issued='2026-12-01 10:00', logo=None, clogo=None, classes=R.CLASSIFICATION,
        unit=R.UNIT, css_str=ST.css_string, page_word=('صفحة ', ' من '), fmt_time=ST.fmt_time, company_name='X')
    doc = weasyprint.HTML(string=html).render()

    def text(box):
        out = [getattr(box, 'text', '') or '']
        for ch in getattr(box, 'children', None) or []:
            out.append(text(ch))
        return ' '.join(out)
    pages = [text(pg._page_box) for pg in doc.pages]
    assert len(pages) >= 3 and doc.write_pdf()[:4] == b'%PDF'
    for i, txt in enumerate(pages[1:], start=2):       # every page after the cover: header and footer
        name, cls = ('Example Finance', 'Internal') if lang == 'en' else ('شركة مثال للتمويل', 'داخلي')
        assert name in txt and '00000' in txt and 'Integrys' in txt and cls in txt, i
    assert 'Integrys' in pages[0] and ('Signature' if lang == 'en' else 'التوقيع') in pages[0]   # mention and approval table on the cover ('both')
