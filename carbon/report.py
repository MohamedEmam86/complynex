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

"""The company's carbon footprint report: templates (header, footer, logo, consultant mention, sections, language)
and the content of the report for one period.

The figures come only from service.inventory (one engine). A report of an approved period is immutable: the
content key (template settings + the figures) identifies the stored copy; a change makes a new version."""

import base64
import hashlib
import json
import os
import re
from datetime import datetime

from database.db import get_db

from . import accounting as A
from . import service as S
from . import simple as X

SECTIONS = (('summary', ('Executive summary', 'الملخص التنفيذي')),
            ('boundary', ('Boundary and method', 'الحدود والمنهجية')),
            ('emissions', ('Emissions by source and branch', 'الانبعاثات حسب المصدر والفرع')),
            ('quality', ('Data quality and uncertainty', 'جودة البيانات وعدم اليقين')),
            ('offsets', ('Offsetting and certificates', 'التعويض والشهادات')),
            ('annex', ('Annex: bills and entries', 'ملحق: جدول الفواتير')))
SECTION_KEYS = tuple(k for k, _ in SECTIONS)
DEFAULT_SECTIONS = ('summary', 'boundary', 'emissions', 'quality', 'offsets')
LANGS = ('ar', 'en', 'both')
WHERE = ('footer', 'cover', 'both')
CLASSIFICATION = {'public': ('Public', 'عام'), 'internal': ('Internal', 'داخلي'), 'confidential': ('Confidential', 'سري')}
KIND_LABEL = {'electricity': ('Electricity', 'الكهرباء'), 'fuel': ('Vehicle fuel', 'وقود المركبات'),
              'generator': ('Generator fuel', 'وقود المولدات'), 'gas': ('Natural gas', 'الغاز الطبيعي'),
              'ac': ('Refrigerant gases', 'غازات التبريد')}
SCOPE_LABEL = {'scope1': ('Scope 1', 'النطاق 1'), 'scope2': ('Scope 2', 'النطاق 2'), 'scope3': ('Scope 3', 'النطاق 3')}
APPROACH_LABEL = {'operational_control': ('Operational control', 'السيطرة التشغيلية'),
                  'financial_control': ('Financial control', 'السيطرة المالية'),
                  'equity_share': ('Equity share', 'حصة الملكية')}
UNIT = ('tonnes of CO2 equivalent', 'طن مكافئ ثاني أكسيد الكربون')
LOGO_MAX = 2 * 1024 * 1024
_COLOR = re.compile(r'^#[0-9A-Fa-f]{6}$')
_SVG_BAD = re.compile(r'<(?:\w+:)?script|<(?:\w+:)?style|@import|url\(\s*["\']?(?!#)|<foreignobject|<!entity|<!doctype|<iframe|<embed|<object|\bon[a-z]+\s*=|javascript:|'
                      r'(?:xlink:)?href\s*=\s*["\'](?!#|data:image/(?:png|jpeg);base64,)', re.I)
CONSULTANT_LOGO = os.path.join('static', 'images', 'academy', 'integrys-emblem-128.png')


# --------------------------------------------------------------------------- pure helpers
def _text(v, n):
    v = (v or '').strip()
    return v[:n] or None


def _on(data, key):
    return str(data.get(key) or '').lower() in ('1', 'on', 'true', 'yes')


def clean_template(data):
    """Form -> template values; raises CarbonError with a plain message."""
    name = _text(data.get('name'), 120)
    if not name:
        raise S.CarbonError(S.N_('give the template a name'))
    lang = data.get('lang') if data.get('lang') in LANGS else 'ar'
    color = (data.get('primary_color') or '').strip() or '#0F7F74'
    if not _COLOR.match(color):
        raise S.CarbonError(S.N_('the colour must look like #0F7F74'))
    cls = data.get('classification') if data.get('classification') in CLASSIFICATION else 'internal'
    getlist = getattr(data, 'getlist', None)
    picked = getlist('sections') if getlist else (data.get('sections') or [])
    sections = [k for k in SECTION_KEYS if k in picked]
    if not sections:
        raise S.CarbonError(S.N_('choose at least one section'))
    where = data.get('consultant_where') if data.get('consultant_where') in WHERE else 'footer'
    return {'name': name, 'lang': lang, 'company_name_ar': _text(data.get('company_name_ar'), 200),
            'company_name_en': _text(data.get('company_name_en'), 200), 'subtitle': _text(data.get('subtitle'), 300),
            'primary_color': color.upper(), 'footer_text': _text(data.get('footer_text'), 500),
            'page_numbers': _on(data, 'page_numbers'), 'issue_date': _on(data, 'issue_date'), 'classification': cls,
            'sections': sections, 'cover': _on(data, 'cover'), 'consultant_on': _on(data, 'consultant_on'),
            'consultant_where': where, 'consultant_logo': _on(data, 'consultant_logo'),
            'consultant_about': _on(data, 'consultant_about'),
            'consultant_name': _text(data.get('consultant_name'), 200) or 'Integrys Consulting',
            'consultant_about_text': _text(data.get('consultant_about_text'), 2000),
            'consultant_reg': _text(data.get('consultant_reg'), 120), 'is_default': _on(data, 'is_default')}


