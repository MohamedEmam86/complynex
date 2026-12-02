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

"""
Carbon — the simple company experience (branch officers, the company coordinator) and the consultant's
"needs your review" queue.

Nothing here computes emissions. A bill the branch could read becomes ordinary activity entries through
service.add_entry (one entry per month the bill covers, the quantity split by days); a bill it could not read
waits in carbon_bills until the consultant enters the figure, which again goes through service.add_entry.
So every figure the company sees is the figure of the consultant's pages.

The first half of the file is pure (no Flask, no DB) and unit-tested; the second half talks to the database.
"""

import calendar
import json
import os
from datetime import date, datetime

from database.db import get_db

from . import service as S

# --------------------------------------------------------------------------- pure helpers
KINDS = ('electricity', 'fuel', 'generator', 'gas', 'ac', 'other')
KIND_UNIT = {'electricity': 'kWh', 'fuel': 'litre', 'generator': 'litre', 'gas': 'm3', 'ac': 'kg', 'other': None}
# a refrigerant recharge needs the gas type and the kilograms, and a bill of an unknown type needs a source:
# always read by the consultant
CONSULTANT_ONLY = ('ac', 'other')
HELP_REASONS = ('cant_read', 'amount_only', 'unknown_type', 'refrigerant', 'no_source')
RETURN_REASONS = ('unclear_photo', 'wrong_month', 'number_mismatch', 'missing_page', 'other')

# cell states shown to the company (assist.site_checklist states + two of the bill queue)
HELP, RETURNED = 'help', 'returned'
DONE_STATES = ('done', 'zero', 'not_applicable', 'out_of_boundary')


def kind_of(f):
    """The simple kind of a factor / entry row (category + unit), or None for a source the simple screens do
    not ask a branch about (Scope 3, market-based instruments...)."""
    if not f:
        return None
    cat = (f.get('category') or '').lower()
    unit = (f.get('unit') or f.get('factor_unit') or '').lower()
    if f.get('scope') == 'scope2' and 'electric' in cat:
        return 'electricity'
    if f.get('scope') != 'scope1':
        return None
    if 'fugitive' in cat:
        return 'ac'
    if 'mobile' in cat:
        return 'fuel'
    if 'stationary' in cat:
        return 'gas' if unit in ('m3', 'm³', 'scm') else 'generator'
    return None


def month_start(d):
    return date(d.year, d.month, 1)


def month_span(m_from, m_to):
    """Month starts from m_from to m_to inclusive (m_to before m_from: just m_from)."""
    a, b = month_start(m_from), month_start(m_to or m_from)
    if b < a:
        b = a
    out, y, m = [], a.year, a.month
    while (y, m) <= (b.year, b.month):
        out.append(date(y, m, 1))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def split_by_days(qty, m_from, m_to):
    """A bill that covers several months: its quantity split over the months by their number of days.
    The parts add up to the quantity exactly (the last month takes the rounding remainder)."""
    months = month_span(m_from, m_to)
    if len(months) == 1:
        return [(months[0], float(qty))]
    days = [calendar.monthrange(m.year, m.month)[1] for m in months]
    tot = float(sum(days))
    parts = [round(float(qty) * d / tot, 4) for d in days[:-1]]
    parts.append(round(float(qty) - sum(parts), 4))
    return list(zip(months, parts))


def reference(code, month, site_id, cur_entries, prev_entries):
    """What to compare a new bill with: the same month of the previous period, else the latest earlier month of
    this period. Returns (monthly quantity, month) or None."""
    sid = str(site_id or '')

    def mine(rows):
        return [e for e in rows if str(e.get('site_id') or '') == sid and (e.get('factor_code') or e.get('f_code')) == code
                and e.get('activity_month') and (e.get('data_status') or 'measured') == 'measured'
                and (e.get('basis') or 'location') != 'market']
    same = [e for e in mine(prev_entries) if e['activity_month'].month == month.month]
    if same:
        m = same[0]['activity_month']
        return sum(float(e.get('quantity_raw') or e.get('quantity') or 0) for e in same if e['activity_month'] == m), m
    earlier = sorted({e['activity_month'] for e in mine(cur_entries) if e['activity_month'] < month})
    if earlier:
        m = earlier[-1]
        return sum(float(e.get('quantity_raw') or e.get('quantity') or 0) for e in mine(cur_entries) if e['activity_month'] == m), m
    return None


def outlier(qty, n_months, ref, pct):
    """{'ref', 'ref_month', 'change_pct'} when the monthly quantity moved more than pct % from the reference."""
    if not ref or not n_months or pct in (None, ''):
        return None
    ref_qty, ref_month = ref
    if not ref_qty:
        return None
    monthly = float(qty) / n_months
    change = (monthly - float(ref_qty)) / float(ref_qty) * 100.0
    out = {'ref': float(ref_qty), 'ref_month': ref_month, 'change_pct': round(change)}
    return out if abs(change) > float(pct) else dict(out, ok=True)


