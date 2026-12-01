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

"""Evidence pack for the verifier: the bill photos as branch/month/source, index.xlsx linking every file to its
entry (with the file's SHA-256), and the report PDF (the approved one when there is one)."""

import hashlib
import io
import os
import re
import zipfile

from openpyxl import Workbook
from openpyxl.styles import Font, PatternFill

from .stage_export import cell

_BAD = re.compile(r'[\\/:*?"<>|\x00-\x1f]+')
STORED = ('.jpg', '.jpeg', '.png', '.pdf', '.zip', '.xlsx', '.docx')


def safe_part(v, n=60):
    """One path component: no separators, no dots at the start, short (Arabic letters are kept)."""
    v = _BAD.sub(' ', str(v or '')).strip().lstrip('.').strip()
    return (v[:n].strip() or '-')


def zip_path(branch, month, source, entry_id, filename):
    name = safe_part(filename, 80)
    return '/'.join((safe_part(branch), safe_part(month), safe_part(source), f'{int(entry_id)}_{name}'))


def _sha(path):
    h = hashlib.sha256()
    with open(path, 'rb') as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b''):
            h.update(chunk)
    return h.hexdigest()


def build(entries, files, report, root, source_label, about, out):
    """entries: inventory entries; files: {entry id: [(filename, stored relative path, uploaded at)]};
    report: (filename, bytes) or None; root: the app root (files are read only inside root/uploads);
    out: path or file object the ZIP is written to (photos are streamed from disk, never all held in memory).
    Returns {'files': n, 'missing': n}."""
    up = os.path.realpath(os.path.join(root, 'uploads'))
    rows, n, missing, used = [], 0, 0, set()
    with zipfile.ZipFile(out, 'w', zipfile.ZIP_DEFLATED) as z:
        for e in entries:
            m = e['activity_month'].strftime('%Y-%m') if e.get('activity_month') else 'no-month'
            src = source_label(e)
            for fname, rel, at in files.get(e['id'], []):
                full = os.path.realpath(os.path.join(root, rel or ''))
                ok = bool(rel) and full.startswith(up + os.sep) and os.path.isfile(full)
                arc = zip_path(e.get('site_name') or '-', m, src[1] if isinstance(src, tuple) else src, e['id'], fname)
                while arc in used:
                    arc = arc.replace(f"/{int(e['id'])}_", f"/{int(e['id'])}_x", 1)
                sha = ''
                if ok:
                    sha = _sha(full)
                    used.add(arc)
                    z.write(full, arc, compress_type=zipfile.ZIP_STORED if arc.lower().endswith(STORED) else zipfile.ZIP_DEFLATED)
                    n += 1
                else:
                    missing += 1
                rows.append([e['id'], cell(e.get('site_name') or '-'), m, cell(src), float(e.get('quantity_raw') or e.get('quantity') or 0),
                             cell(e.get('unit_raw') or e.get('unit') or ''), float(e.get('tco2e') or 0), cell(arc) if ok else '',
                             cell(fname), sha, str(at or ''), 'yes' if ok else 'file missing / الملف مش موجود'])
            if not files.get(e['id']):
                rows.append([e['id'], cell(e.get('site_name') or '-'), m, cell(src), float(e.get('quantity_raw') or e.get('quantity') or 0),
                             cell(e.get('unit_raw') or e.get('unit') or ''), float(e.get('tco2e') or 0), '', '', '', '',
                             'no file / مفيش ملف'])
        if report:
            z.writestr(zipfile.ZipInfo(safe_part(report[0], 120), date_time=(2026, 1, 1, 0, 0, 0)), report[1],
                       compress_type=zipfile.ZIP_STORED)
        z.writestr(zipfile.ZipInfo('index.xlsx', date_time=(2026, 1, 1, 0, 0, 0)), _index(rows, about, report))
    return {'files': n, 'missing': missing}


def _index(rows, about, report):
    wb = Workbook()
    ws = wb.active
    ws.title = 'Files'
    ws.sheet_view.rightToLeft = True
    head = ['Entry / البند', 'Branch / الفرع', 'Month / الشهر', 'Source / المصدر', 'Quantity / الكمية', 'Unit / الوحدة',
            'tCO2e / طن مكافئ', 'File in this ZIP / الملف في الضغط', 'Original name / الاسم الأصلي', 'SHA-256',
            'Uploaded at / وقت الرفع', 'Status / الحالة']
    ws.append(head)
    for c in ws[1]:
        c.font, c.fill = Font(bold=True, color='FFFFFF'), PatternFill('solid', fgColor='12303F')
    for r in rows:
        ws.append(r)
    ws.freeze_panes = 'A2'
    if ws.max_row > 1:
        ws.auto_filter.ref = ws.dimensions
    for col, w in zip('ABCDEFGHIJKL', (10, 22, 10, 26, 14, 10, 14, 60, 30, 66, 20, 26)):
        ws.column_dimensions[col].width = w
    ab = wb.create_sheet('About')
    ab.sheet_view.rightToLeft = True
    ab.append(['Item / البند', 'Value / القيمة'])
    for (en, ar), v in about:
        ab.append([f'{en} / {ar}', cell(v)])
    ab.append(['Report / التقرير', cell(report[0]) if report else 'none yet / لسه مفيش تقرير متصدّر'])
    ab.column_dimensions['A'].width = 40
    ab.column_dimensions['B'].width = 80
    b = io.BytesIO()
    wb.save(b)
    return b.getvalue()
