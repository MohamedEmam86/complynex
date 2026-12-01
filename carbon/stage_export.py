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

"""Excel of a stage document (carbon/stages.py): an "About" sheet, then one sheet per section with bilingual
headers, frozen header row, filters, number formats and right-to-left sheets when the reader is Arabic."""

import io
import re
from decimal import Decimal


from openpyxl import Workbook
from openpyxl.cell.cell import ILLEGAL_CHARACTERS_RE
from openpyxl.styles import Alignment, Font, PatternFill

HEAD_FILL = PatternFill('solid', fgColor='12303F')
HEAD_FONT = Font(bold=True, color='FFFFFF')


def cell(v):
    """A bilingual pair (en, ar) becomes 'en / ar' in Excel. Text people typed (notes, names) can never become a
    formula: a leading = + - @ gets an apostrophe, and characters Excel cannot store are dropped."""
    if isinstance(v, tuple):
        v = ' / '.join(str(x) for x in v)
    if isinstance(v, Decimal):
        return float(v)
    if isinstance(v, str):
        v = ILLEGAL_CHARACTERS_RE.sub('', v)
        if v[:1] in ('=', '+', '-', '@', '\t', '\r'):
            v = "'" + v
    return v


def _title(t, used):
    """Sheet title: '<en> - <ar>' cut to Excel's 31 characters, unique, without forbidden characters."""
    base = re.sub(r'[\[\]:*?/\\]', ' ', f"{t[0]}")[:28].strip() or 'Sheet'
    name, n = base, 2
    while name in used:
        name = f"{base[:26]} {n}"
        n += 1
    used.add(name)
    return name


def _widths(ws):
    for col in ws.columns:
        ws.column_dimensions[col[0].column_letter].width = max(12, min(60, max(len(str(c.value or '')) for c in col) + 2))


def workbook(doc, meta, rtl=True):
    """doc: stages.stage_doc / timeline_doc; meta: [(label (en, ar), value)] for the About sheet."""
    wb = Workbook()
    ws = wb.active
    ws.title = 'About'
    ws.sheet_view.rightToLeft = rtl
    ws.append(['Item / البند', 'Value / القيمة'])
    for c in ws[1]:
        c.font, c.fill = HEAD_FONT, HEAD_FILL
    for (en, ar), v in meta:
        ws.append([f'{en} / {ar}', cell(v)])
    ws.append([])
    ws.append(['Summary / الملخص', ''])
    ws.cell(ws.max_row, 1).font = Font(bold=True)
    for (en, ar), v in doc['summary']:
        ws.append([f'{en} / {ar}', cell(v)])
    _widths(ws)
    ws.freeze_panes = 'A2'
    used = {'About'}
    for s in doc['sections']:
        sh = wb.create_sheet(_title(s['title'], used))
        sh.sheet_view.rightToLeft = rtl
        sh.append([f'{en} / {ar}' for en, ar in s['columns']])
        for c in sh[1]:
            c.font, c.fill = HEAD_FONT, HEAD_FILL
            c.alignment = Alignment(wrap_text=True, vertical='top')
        for r in s['rows']:
            sh.append([cell(v) for v in r])
        for i in s['numeric']:
            for row in sh.iter_rows(min_row=2, min_col=i + 1, max_col=i + 1):
                for c in row:
                    if isinstance(c.value, (int, float)):
                        c.number_format = '#,##0.000'
        sh.freeze_panes = 'A2'
        if sh.max_row > 1:
            sh.auto_filter.ref = sh.dimensions
        _widths(sh)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
