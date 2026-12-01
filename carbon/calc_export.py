# =============================================================================
# Copyright (c) 2026 ComplyNex (complynex.online) — All Rights Reserved.
#
# This software is the proprietary and confidential intellectual property of
# ComplyNex (complynex.online), owned by Mohamed Emam.
# Unauthorized copying, reproduction, modification,
# distribution, reverse engineering, or use of this software, in whole or in
# part, via any medium, is strictly prohibited without prior written
# permission from the owner.
#
# Owner and Author: Mohamed Emam — GRC & Compliance Expert
# Contact: f.mohemam85@gmail.com | admin@complynex.online
#
# Registered deployment: complynex.online
# ComplyNex Full Compliance Platform (CMS) — Proprietary & Confidential
# =============================================================================

"""The calculations workbook for the verifier: every figure is a live formula he can trace to the bill.

Activity: one row per entry, tCO2e = ROUND(ROUND(quantity x factor / 1000, 6) x boundary share, 6) — the same
rounding as engine.compute_entry_emissions and accounting.compute_activity, so the totals equal the system's.
Summary: SUMIFS over Activity, rounded to 3 decimals the way engine.compute_scope_totals rounds.
Scope2 market: GHG Protocol dual reporting per branch and month (engine.scope2_location_market) as formulas."""

import io

from openpyxl import Workbook
from openpyxl.styles import Alignment, Font, PatternFill
from openpyxl.utils import get_column_letter

from .engine import is_reported_separately, to_kwh
from .stage_export import cell

HEAD_FILL = PatternFill('solid', fgColor='12303F')
HEAD_FONT = Font(bold=True, color='FFFFFF')
NUM = '#,##0.000'
NUM6 = '#,##0.000000'
OK_FONT = Font(bold=True, color='0F7F74')

ACT_COLS = [('ID', 'رقم البند'), ('Branch ID', 'رقم الفرع'), ('Branch', 'الفرع'), ('Month', 'الشهر'), ('Scope', 'النطاق'),
            ('Source', 'المصدر'), ('Activity', 'النشاط'), ('Basis', 'الأساس'), ('Bill quantity', 'الكمية في الفاتورة'),
            ('Bill unit', 'وحدة الفاتورة'), ('Quantity (factor unit)', 'الكمية بوحدة المعامل'), ('Factor unit', 'وحدة المعامل'),
            ('Factor code', 'كود المعامل'), ('Factor kgCO2e per unit', 'المعامل كجم مكافئ/وحدة'), ('Boundary share', 'نسبة الإدراج'),
            ('Gross tCO2e', 'الإجمالي قبل النسبة طن'), ('tCO2e', 'طن مكافئ'), ('Counts in totals', 'داخل الإجمالي'),
            ('kWh', 'كيلووات ساعة'), ('Data status', 'حالة البيان'), ('Evidence', 'الدليل'), ('System tCO2e', 'رقم السيستم'),
            ('Difference', 'الفرق'), ('Month key', 'مفتاح الشهر')]
C = {k: get_column_letter(i + 1) for i, k in enumerate(['id', 'site', 'branch', 'month', 'scope', 'source', 'activity', 'basis',
                                                         'bill_q', 'bill_u', 'qty', 'unit', 'code', 'factor', 'share', 'gross',
                                                         't', 'in', 'kwh', 'status', 'evidence', 'sys', 'diff', 'mkey'])}


def _head(ws, cols):
    ws.append([f'{en} / {ar}' for en, ar in cols])
    for c in ws[1]:
        c.font, c.fill = HEAD_FONT, HEAD_FILL
        c.alignment = Alignment(wrap_text=True, vertical='top')
    ws.freeze_panes = 'A2'


def _finish(ws, rtl, widths=None):
    ws.sheet_view.rightToLeft = rtl
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions
    for i, col in enumerate(ws.columns):
        letter = col[0].column_letter
        w = (widths or {}).get(letter)
        ws.column_dimensions[letter].width = w or max(10, min(48, max(len(str(c.value or '')) for c in col[:200]) + 2))