def overlay(checklist, bills, kind_by_code):
    """The company grid of one site: assist.site_checklist rows, with the cells a bill waits on marked
    'help' (with the consultant) or 'returned' (the consultant sent it back). A waiting bill whose source the
    site has no row for gets a row of its own. Each cell keeps its entry ids and gains 'bill_id'."""
    rows = []
    for r in checklist.get('rows', []):
        rows.append(dict(r, kind=kind_by_code.get(r['code']), cells=[dict(c, bill_id=None) for c in r['cells']]))
    months = [c['month'] for c in rows[0]['cells']] if rows else []
    for b in bills:
        if b.get('status') not in ('needs_help', 'returned'):
            continue
        span = set(month_span(b['month_from'], b.get('month_to'))) if b.get('month_from') else set()
        target = [r for r in rows if b.get('factor_code') and r['code'] == b['factor_code']] or \
                 [r for r in rows if not b.get('factor_code') and r.get('kind') == b['kind']]
        if not target and span:
            target = [{'code': b.get('factor_code'), 'activity': None, 'scope': None, 'kind': b['kind'], 'extra': True,
                       'cells': [{'month': m, 'state': 'missing', 'entry_ids': [], 'bill_id': None} for m in months]}]
            rows.append(target[0])
        for r in target[:1]:
            for c in r['cells']:
                if c['month'] in span and (c['state'] not in DONE_STATES or b['status'] == 'returned'):
                    c['state'] = HELP if b['status'] == 'needs_help' else RETURNED
                    c['bill_id'] = b['id']
    done = sum(1 for r in rows for c in r['cells'] if c['state'] in DONE_STATES)
    total = sum(len(r['cells']) for r in rows)
    return {'rows': rows, 'done': done, 'total': total, 'missing': total - done}


def progress(grids):
    """Bills collected / bills expected over all sites (one definition for every simple page)."""
    done = sum(g['done'] for g in grids)
    total = sum(g['total'] for g in grids)
    return {'done': done, 'total': total, 'missing': total - done,
            'pct': round(100.0 * done / total) if total else None}


STAGES = ('collect', 'consultant', 'management', 'verifier', 'submit')


def stage(wf_status, fra_status):
    """Where the file is on its way to the regulator (1..5)."""
    wf = wf_status or 'preparing'
    fra = fra_status or 'Draft'
    if fra == 'Submitted':
        return 5
    if wf == 'approved':
        return 5 if fra == 'Certified' else 4
    if wf == 'reviewed':
        return 3
    if wf == 'in_review':
        return 2
    return 1


def todo(site_grids, returned):
    """What the company owes now, most urgent first: bills returned by the consultant, months with no bill,
    bills without their photo. site_grids: [(site, grid)]."""
    out = [{'type': 'returned', 'site': b.get('site_name'), 'site_id': b.get('site_id'), 'bill': b} for b in returned]
    for site, g in site_grids:
        for r in g['rows']:
            for c in r['cells']:
                if c['state'] in ('missing', 'no_evidence'):
                    out.append({'type': c['state'], 'site': site['name'], 'site_id': site['id'], 'kind': r.get('kind'),
                                'code': r['code'], 'activity': r.get('activity'), 'month': c['month'],
                                'entry_ids': c.get('entry_ids') or []})
    order = {'returned': 0, 'missing': 1, 'no_evidence': 2}
    out.sort(key=lambda x: (order[x['type']], x.get('month') or date.min, x.get('site') or ''))
    return out


# --------------------------------------------------------------------------- database
ALLOWED_PHOTO = ('.jpg', '.jpeg', '.png', '.pdf')
MAX_PHOTO = 10 * 1024 * 1024


def _rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args).fetchall()]