def check_logo(data, filename=''):
    """Bytes of an uploaded logo -> (mime, extension). PNG, JPEG or a plain SVG (no scripts, no external links)."""
    if not data:
        raise S.CarbonError(S.N_('the logo file is empty'))
    if len(data) > LOGO_MAX:
        raise S.CarbonError(S.N_('the logo is larger than 2 MB'))
    if data[:8] == b'\x89PNG\r\n\x1a\n' or data[:3] == b'\xff\xd8\xff':
        _check_raster(data)
        return ('image/png', 'png') if data[:1] == b'\x89' else ('image/jpeg', 'jpg')
    try:
        txt = data.decode('utf-8')
    except UnicodeDecodeError:
        txt = ''
    if '<svg' in txt.lower() and filename.lower().endswith('.svg'):
        if _SVG_BAD.search(txt):
            raise S.CarbonError(S.N_('this SVG contains scripts or external links: save it again as a plain image'))
        return 'image/svg+xml', 'svg'
    raise S.CarbonError(S.N_('the logo must be a PNG, JPG or SVG image'))


def _check_raster(data):
    """The image really decodes (a broken file would make every report fail) and is of a sane size."""
    import io
    from PIL import Image
    try:
        with Image.open(io.BytesIO(data)) as im:
            if im.width * im.height > 25_000_000:
                raise S.CarbonError(S.N_('the logo image is too large: save it smaller'))
            im.load()
    except S.CarbonError:
        raise
    except Exception:
        raise S.CarbonError(S.N_('the logo file is damaged or not a real image'))


def template_key(t):
    """The settings that change what the PDF shows (not its name, dates or who edited it)."""
    keep = ('lang', 'company_name_ar', 'company_name_en', 'subtitle', 'primary_color', 'logo_sha256', 'footer_text',
            'page_numbers', 'issue_date', 'classification', 'sections', 'cover', 'consultant_on', 'consultant_where',
            'consultant_logo', 'consultant_about', 'consultant_name', 'consultant_about_text', 'consultant_reg')
    return {k: t.get(k) for k in keep}


def content_key(t, figures_hash, period_id, status, extra=None):
    """extra: whatever else the PDF shows that can change while the figures do not (approvers, offsets)."""
    raw = json.dumps({'t': template_key(t), 'f': figures_hash, 'p': int(period_id), 's': status, 'x': extra},
                     sort_keys=True, ensure_ascii=False, default=str)
    return hashlib.sha256(raw.encode('utf-8')).hexdigest()


def source_label(e):
    if e.get('scope') == 'scope2' and (e.get('basis') or 'location') == 'market':
        return ('Renewable energy certificate (market-based)', 'شهادة طاقة متجددة (حسب السوق)')
    k = X.kind_of(e)
    if k in KIND_LABEL:
        return KIND_LABEL[k]
    act = e.get('activity') or e.get('category') or '-'
    return (act, act)


def pct_rows(groups, total):
    """{label: t} -> [(label, t, %)] largest first."""
    out = sorted(groups.items(), key=lambda kv: -kv[1])
    return [(k, round(v, 3), round(100.0 * v / total, 1) if total else None) for k, v in out]


def breakdown(entries):
    """Location-based figures by source and by branch (entries counted in the totals, no market instruments)."""
    from .engine import is_reported_separately
    src, br = {}, {}
    for e in entries:
        if is_reported_separately(e) or (e.get('basis') or 'location') == 'market':
            continue
        t = float(e.get('tco2e') or 0)
        s = (source_label(e), SCOPE_LABEL.get(e.get('scope'), ('', '')))
        src[s] = src.get(s, 0.0) + t
        b = e.get('site_name') or '-'
        br[b] = br.get(b, 0.0) + t
    return src, br