def in_totals(e):
    if (e.get('data_status') or 'measured') == 'out_of_boundary':
        return 'out'
    return 'separate' if is_reported_separately(e) else 'yes'


def month_key(m):
    return m.year * 100 + m.month if m else 0


def factor_of(e, fvals=None):
    """kgCO2e per unit used for the entry: the stored value; for entries recorded before the value was stored, the
    factor version they point to when it reproduces the figure, else the value implied by the recorded figure."""
    if e.get('factor_kgco2e_used') is not None:
        return float(e['factor_kgco2e_used'])
    q = float(e.get('quantity') or 0)
    share = float(e.get('boundary_share') if e.get('boundary_share') is not None else 1)
    t = float(e.get('tco2e') or 0)
    v = (fvals or {}).get(e.get('factor_id'))
    if v is not None and abs(round(round(q * float(v) / 1000, 6) * share, 6) - t) < 1e-9:
        return float(v)
    return t * 1000 / (q * share) if q and share else 0.0


def scope2_groups(entries):
    """(site id, month key) of the Scope 2 entries in the totals, and whether every quantity converts to kWh."""
    g = {}
    for e in entries:
        if e.get('scope') != 'scope2' or in_totals(e) != 'yes':
            continue
        k = (int(e.get('site_id') or 0), month_key(e.get('activity_month')))
        ok = g.setdefault(k, {'branch': e.get('site_name') or '-', 'month': e['activity_month'].strftime('%Y-%m')
                                if e.get('activity_month') else '-', 'ok': True})
        if to_kwh(e.get('quantity'), e.get('unit')) is None:
            ok['ok'] = False
    return g