def log(period_id, kind, user_id=None, bill_id=None, site_id=None, note=None, details=None, db=None):
    db = db or get_db()
    try:
        db.execute("""INSERT INTO carbon_events (reporting_period_id, kind, bill_id, site_id, user_id, note, details)
                      VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                   (period_id, kind, bill_id, site_id, user_id, note, json.dumps(details, default=str) if details else None))
        db.commit()
    except Exception:
        db.rollback()


def events(period_id, db=None, limit=None):
    db = db or get_db()
    sql = """SELECT e.*, COALESCE(u.first_name || ' ' || u.last_name, u.email, '-') AS user_name, s.name AS site_name
             FROM carbon_events e LEFT JOIN users u ON u.id = e.user_id LEFT JOIN carbon_sites s ON s.id = e.site_id
             WHERE e.reporting_period_id = %s ORDER BY e.at DESC, e.id DESC"""
    return _rows(db, sql + (f" LIMIT {int(limit)}" if limit else ''), (period_id,))


def factors_by_code(db=None):
    db = db or get_db()
    out = {}
    for f in _rows(db, "SELECT * FROM carbon_emission_factors ORDER BY factor_code, effective_from NULLS FIRST, id"):
        out[f['factor_code']] = f           # latest version wins
    return out


def sites_for(user, see_all, db=None):
    """Active sites this user works on: all of them for the company coordinator / consultant, else the sites he is
    responsible for."""
    db = db or get_db()
    rows = _rows(db, """SELECT s.*, COALESCE(u.first_name || ' ' || u.last_name, u.email) AS responsible_name
                        FROM carbon_sites s LEFT JOIN users u ON u.id = s.responsible_user_id
                        WHERE s.is_active ORDER BY s.name""")
    return rows if see_all else [s for s in rows if s.get('responsible_user_id') == user.id]


def bills(period_id, db=None, site_id=None, status=None):
    db = db or get_db()
    sql = """SELECT b.*, s.name AS site_name, COALESCE(u.first_name || ' ' || u.last_name, u.email) AS created_by_name,
                    COALESCE(r.first_name || ' ' || r.last_name, r.email) AS returned_by_name
             FROM carbon_bills b LEFT JOIN carbon_sites s ON s.id = b.site_id LEFT JOIN users u ON u.id = b.created_by
             LEFT JOIN users r ON r.id = b.returned_by WHERE b.reporting_period_id = %s"""
    args = [period_id]
    if site_id:
        sql += " AND b.site_id = %s"
        args.append(site_id)
    if status:
        sql += " AND b.status = ANY(%s)"
        args.append(list(status) if isinstance(status, (list, tuple)) else [status])
    return _rows(db, sql + " ORDER BY b.created_at DESC, b.id DESC", tuple(args))


def bill(bill_id, db=None):
    db = db or get_db()
    r = db.execute("""SELECT b.*, s.name AS site_name, s.responsible_user_id,
                             COALESCE(u.first_name || ' ' || u.last_name, u.email) AS created_by_name
                      FROM carbon_bills b LEFT JOIN carbon_sites s ON s.id = b.site_id
                      LEFT JOIN users u ON u.id = b.created_by WHERE b.id = %s""", (bill_id,)).fetchone()
    return dict(r) if r else None


MONTHLY_KINDS = ('electricity', 'fuel', 'generator', 'gas')   # a bill every month; AC is a yearly recharge


def _kinds(v):
    if isinstance(v, str):
        try:
            v = json.loads(v)
        except ValueError:
            v = []
    return [k for k in (v or []) if k in KINDS]


def expected_codes(period_id, site_ids, db=None, fmap=None, ctx=None):
    """{site id: [factor codes]} the company said the branch uses (carbon_sites.simple_kinds), each kind resolved
    like code_for: the source the site already reports for it, else the consultant's choice for the kind. A kind
    with no source yet is left out (the consultant sets the source)."""
    db = db or get_db()
    ids = [int(i) for i in site_ids if i]
    if not ids:
        return {}
    try:
        rows = _rows(db, "SELECT id, simple_kinds FROM carbon_sites WHERE id = ANY(%s)", (ids,))
    except Exception:
        db.rollback()
        return {}
    wanted = {r['id']: [k for k in _kinds(r.get('simple_kinds')) if k in MONTHLY_KINDS] for r in rows}
    if not any(wanted.values()):
        return {}
    fmap = fmap if fmap is not None else factors_by_code(db)
    if ctx is None:
        p = S.period(period_id, db)
        pr = S.prior_period(p, db) if p else None
        rows = S.entries(period_id, db) + (S.entries(pr['id'], db) if pr else [])
    else:
        rows = ctx['cur'] + ctx['prev']
    used = {}
    for e in rows:
        c = e.get('factor_code') or e.get('f_code')
        if e.get('site_id') in wanted and (e.get('basis') or 'location') != 'market' and c in fmap:
            k = (e['site_id'], kind_of(fmap[c]))
            used.setdefault(k, {})
            used[k][c] = used[k].get(c, 0) + 1
    cfg = S.config(db).get('simple_sources') or {}
    if isinstance(cfg, str):
        try:
            cfg = json.loads(cfg)
        except ValueError:
            cfg = {}
    out = {}
    for sid, kinds in wanted.items():
        codes = []
        for k in kinds:
            hist = used.get((sid, k))
            c = max(hist, key=hist.get) if hist else cfg.get(k)
            if c in fmap and c not in codes:
                codes.append(c)
        if codes:
            out[sid] = codes
    return out


def site_grid(period_id, site_id, db=None, fmap=None, site_bills=None, extra=None, ctx=None):
    """extra: factor codes expected from the site's answers (None: looked up). ctx: S.site_tasks_context, shared
    by all the branches of one page."""
    db = db or get_db()
    fmap = fmap if fmap is not None else factors_by_code(db)
    ctx = ctx or S.site_tasks_context(period_id, db)
    if extra is None:
        extra = expected_codes(period_id, [site_id], db, fmap, ctx).get(site_id, [])
    checklist, months = S.site_tasks(period_id, site_id, extra_codes=extra, db=db, ctx=ctx)
    kb = {c: kind_of(f) for c, f in fmap.items()}
    g = overlay(checklist, site_bills if site_bills is not None else bills(period_id, db, site_id=site_id), kb)
    g['months'] = months
    return g


def overview(period_id, sites, db=None):
    """Grids of the given sites, the overall progress and the to-do list."""
    db = db or get_db()
    fmap = factors_by_code(db)
    allb = bills(period_id, db)
    by_site = {}
    for b in allb:
        by_site.setdefault(b['site_id'], []).append(b)
    ctx = S.site_tasks_context(period_id, db)          # entries, months and evidence: once for all the branches
    grids = []
    extra = expected_codes(period_id, [s['id'] for s in sites], db, fmap, ctx)
    for s in sites:
        grids.append((s, site_grid(period_id, s['id'], db, fmap, by_site.get(s['id'], []), extra.get(s['id'], []), ctx)))
    ids = {s['id'] for s in sites}
    returned = [b for b in allb if b['status'] == 'returned' and b['site_id'] in ids]
    return {'grids': grids, 'progress': progress([g for _, g in grids]), 'todo': todo(grids, returned),
            'help': [b for b in allb if b['status'] == 'needs_help' and b['site_id'] in ids], 'returned': returned}


def code_for(kind, site_id, period_id, db=None, fmap=None):
    """The factor code a bill of this kind is recorded with: the source this site already reports for the kind,
    else the consultant's choice for the kind (carbon_scope_config.simple_sources), else None (the consultant
    decides)."""
    db = db or get_db()
    fmap = fmap if fmap is not None else factors_by_code(db)
    p = S.period(period_id, db)
    pr = S.prior_period(p, db) if p else None
    used = {}
    for e in S.entries(period_id, db) + (S.entries(pr['id'], db) if pr else []):
        if str(e.get('site_id') or '') == str(site_id) and (e.get('basis') or 'location') != 'market':
            c = e.get('factor_code') or e.get('f_code')
            if c in fmap and kind_of(fmap[c]) == kind:
                used[c] = used.get(c, 0) + 1
    if used:
        return max(used, key=used.get)
    cfg = S.config(db).get('simple_sources') or {}
    if isinstance(cfg, str):
        try:
            cfg = json.loads(cfg)
        except ValueError:
            cfg = {}
    c = cfg.get(kind)
    return c if c in fmap else None


def check_photo(file):
    """(ok, error message key)."""
    if not file or not file.filename:
        return False, 'photo_required'
    ext = os.path.splitext(file.filename.lower())[1]
    if ext not in ALLOWED_PHOTO:
        return False, 'photo_type'
    from utils.file_validator import validate_file
    ok, err = validate_file(file, upload_type='any')
    if not ok:
        return False, 'photo_invalid'
    file.stream.seek(0, os.SEEK_END)
    size = file.stream.tell()
    file.stream.seek(0)
    if size > MAX_PHOTO:
        return False, 'photo_size'
    return True, None


def save_photo(file, period_id, bill_id):
    from flask import current_app
    from utils.file_validator import secure_filename_strict
    safe = secure_filename_strict(file.filename)
    rel_dir = os.path.join('uploads', 'carbon_bills', str(period_id), str(bill_id))
    full_dir = os.path.join(current_app.root_path, rel_dir)
    os.makedirs(full_dir, exist_ok=True)
    file.save(os.path.join(full_dir, safe))
    return os.path.join(rel_dir, safe).replace('\\', '/'), file.filename[:255]


def _attach_photo(entry_ids, b, user_id, db):
    """The bill photo becomes the evidence of every entry made from it (the consultant's pages see it)."""
    if not b.get('photo_path'):
        return
    from flask import current_app
    try:
        size = os.path.getsize(os.path.join(current_app.root_path, b['photo_path']))
    except OSError:
        size = None
    for eid in entry_ids:
        db.execute("""INSERT INTO generic_attachments (module, record_type, record_id, filename, file_path, file_size,
                      description, uploaded_by, uploaded_at) VALUES ('carbon', 'carbon_entry', %s, %s, %s, %s, %s, %s, %s)""",
                   (eid, b.get('photo_name') or 'bill', b['photo_path'], size, f"bill #{b['id']}", user_id,
                    datetime.now().strftime('%Y-%m-%d %H:%M:%S')))
    db.commit()


def _make_entries(b, code, qty, unit, user_id, db, note=None):
    """service.add_entry once per month the bill covers. Returns (entry ids, total tCO2e)."""
    ids, total = [], 0.0
    try:
        for m, q in split_by_days(qty, b['month_from'], b.get('month_to')):
            notes = [f"bill #{b['id']}"]
            if b.get('month_to') and b['month_to'] != b['month_from']:
                notes.append(f"covers {b['month_from']:%Y-%m}..{b['month_to']:%Y-%m}, split by days")
            if note:
                notes.append(note)
            rid, res = S.add_entry(b['reporting_period_id'], {'factor_code': code, 'activity_month': m.strftime('%Y-%m'),
                                                              'quantity': q, 'unit': unit, 'site_id': b.get('site_id'),
                                                              'notes': '; '.join(notes)}, user_id, db)
            ids.append(rid)
            total += float(res.get('tco2e') or 0)
    except Exception:
        db.rollback()
        for rid in ids:          # all months or none
            S.delete_entry(rid, db)
        raise
    return ids, round(total, 3)


def _drop_entries(ids, db):
    """Delete entries a bill made (ids that no longer exist are skipped)."""
    for eid in ids or []:
        try:
            S.delete_entry(eid, db)
        except S.CarbonError:
            db.rollback()


def _covered(period_id, site_id, kind, code, months, db, except_bill=None):
    """True when one of these months already has this bill: a measured entry of the same source and site, or a
    bill of the same kind (not returned) covering it. Stops a double tap or a second upload counting twice."""
    if not months:
        return False
    if code:
        r = db.execute("""SELECT 1 FROM carbon_activity_entries WHERE reporting_period_id = %s AND site_id = %s
                          AND factor_code = %s AND activity_month = ANY(%s) LIMIT 1""",
                       (period_id, site_id, code, list(months))).fetchone()
        if r:
            return True
    for b in bills(period_id, db, site_id=site_id, status=('recorded', 'needs_help')):
        if b['id'] == except_bill or b['kind'] != kind or not b.get('month_from'):
            continue
        if set(month_span(b['month_from'], b.get('month_to'))) & set(months):
            return True
    return False


def _period_month(period_id, m, db):
    p = S.period(period_id, db)
    if not p or not (month_start(p['start_date']) <= m <= p['end_date']):
        raise S.CarbonError(S.N_('choose a month inside the reporting period'))
    if m > date.today():
        raise S.CarbonError(S.N_('a bill cannot be for a future month'))


def submit(period_id, site_id, kind, data, file, user, db=None):
    """A branch uploads a bill. data: month_from 'YYYY-MM', month_to (optional), quantity, help ('1' when the
    officer cannot read it), amount_egp (fuel bought by amount), note.
    Returns (bill id, {'tco2e', 'status', 'outlier'})."""
    db = db or get_db()
    if kind not in KINDS:
        raise S.CarbonError(S.N_('choose the type of bill'))
    S.ensure_unlocked(period_id, db)
    m_from = S._date((data.get('month_from') or '')[:7] + '-01') if data.get('month_from') else None
    if not m_from:
        raise S.CarbonError(S.N_('choose the month of the bill'))
    m_to = S._date((data.get('month_to') or '')[:7] + '-01') if data.get('month_to') and data.get('multi') == '1' else None
    if m_to == m_from:
        m_to = None
    if m_to and m_to < m_from:
        raise S.CarbonError(S.N_('the last month is before the first month'))
    for m in (m_from, m_to):
        if m:
            _period_month(period_id, m, db)
    ok, err = check_photo(file)
    if not ok:
        raise S.CarbonError(err)
    fmap = factors_by_code(db)
    code = code_for(kind, site_id, period_id, db, fmap) if kind != 'other' else None
    help_reason = None
    qty = None
    amount = None
    if data.get('help') == '1':
        help_reason = 'cant_read'
    elif kind in CONSULTANT_ONLY:
        help_reason = 'refrigerant' if kind == 'ac' else 'unknown_type'
    elif kind == 'fuel' and data.get('fuel_by') == 'amount':
        amount = S._f(data.get('amount_egp'))
        if not amount or amount <= 0:
            raise S.CarbonError(S.N_('write the amount on the receipt'))
        help_reason = 'amount_only'
    else:
        qty = S._f(data.get('quantity'))
        if qty is None:
            raise S.CarbonError(S.N_('write the consumption, or choose "I cannot find the consumption"'))
        if qty < 0:
            raise S.CarbonError(S.N_('quantity cannot be negative'))
        if not code:
            help_reason = 'no_source'
    if _covered(period_id, site_id, kind, code, month_span(m_from, m_to), db):
        raise S.CarbonError(S.N_('a bill for this month is already uploaded — open it from the branch page'))
    unit = fmap[code]['unit'] if code else KIND_UNIT[kind]
    status = 'needs_help' if help_reason else 'recorded'
    now = datetime.now()
    bid = db.execute("""INSERT INTO carbon_bills (reporting_period_id, site_id, kind, factor_code, month_from, month_to, quantity,
                        unit, amount_egp, status, help_reason, note, created_by, created_at, updated_at)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                     (period_id, site_id, kind, code, m_from, m_to, qty, unit, amount, status, help_reason,
                      (data.get('note') or '').strip()[:1000] or None, user.id, now, now)).fetchone()['id']
    db.commit()
    made = []
    try:
        path, name = save_photo(file, period_id, bid)
        db.execute("UPDATE carbon_bills SET photo_path = %s, photo_name = %s WHERE id = %s", (path, name, bid))
        db.commit()
        b = bill(bid, db)
        res = {'tco2e': None, 'status': status, 'outlier': None, 'code': code}
        if status == 'recorded':
            months = month_span(m_from, m_to)
            p = S.period(period_id, db)
            pr = S.prior_period(p, db)
            cur = S.entries(period_id, db)
            prev = S.entries(pr['id'], db) if pr else []
            ref = reference(code, months[0], site_id, cur, prev)
            out = outlier(qty, len(months), ref, S.param('carbon.outlier_pct', 50))
            ids, t = _make_entries(b, code, qty, unit, user.id, db)
            made = ids
            _attach_photo(ids, b, user.id, db)
            flag = 'outlier' if out and not out.get('ok') else None
            db.execute("UPDATE carbon_bills SET entry_ids = %s, flag = %s, flag_ref = %s, updated_at = %s WHERE id = %s",
                       (ids, flag, out['ref'] if out else None, datetime.now(), bid))
            db.commit()
            res.update(tco2e=t, outlier=out, entry_ids=ids)
    except Exception:
        db.rollback()
        _drop_entries(made, db)
        db.execute("DELETE FROM carbon_bills WHERE id = %s", (bid,))
        db.commit()
        raise
    log(period_id, 'bill_help' if status == 'needs_help' else 'bill_upload', user.id, bid, site_id,
        help_reason, {'kind': kind, 'months': [str(m_from), str(m_to or m_from)], 'quantity': qty, 'tco2e': res['tco2e']}, db)
    return bid, res


def confirm_no_bill(period_id, site_id, code, month, user, db=None):
    """The branch officer confirms there was no bill for this source and month (who and when are recorded)."""
    db = db or get_db()
    m = S._date((month or '')[:7] + '-01')
    _period_month(period_id, m, db)
    g = site_grid(period_id, site_id, db)
    cell = next((c for r in g['rows'] if r['code'] == code for c in r['cells'] if c['month'] == m), None)
    if not cell or cell['state'] != 'missing':
        raise S.CarbonError(S.N_('this month already has a bill or is not expected'))
    name = ' '.join(x for x in (getattr(user, 'first_name', None), getattr(user, 'last_name', None)) if x) \
        or getattr(user, 'username', '') or str(user.id)
    rid, _ = S.add_entry(period_id, {'factor_code': code, 'activity_month': m.strftime('%Y-%m'), 'site_id': site_id,
                                     'data_status': 'not_applicable',
                                     'notes': f"No bill this month — confirmed by {name} on {date.today():%Y-%m-%d}"}, user.id, db)
    log(period_id, 'no_bill', user.id, None, site_id, None, {'code': code, 'month': str(m), 'entry_id': rid}, db)
    return rid


def queue(period_id, db=None):
    """The consultant's "needs your review": bills the branch asked help with, bills with an unusual figure not yet
    looked at, and monthly entries recorded without their bill."""
    db = db or get_db()
    items = []
    for b in bills(period_id, db, status=('needs_help', 'recorded', 'returned')):
        if b['status'] == 'needs_help':
            items.append({'type': 'help', 'bill': b})
        elif b['status'] == 'recorded' and b.get('flag') == 'outlier' and not b.get('reviewed_at'):
            items.append({'type': 'outlier', 'bill': b})
    linked = {e for b in bills(period_id, db) for e in (b.get('entry_ids') or [])}
    for e in S.entries(period_id, db):
        if e['id'] in linked or not e.get('activity_month') or e.get('scope') not in ('scope1', 'scope2'):
            continue
        if not S.has_evidence(e, db):
            items.append({'type': 'no_photo', 'entry': e})
    order = {'help': 0, 'outlier': 1, 'no_photo': 2}
    items.sort(key=lambda i: (order[i['type']], -(i.get('bill') or i.get('entry'))['id']))
    return items


def _require(b, statuses):
    if not b:
        raise S.CarbonError(S.N_('bill not found'))
    if b['status'] not in statuses:
        raise S.CarbonError(S.N_('this bill was already handled'))


def resolve(bill_id, code, qty, user, month_from=None, month_to=None, note=None, db=None):
    """The consultant enters the figure of a bill the branch could not read: its entries are created."""
    db = db or get_db()
    b = bill(bill_id, db)
    _require(b, ('needs_help', 'returned', 'recorded'))
    S.ensure_unlocked(b['reporting_period_id'], db)
    fmap = factors_by_code(db)
    if code not in fmap:
        raise S.CarbonError(S.N_('choose the emission source'))
    qty = S._f(qty)
    if qty is None or qty < 0:
        raise S.CarbonError(S.N_('quantity is required'))
    if month_from:
        b['month_from'] = S._date(month_from[:7] + '-01')
        b['month_to'] = S._date(month_to[:7] + '-01') if month_to else None
    for m in (b['month_from'], b.get('month_to')):
        if m:
            _period_month(b['reporting_period_id'], m, db)
    unit = fmap[code]['unit']
    old = list(b.get('entry_ids') or [])
    ids, t = _make_entries(b, code, qty, unit, user.id, db, note)     # new first: a failure keeps the old figure
    _attach_photo(ids, b, user.id, db)
    _drop_entries(old, db)
    now = datetime.now()
    db.execute("""UPDATE carbon_bills SET status = 'recorded', factor_code = %s, quantity = %s, unit = %s, month_from = %s,
                  month_to = %s, entry_ids = %s, flag = NULL, reviewed_by = %s, reviewed_at = %s, updated_at = %s WHERE id = %s""",
               (code, qty, unit, b['month_from'], b.get('month_to'), ids, user.id, now, now, bill_id))
    db.commit()
    log(b['reporting_period_id'], 'bill_resolved', user.id, bill_id, b.get('site_id'), note,
        {'code': code, 'quantity': qty, 'tco2e': t, 'replaced_entries': old}, db)
    return ids, t


def accept(bill_id, user, note=None, db=None):
    """The consultant looked at an unusual figure and keeps it."""
    db = db or get_db()
    b = bill(bill_id, db)
    _require(b, ('recorded',))
    db.execute("UPDATE carbon_bills SET reviewed_by = %s, reviewed_at = %s, updated_at = %s WHERE id = %s",
               (user.id, datetime.now(), datetime.now(), bill_id))
    db.commit()
    log(b['reporting_period_id'], 'bill_accepted', user.id, bill_id, b.get('site_id'), note, None, db)


def return_bill(bill_id, reason, note, user, db=None):
    """The consultant sends the bill back to the branch with a reason the branch sees on the same bill."""
    db = db or get_db()
    b = bill(bill_id, db)
    _require(b, ('needs_help', 'recorded'))
    S.ensure_unlocked(b['reporting_period_id'], db)
    if reason not in RETURN_REASONS:
        raise S.CarbonError(S.N_('choose the reason'))
    if reason == 'other' and not (note or '').strip():
        raise S.CarbonError(S.N_('write what the branch should do'))
    db.execute("""UPDATE carbon_bills SET status = 'returned', return_reason = %s, return_note = %s, returned_by = %s,
                  returned_at = %s, updated_at = %s WHERE id = %s""",
               (reason, (note or '').strip()[:1000] or None, user.id, datetime.now(), datetime.now(), bill_id))
    db.commit()
    log(b['reporting_period_id'], 'bill_returned', user.id, bill_id, b.get('site_id'), note, {'reason': reason}, db)
    to = [u for u in (b.get('responsible_user_id'), b.get('created_by')) if u and u != user.id]
    _notify(to, 'A bill was returned to you', 'الاستشاري رجّعلك فاتورة',
            'carbon.simple_bill', {'bill_id': bill_id}, db)


def resubmit(bill_id, file, data, user, db=None):
    """The branch answers a returned bill: a new photo and/or a corrected figure (or asks for help)."""
    db = db or get_db()
    b = bill(bill_id, db)
    _require(b, ('returned',))
    S.ensure_unlocked(b['reporting_period_id'], db)
    has_file = bool(file and file.filename)
    if has_file:
        ok, err = check_photo(file)
        if not ok:
            raise S.CarbonError(err)
    qty = S._f(data.get('quantity')) if data.get('quantity') not in (None, '') else None
    month_changed = False
    if data.get('month_from'):
        nf = S._date(data['month_from'][:7] + '-01')
        nt = S._date(data['month_to'][:7] + '-01') if data.get('month_to') else None
        nt = None if nt == nf else nt
        for m in (nf, nt):
            if m:
                _period_month(b['reporting_period_id'], m, db)
        if nt and nt < nf:
            raise S.CarbonError(S.N_('the last month is before the first month'))
        if (nf, nt) != (b['month_from'], b.get('month_to')):
            month_changed = True
            b['month_from'], b['month_to'] = nf, nt
            db.execute("UPDATE carbon_bills SET month_from = %s, month_to = %s WHERE id = %s", (nf, nt, bill_id))
            db.commit()
    if not has_file and qty is None and not month_changed and data.get('help') != '1':
        raise S.CarbonError(S.N_('add a clearer photo or correct the figure'))
    if has_file:
        path, name = save_photo(file, b['reporting_period_id'], bill_id)
        db.execute("UPDATE carbon_bills SET photo_path = %s, photo_name = %s WHERE id = %s", (path, name, bill_id))
        db.commit()
        b['photo_path'], b['photo_name'] = path, name
    old = list(b.get('entry_ids') or [])
    new_qty = qty if qty is not None else (float(b['quantity']) if b.get('quantity') is not None else None)
    now = datetime.now()
    if data.get('help') == '1' or new_qty is None or not b.get('factor_code'):
        _drop_entries(old, db)
        db.execute("""UPDATE carbon_bills SET status = 'needs_help', help_reason = COALESCE(help_reason, 'cant_read'),
                      entry_ids = '{}', quantity = %s, updated_at = %s WHERE id = %s""", (new_qty, now, bill_id))
        db.commit()
        status = 'needs_help'
    else:
        if old and qty is None and not month_changed:
            # same figure, new photo: keep the entries, add the new photo as their evidence
            _attach_photo(old, b, user.id, db)
            ids = old
        else:
            ids, _ = _make_entries(b, b['factor_code'], new_qty, b['unit'], user.id, db)
            _attach_photo(ids, b, user.id, db)
            _drop_entries(old, db)
        db.execute("""UPDATE carbon_bills SET status = 'recorded', quantity = %s, entry_ids = %s, reviewed_by = NULL,
                      reviewed_at = NULL, flag = CASE WHEN flag = 'outlier' THEN 'outlier' ELSE NULL END, updated_at = %s
                      WHERE id = %s""", (new_qty, ids, now, bill_id))
        db.commit()
        status = 'recorded'
    log(b['reporting_period_id'], 'bill_resubmitted', user.id, bill_id, b.get('site_id'), None,
        {'new_photo': has_file, 'quantity': qty, 'status': status}, db)
    return status


def remind(period_id, site, user, db=None):
    """Remind the officer of a site of what it still owes (in-app notification, logged)."""
    db = db or get_db()
    if not site.get('responsible_user_id'):
        raise S.CarbonError(S.N_('this site has no responsible person yet'))
    _notify([site['responsible_user_id']], 'Reminder: upload the missing bills', 'تذكير: ارفع الفواتير الناقصة',
            'carbon.simple_my', {}, db)
    log(period_id, 'reminder', user.id, None, site['id'], None, None, db)


def set_responsible(site_id, user_id, by, period_id=None, db=None):
    db = db or get_db()
    db.execute("UPDATE carbon_sites SET responsible_user_id = %s WHERE id = %s", (user_id or None, site_id))
    db.commit()
    log(period_id, 'responsible_set', by.id, None, site_id, None, {'user_id': user_id}, db)


def assign_sites(user_id, site_ids, by, period_id=None, db=None, shown=None):
    """One person, many branches: the ticked branches become his (a branch has one responsible person, so it leaves
    whoever had it), the branches he had and that are no longer ticked are left without a responsible person.
    shown: the branches the form listed; a branch given to him after the page was opened is not taken away."""
    db = db or get_db()
    want = sorted({int(i) for i in site_ids or []})
    rows = _rows(db, "SELECT id, responsible_user_id FROM carbon_sites WHERE is_active")
    active = {r['id']: r['responsible_user_id'] for r in rows}
    if any(i not in active for i in want):
        raise S.CarbonError(S.N_('unknown branch'))
    added = [i for i in want if active[i] != user_id]
    seen = None if shown is None else {int(i) for i in shown}
    removed = [i for i, u in active.items() if u == user_id and i not in want and (seen is None or i in seen)]
    taken = sorted({active[i] for i in added if active[i]})
    if added:
        db.execute("UPDATE carbon_sites SET responsible_user_id = %s WHERE id = ANY(%s)", (user_id, added))
    if removed:
        db.execute("UPDATE carbon_sites SET responsible_user_id = NULL WHERE id = ANY(%s)", (removed,))
    db.commit()
    if added or removed:
        log(period_id, 'responsible_set', by.id, None, None, None,
            {'user_id': user_id, 'added': added, 'removed': removed, 'taken_from': taken}, db)
    return {'added': len(added), 'removed': len(removed), 'total': len(want)}


def _notify(user_ids, title_en, title_ar, endpoint, args, db):
    if not user_ids:
        return
    try:
        from flask import url_for
        from services.notification_service import notify
        notify(list(user_ids), f'{title_ar} / {title_en}', title_ar, link=url_for(endpoint, **args), category='warning')
    except Exception:
        db.rollback()


def assignable_users(db=None):
    """Active users who may be named responsible for a site."""
    db = db or get_db()
    return _rows(db, """SELECT id, COALESCE(NULLIF(trim(COALESCE(first_name, '') || ' ' || COALESCE(last_name, '')), ''), email) AS name
                        FROM users WHERE COALESCE(is_active, 1) = 1 AND deleted_at IS NULL ORDER BY 2""")


# ------------------------------------------------------------------ people: add a person from "who is responsible"
PERSON_ROLES = {
    # follows the branches given to him: uploads their bills from the phone, sees nothing else
    'branch': ('carbon.simple.branch',),
    # the company's coordinator: every branch, the reminders, the reports (and may upload too)
    'coordinator': ('carbon.simple.view', 'carbon.simple.manage', 'carbon.simple.branch'),
}
LINK_HOURS = 72
_EMAIL = None


def _valid_email(v):
    import re
    global _EMAIL
    if _EMAIL is None:
        _EMAIL = re.compile(r'^[A-Za-z0-9._%+\-]{1,64}@([A-Za-z0-9\-]+\.)+[A-Za-z]{2,24}$')
    return bool(v) and len(v) <= 254 and bool(_EMAIL.match(v))


def carbon_only(user, db=None):
    """True for an account that works only in the carbon company screens (restricted workspace, no other
    feature): the only accounts this page may create or send a new sign-in link to."""
    from access import service as AS
    if user is None or (getattr(user, 'role', '') or '') != 'employee' or AS.is_unrestricted(user):
        return False
    acc = AS.compute(user, db=db)
    return acc.mode == 'restricted' and bool(acc.granted) and all(k.startswith('carbon.simple') for k in acc.granted)


def add_person(first_name, last_name, email, role, by, period_id, db=None):
    """A new account for the company (restricted to the carbon screens) and its one-time set-password link.
    The password is random and never shown: the person chooses his own from the link."""
    from access import service as AS
    from auth import set_password as SP
    from models.user import User
    from utils.temp_password import generate
    db = db or get_db()
    first_name = ' '.join((first_name or '').split())[:100]
    last_name = ' '.join((last_name or '').split())[:100]
    email = (email or '').strip().lower()
    if not first_name:
        raise S.CarbonError(S.N_('write the name'))
    if not _valid_email(email):
        raise S.CarbonError(S.N_('write a valid e-mail'))
    if role not in PERSON_ROLES:
        raise S.CarbonError(S.N_('choose what this person does'))
    if User.get_by_email(email) or db.execute("SELECT 1 FROM users WHERE lower(email) = %s LIMIT 1", (email,)).fetchone():
        raise S.CarbonError(S.N_('this e-mail already has an account: choose the person from the list'))
    user = User.create_user(email, generate(), first_name, last_name, 'employee', job_title='Carbon footprint',
                            is_active=1)
    try:
        AS.save(user, 'restricted', set(PERSON_ROLES[role]), actor_id=by.id, note='carbon: added from who is responsible')
    except Exception:
        # an account without its access is never left behind: removed (it was never used), else switched off
        db.rollback()
        try:
            db.execute("DELETE FROM user_access_grants WHERE user_id = %s", (user.id,))
            db.execute("DELETE FROM users WHERE id = %s AND last_login IS NULL", (user.id,))
            db.commit()
        except Exception:
            db.rollback()
        db.execute("UPDATE users SET is_active = 0 WHERE id = %s", (user.id,))
        db.commit()
        raise S.CarbonError(S.N_('the account could not be given its access; ask the administrator'))
    fresh = User.get_by_id(user.id)
    if fresh is None:           # the account just made cannot be read back: nothing is handed out
        raise S.CarbonError(S.N_('the account could not be given its access; ask the administrator'))
    user = fresh
    log(period_id, 'person_added', by.id, None, None, f'{first_name} {last_name}'.strip(), {'user_id': user.id, 'role': role}, db)
    return user, SP.set_password_url(user, hours=LINK_HOURS)


def never_signed_in(user_id, db=None):
    db = db or get_db()
    r = db.execute("SELECT last_login FROM users WHERE id = %s", (user_id,)).fetchone()
    return bool(r) and r['last_login'] is None


def new_link(user_id, by, period_id, db=None, consultant=False):
    """A fresh one-time sign-in link for a carbon-only account whose first link expired or was lost. Once the
    person has signed in, only an administrator or the consultant may make one (a coordinator could otherwise set
    a colleague's password and sign in as him)."""
    from auth import set_password as SP
    from models.user import User
    db = db or get_db()
    user = User.get_by_id(user_id)
    if not user or not user.is_active or user.id == by.id or not carbon_only(user, db):
        raise S.CarbonError(S.N_('a new link is given only to the company accounts made here'))
    if not consultant and not never_signed_in(user.id, db):
        raise S.CarbonError(S.N_('he already signed in: ask the consultant for a new link'))
    log(period_id, 'person_link', by.id, None, None, None, {'user_id': user.id}, db)
    return user, SP.set_password_url(user, hours=LINK_HOURS)