def company_breakdown(entries):
    """For the company screens: [(kind, t, %)] by what was used (electricity, vehicle fuel...) and [(branch, t, %)],
    location-based figures counted in the totals."""
    from .engine import is_reported_separately
    kinds, br = {}, {}
    for e in entries:
        if is_reported_separately(e) or (e.get('basis') or 'location') == 'market':
            continue
        t = float(e.get('tco2e') or 0)
        k = X.kind_of(e) or 'other'
        kinds[k] = kinds.get(k, 0.0) + t
        b = e.get('site_name') or '-'
        br[b] = br.get(b, 0.0) + t
    return pct_rows(kinds, sum(kinds.values())), pct_rows(br, sum(br.values()))


# --------------------------------------------------------------------------- templates (database)
def _rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args).fetchall()]


def templates(db=None):
    db = db or get_db()
    try:
        return _rows(db, "SELECT * FROM carbon_report_templates ORDER BY is_default DESC, id")
    except Exception:
        db.rollback()
        return []


def template(tid=None, company=None, db=None):
    """The asked template, else the default one; a first default template is made from the company name."""
    db = db or get_db()
    ts = templates(db)
    if tid:
        t = next((x for x in ts if x['id'] == tid), None)
        if t:
            return t
    if ts:
        return ts[0]
    db.execute("""INSERT INTO carbon_report_templates (name, company_name_ar, company_name_en, is_default)
                  VALUES (%s, %s, %s, TRUE)""", ('تقرير الهيئة / Regulator report', company, company))
    db.commit()
    return templates(db)[0]


def save_template(tid, values, user, logo=None, remove_logo=False, db=None):
    """values from clean_template; logo = (bytes, filename) or None. Returns the template id."""
    from flask import current_app
    db = db or get_db()
    v = dict(values)
    if logo:
        data, name = logo
        mime, ext = check_logo(data, name)
        sha = hashlib.sha256(data).hexdigest()
        rel = os.path.join('uploads', 'carbon_reports', f'logo_{sha[:16]}.{ext}').replace('\\', '/')
        full = os.path.join(current_app.root_path, rel)
        os.makedirs(os.path.dirname(full), exist_ok=True)
        if not os.path.exists(full):
            with open(full + '.part', 'wb') as fh:
                fh.write(data)
            os.replace(full + '.part', full)
        v.update(logo_path=rel, logo_mime=mime, logo_sha256=sha)
    elif remove_logo:
        v.update(logo_path=None, logo_mime=None, logo_sha256=None)
    v['sections'] = json.dumps(v['sections'])
    now = datetime.now()
    if v.get('is_default'):
        db.execute("UPDATE carbon_report_templates SET is_default = FALSE")
    if tid:
        cols = ', '.join(f'{k} = %s' for k in v)
        db.execute(f"UPDATE carbon_report_templates SET {cols}, updated_by = %s, updated_at = %s WHERE id = %s",
                   (*v.values(), user.id, now, tid))
    else:
        cols = ', '.join(v)
        tid = db.execute(f"INSERT INTO carbon_report_templates ({cols}, created_by, updated_by, updated_at) "
                         f"VALUES ({', '.join(['%s'] * len(v))}, %s, %s, %s) RETURNING id",
                         (*v.values(), user.id, user.id, now)).fetchone()['id']
    if not db.execute("SELECT 1 FROM carbon_report_templates WHERE is_default").fetchone():
        db.execute("UPDATE carbon_report_templates SET is_default = TRUE WHERE id = %s", (tid,))
    db.commit()
    return tid


def _file(rel):
    """Absolute path of a stored upload, only inside the app's uploads folder."""
    from flask import current_app
    if not rel:
        return None
    root = os.path.realpath(os.path.join(current_app.root_path, 'uploads'))
    full = os.path.realpath(os.path.join(current_app.root_path, rel))
    return full if full.startswith(root + os.sep) and os.path.isfile(full) else None


def data_uri(path, mime):
    if not path:
        return None
    with open(path, 'rb') as fh:
        return f"data:{mime};base64,{base64.b64encode(fh.read()).decode('ascii')}"