def workbook(inv, extra, source_label, rtl=True):
    """inv: service.inventory; extra: {'about': [(label (en, ar), value)], 'factors': [...], 'sites': [...],
    'uncertainty': {...}, 'obligation': (ob, buys), 'timeline': [...], 'evidence': {entry id: 'yes'/'no'}}."""
    wb = Workbook()
    ws_sum = wb.active
    ws_sum.title = 'Summary'
    act = wb.create_sheet('Activity')
    _head(act, ACT_COLS)
    entries = inv['entries']
    fvals = {f['id']: f.get('factor_kgco2e') for f in extra.get('factors') or [] if f.get('id')}
    for i, e in enumerate(entries, start=2):
        m = e.get('activity_month')
        q = float(e.get('quantity') or 0)
        kwh = to_kwh(q, e.get('unit')) if e.get('scope') == 'scope2' else None
        act.append([e['id'], int(e.get('site_id') or 0), cell(e.get('site_name') or '-'), m.strftime('%Y-%m') if m else '-',
                    e.get('scope'), cell(source_label(e)), cell(e.get('activity') or ''), e.get('basis') or 'location',
                    float(e.get('quantity_raw') if e.get('quantity_raw') is not None else q), cell(e.get('unit_raw') or e.get('unit') or ''),
                    q, cell(e.get('unit') or ''), cell(e.get('factor_code') or e.get('f_code') or ''),
                    factor_of(e, fvals), float(e.get('boundary_share') if e.get('boundary_share') is not None else 1),
                    f"=ROUND({C['qty']}{i}*{C['factor']}{i}/1000,6)", f"=ROUND({C['gross']}{i}*{C['share']}{i},6)",
                    in_totals(e), kwh, e.get('data_status') or 'measured', (extra.get('evidence') or {}).get(e['id'], ''),
                    float(e.get('tco2e') or 0), f"=ROUND({C['t']}{i}-{C['sys']}{i},6)", month_key(m)])
        for k in ('gross', 't', 'sys', 'diff'):
            act[f"{C[k]}{i}"].number_format = NUM6
        act[f"{C['factor']}{i}"].number_format = '0.######'
    last = max(2, act.max_row)
    _finish(act, rtl)

    def rng(k):
        return f"Activity!${C[k]}$2:${C[k]}${last}"

    # Scope 2 market-based, per branch and month
    s2 = wb.create_sheet('Scope2 market')
    _head(s2, [('Branch ID', 'رقم الفرع'), ('Branch', 'الفرع'), ('Month', 'الشهر'), ('Month key', 'مفتاح الشهر'),
               ('Location tCO2e', 'حسب الموقع طن'), ('Location kWh', 'كيلووات حسب الموقع'), ('Instrument tCO2e', 'شهادات طن'),
               ('Instrument kWh', 'كيلووات الشهادات'), ('Has instrument', 'فيه شهادة'), ('kWh comparable', 'الكيلووات قابلة للمقارنة'),
               ('Market-based tCO2e', 'حسب السوق طن')])
    groups = scope2_groups(entries)
    for j, ((sid, mk), g) in enumerate(sorted(groups.items()), start=2):
        crit = f"{rng('site')},$A{j},{rng('mkey')},$D{j},{rng('scope')},\"scope2\",{rng('in')},\"yes\""
        s2.append([sid, g['branch'], g['month'], mk,
                   f"=SUMIFS({rng('t')},{crit},{rng('basis')},\"location\")", f"=SUMIFS({rng('kwh')},{crit},{rng('basis')},\"location\")",
                   f"=SUMIFS({rng('t')},{crit},{rng('basis')},\"market\")", f"=SUMIFS({rng('kwh')},{crit},{rng('basis')},\"market\")",
                   f"=IF(COUNTIFS({crit},{rng('basis')},\"market\")>0,1,0)", 1 if g['ok'] else 0,
                   f"=IF(I{j}=0,E{j},IF(AND(J{j}=1,F{j}>0),G{j}+E{j}*MAX(0,1-H{j}/F{j}),G{j}))"])
        for col in 'EGK':
            s2[f'{col}{j}'].number_format = NUM6
    s2_last = max(2, s2.max_row)
    s2_total = f"SUM('Scope2 market'!$K$2:$K${s2_last})" if groups else '0'
    _finish(s2, rtl)

    fin = float(inv['financed']['financed_tco2e'] or 0) if 'scope3' in inv['enabled'] else 0.0
    if fin:
        fs = wb.create_sheet('Financed')
        _head(fs, [('Item', 'البند'), ('tCO2e', 'طن مكافئ')])
        fs.append(['Financed emissions, PCAF (Scope 3 category 15) / الانبعاثات الممولة', fin])
        fs['B2'].number_format = NUM
        _finish(fs, rtl)

    # Summary: the figures of the report, as formulas
    t = inv['totals']
    ws = ws_sum
    _head(ws, [('Item', 'البند'), ('tCO2e (formula)', 'طن مكافئ (معادلة)'), ('System figure', 'رقم السيستم'), ('Equal', 'مطابق')])

    def sumifs(*conds):
        return f"SUMIFS({rng('t')},{rng('in')},\"yes\"" + ''.join(f",{rng(k)},\"{v}\"" for k, v in conds) + ')'
    scope3 = f"=ROUND(ROUND({sumifs(('scope', 'scope3'))},3)+Financed!$B$2,3)" if fin else f"=ROUND({sumifs(('scope', 'scope3'))},3)"
    lines = [(('Scope 1', 'النطاق 1'), f"=ROUND({sumifs(('scope', 'scope1'))},3)", t['scope1']),
             (('Scope 2 location-based', 'النطاق 2 حسب الموقع'), f"=ROUND({sumifs(('scope', 'scope2'), ('basis', 'location'))},3)", t['scope2_location']),
             (('Scope 2 market-based', 'النطاق 2 حسب السوق'), f"=ROUND({s2_total},3)", t['scope2_market']),
             (('Scope 3', 'النطاق 3'), scope3, t['scope3']),
             (('Total (location-based)', 'الإجمالي (حسب الموقع)'), '=ROUND(B2+B3+B5,3)', t['total_location_based']),
             (('Total (market-based)', 'الإجمالي (حسب السوق)'), '=ROUND(B2+B4+B5,3)', t['total_market_based']),
             (('Reported separately (not in the totals)', 'يُفصح عنه منفصلاً (مش في الإجمالي)'),
              f"=ROUND(SUMIFS({rng('t')},{rng('in')},\"separate\"),3)", t['separately_reported_tco2e'])]
    for n, (lbl, f, sysv) in enumerate(lines, start=2):
        ws.append([cell(lbl), f, float(sysv or 0), f'=IF(ROUND(B{n}-C{n},3)=0,"✓","✗")'])
        ws[f'B{n}'].number_format = ws[f'C{n}'].number_format = NUM
        ws[f'D{n}'].font = OK_FONT
    ws.append([])
    ws.append(['By source (location-based, in the totals) / حسب المصدر', ''])
    ws.cell(ws.max_row, 1).font = Font(bold=True)
    srcs = sorted({cell(source_label(e)) for e in entries if in_totals(e) == 'yes' and (e.get('basis') or 'location') == 'location'})
    # SUMPRODUCT with "=" is an exact match (SUMIFS would read * ? ~ < > = in a name as wildcards or operators)
    def exact(col, ref):
        return (f"=ROUND(SUMPRODUCT(({rng(col)}={ref})*({rng('in')}=\"yes\")*({rng('basis')}=\"location\")"
                f"*{rng('t')}),3)")
    for s in srcs:
        r = ws.max_row + 1
        ws.append([s, exact('source', f'A{r}')])
        ws[f'B{r}'].number_format = NUM
    ws.append([])
    ws.append(['By branch (location-based, in the totals) / حسب الفرع', ''])
    ws.cell(ws.max_row, 1).font = Font(bold=True)
    branches = {int(e.get('site_id') or 0): e.get('site_name') or '-' for e in entries if in_totals(e) == 'yes'}
    for sid, b in sorted(branches.items(), key=lambda kv: str(kv[1])):
        r = ws.max_row + 1
        ws.append([cell(b), exact('site', f'C{r}'), sid])
        ws[f'B{r}'].number_format = NUM
    ws.append([])
    ws.append(['The figures above are formulas over the Activity sheet. / الأرقام اللي فوق معادلات على شيت Activity.'])
    _finish(ws, rtl, {'A': 58, 'B': 20, 'C': 18, 'D': 10})

    # Factors, sites, quality, uncertainty, offsets, audit, about
    fs = wb.create_sheet('Factors')
    _head(fs, [('Factor code', 'كود المعامل'), ('Activity', 'النشاط'), ('Unit', 'الوحدة'), ('kgCO2e per unit', 'كجم مكافئ/وحدة'),
               ('Source', 'المصدر'), ('Year', 'السنة'), ('GWP basis', 'أساس الاحترار'), ('From', 'من'), ('To', 'لحد'), ('Citation', 'المرجع')])
    for f in extra.get('factors') or []:
        fs.append([f.get('factor_code'), f.get('activity'), f.get('unit'), float(f.get('factor_kgco2e') or 0), f.get('source'),
                   f.get('vintage_year'), f.get('gwp_basis'), str(f.get('effective_from') or ''), str(f.get('effective_to') or ''),
                   f.get('source_url') or ''])
    _finish(fs, rtl)
    ss = wb.create_sheet('Sites')
    _head(ss, [('Branch ID', 'رقم الفرع'), ('Branch', 'الفرع'), ('Entity', 'الكيان'), ('Active', 'نشط'), ('Boundary share', 'نسبة الإدراج'),
               ('Responsible', 'المسؤول')])
    for s in extra.get('sites') or []:
        ss.append([s['id'], s.get('name'), s.get('entity_name') or '', 'yes' if s.get('is_active') else 'no', s.get('share'),
                   s.get('responsible_name') or ''])
    _finish(ss, rtl)
    qs = wb.create_sheet('Quality')
    _head(qs, [('Severity', 'الدرجة'), ('Check', 'الفحص'), ('Entry', 'البند'), ('Finding', 'الملاحظة')])
    for i in inv['dq']['issues']:
        qs.append([i.get('severity'), i.get('code'), i.get('entry_id'), cell(i.get('message') or '')])
    _finish(qs, rtl)
    us = wb.create_sheet('Uncertainty')
    _head(us, [('Source', 'المصدر'), ('tCO2e', 'طن مكافئ'), ('Activity %', 'نسبة النشاط'), ('Factor %', 'نسبة المعامل'),
               ('± %', '± %'), ('± tCO2e', '± طن'), ('Assessed', 'متقيّم'), ('Basis', 'الأساس')])
    unc = extra.get('uncertainty') or {}
    for s in unc.get('sources') or []:
        us.append([s.get('activity') or s.get('code'), s.get('tco2e'), s.get('activity_pct'), s.get('factor_pct'), s.get('pct'),
                   s.get('absolute'), 'yes' if s.get('assessed') else 'default', cell(s.get('note') or '')])
    if unc.get('pct') is not None:
        us.append(['Total / الإجمالي', unc.get('total_tco2e'), None, None, unc.get('pct'), unc.get('absolute_tco2e')])
    _finish(us, rtl)
    os_ = wb.create_sheet('Offsets')
    ob, buys = extra.get('obligation') or (None, [])
    _head(os_, [('Item', 'البند'), ('Value', 'القيمة')])
    os_.append(['Offset share % / نسبة التعويض', float((ob or {}).get('offset_pct') or extra.get('offset_pct') or 0)])
    os_.append(['Required tCO2e / المطلوب', float(ob['required_tco2e']) if ob and ob.get('required_tco2e') is not None else
                "=ROUND((Summary!B2+Summary!B3)*B2/100,3)"])
    os_.append(['Estimate until submission / تقدير لحد التقديم', 'no' if ob and ob.get('required_tco2e') is not None else 'yes'])
    os_.append(['Deadline / آخر موعد', str((ob or {}).get('deadline_date') or '')])
    first = os_.max_row + 3
    os_.append([])
    os_.append(['Project / المشروع', 'Registry ref. / المرجع', 'tCO2e', 'Bought / اتشرت', 'Retired on / اتلغت'])
    for c in os_[os_.max_row]:
        c.font = Font(bold=True)
    for b in buys:
        os_.append([cell(b.get('project_name')), cell(b.get('registry_reference') or ''), float(b.get('quantity_tco2e') or 0),
                    str(b.get('purchase_date') or ''), str(b['retired_on']) if b.get('retired_on') else None])
    end = max(first, os_.max_row)
    os_.append(['Retired tCO2e / الملغى', f'=SUMIFS(C{first}:C{end},E{first}:E{end},"<>")'])
    os_.append(['Remaining tCO2e / المتبقي', f'=MAX(0,B3-B{os_.max_row})'])
    _finish(os_, rtl, {'A': 44, 'B': 22})
    au = wb.create_sheet('Audit')
    _head(au, [('When (Cairo time)', 'إمتى (توقيت القاهرة)'), ('Who', 'مين'), ('What', 'إيه'), ('Branch', 'الفرع'), ('Note', 'ملاحظة')])
    for r in extra.get('timeline') or []:
        au.append([cell(x) for x in r])
    _finish(au, rtl)
    ab = wb.create_sheet('About')
    _head(ab, [('Item', 'البند'), ('Value', 'القيمة')])
    for (en, ar), v in extra.get('about') or []:
        ab.append([f'{en} / {ar}', cell(v)])
    ab.append(['Note / تنبيه', 'The totals in Summary are formulas over the Activity sheet: change a quantity there and they '
               'recalculate. / الأرقام في الملخص ناتجة عن معادلات في شيت Activity.'])
    _finish(ab, rtl, {'A': 40, 'B': 90})
    wb.move_sheet('About', offset=-(len(wb.sheetnames) - 1))
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