def logo_uri(t):
    return data_uri(_file(t.get('logo_path')), t.get('logo_mime') or 'image/png')


def consultant_logo_uri():
    from flask import current_app
    p = os.path.join(current_app.root_path, CONSULTANT_LOGO)
    return data_uri(p, 'image/png') if os.path.isfile(p) else None


# --------------------------------------------------------------------------- the content of one report
def _names(db, ids):
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    return {r['id']: r['name'] for r in _rows(db, """SELECT id, COALESCE(NULLIF(trim(COALESCE(first_name, '') || ' ' ||
                                                   COALESCE(last_name, '')), ''), email) AS name FROM users
                                                   WHERE id = ANY(%s)""", (ids,))}


def report_doc(period_id, db=None):
    """Everything the report shows for one period, from the one inventory."""
    from . import stages as ST
    from .calc_export import factor_of
    db = db or get_db()
    inv = S.inventory(period_id, db)
    p, t, wf = inv['period'], inv['totals'], inv['workflow']
    src, br = breakdown(inv['entries'])
    ov = X.overview(period_id, X.sites_for(None, True, db), db)
    unc = S.inventory_uncertainty(period_id, db)
    ob, buys = ST.obligation(period_id, db)
    names = _names(db, [wf.get('prepared_by'), wf.get('reviewed_by'), wf.get('approved_by')])
    crit = [i for i in inv['dq']['issues'] if i['severity'] == 'critical']
    warn = [i for i in inv['dq']['issues'] if i['severity'] != 'critical']
    pct = (ob or {}).get('offset_pct')
    if pct is None:
        pct = S.param('carbon.offset_pct', None)
    offset_pct = float(20 if pct in (None, '') else pct)
    # before the report is submitted the obligation is only an estimate (declared Scope 1 + 2 x the offset share)
    required = (float(ob['required_tco2e']) if ob and ob.get('required_tco2e') is not None
                else round((t['scope1'] + t['scope2_location']) * offset_pct / 100.0, 3))
    retired = round(sum(float(x.get('quantity_tco2e') or 0) for x in buys if x.get('retired_on')), 3)
    bought = round(sum(float(x.get('quantity_tco2e') or 0) for x in buys), 3)
    deadline = (ob or {}).get('deadline_date') or ST.offset_deadline(p.get('submitted_to_fra_at'),
                                                                     S.param('carbon.offset_deadline_days', None))
    signers = {'prepared': (names.get(wf.get('prepared_by')), wf.get('prepared_at')),
               'reviewed': (names.get(wf.get('reviewed_by')), wf.get('reviewed_at')),
               'approved': (names.get(wf.get('approved_by')), wf.get('approved_at'))}
    return {
        'inv': inv, 'period': p, 'totals': t, 'workflow': wf, 'locked': A.is_locked(wf),
        'figures_hash': ST.inventory_hash(inv['entries']),
        'by_source': pct_rows(src, sum(src.values())), 'by_branch': pct_rows(br, sum(br.values())),
        'progress': ov['progress'], 'branches': len(ov['grids']),
        'approach': APPROACH_LABEL.get(inv['cfg'].get('consolidation_approach') or 'operational_control'),
        'scopes': [SCOPE_LABEL[s] for s in inv['enabled']],
        'factors': inv['factors_used'], 'gwp': sorted({e.get('gwp_basis_used') for e in inv['entries'] if e.get('gwp_basis_used')}),
        'dq_critical': crit, 'dq_warnings': warn, 'uncertainty': unc,
        'offset_pct': offset_pct, 'offset_required': required, 'offset_estimated': not ob, 'offset_bought': bought, 'offset_retired': retired,
        'offset_remaining': round(max(0.0, required - retired), 3),
        'offset_deadline': deadline, 'offset_buys': buys,
        'signers': signers,
        'shown_key': {'signers': signers, 'offsets': [(x.get('id'), str(x.get('quantity_tco2e')), str(x.get('retired_on')))
                                                     for x in buys], 'required': required, 'deadline': deadline},
        'annex': [(e.get('site_name') or '-', e['activity_month'].strftime('%Y-%m') if e.get('activity_month') else '-',
                   source_label(e), float(e.get('quantity_raw') or e.get('quantity') or 0), e.get('unit_raw') or e.get('unit') or '',
                   factor_of(e), float(e.get('tco2e') or 0)) for e in inv['entries']],
    }
