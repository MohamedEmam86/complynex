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

"""First-time questions of the company (5 questions, one per screen) and what they fill in:
name -> the report template; size -> the regulator applicability answer (or a task for the consultant);
branches -> carbon_sites; what each branch uses -> carbon_sites.simple_kinds (the monthly bills expected);
who is responsible -> carbon_sites.responsible_user_id. No technical word is shown to the company."""

import json
from datetime import datetime

from database.db import get_db

from . import service as S
from . import simple as X

STEPS = ('name', 'size', 'branches', 'uses', 'people')
SIZES = ('above', 'below', 'help')
USE_KINDS = ('electricity', 'fuel', 'generator', 'gas', 'ac', 'unknown')
MAX_BRANCHES = 200


def _rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args).fetchall()]


def answers(db=None):
    db = db or get_db()
    cfg = S.config(db)
    a = cfg.get('onboarding') or {}
    if isinstance(a, str):
        try:
            a = json.loads(a)
        except ValueError:
            a = {}
    return dict(a, done=bool(cfg.get('onboarded_at')), done_at=cfg.get('onboarded_at'))


def _save(a, db, finish=None):
    a = {k: v for k, v in a.items() if k not in ('done', 'done_at')}
    db.execute("UPDATE carbon_scope_config SET onboarding = %s WHERE company_label = 'default'", (json.dumps(a),))
    if finish:
        db.execute("""UPDATE carbon_scope_config SET onboarded_at = COALESCE(onboarded_at, %s),
                      onboarded_by = COALESCE(onboarded_by, %s) WHERE company_label = 'default'""", (datetime.now(), finish.id))
    db.commit()


def parse_branches(text):
    """One branch per line; blank lines and repeats (any case) dropped; at most MAX_BRANCHES, 200 characters each."""
    out, seen = [], set()
    for line in (text or '').splitlines():
        n = ' '.join(line.split())[:200]
        if n and n.lower() not in seen:
            seen.add(n.lower())
            out.append(n)
    if len(out) > MAX_BRANCHES:
        raise S.CarbonError(S.N_('at most 200 branches at a time'))
    return out


def ask_consultant(period_id, user, topic, note, db):
    """A question the company could not answer goes to the consultant: timeline + notification."""
    X.log(period_id, 'onboarding_help', user.id, None, None, note, {'topic': topic}, db)
    try:
        ids = [r['id'] for r in _rows(db, """SELECT DISTINCT u.id FROM users u WHERE COALESCE(u.is_active, 1) = 1
                                             AND u.deleted_at IS NULL AND u.role IN ('admin', 'superadmin')""")]
        X._notify(ids, 'The company needs the consultant on a first-time question',
                  'الشركة محتاجة الاستشاري في سؤال من أسئلة البداية', 'carbon.review_queue', {}, db)
    except Exception:
        db.rollback()


def save(step, form, user, period_id, db=None):
    """Store one answer; returns the next step (or None when finished)."""
    db = db or get_db()
    if step not in STEPS:
        raise S.CarbonError(S.N_('unknown question'))
    a = answers(db)
    if step == 'name':
        name = ' '.join((form.get('name') or '').split())[:200]
        if not name:
            raise S.CarbonError(S.N_('write the company name'))
        a['name'] = name
        from . import report as R
        t = R.template(None, name, db)
        # the answer is the company's name on its reports: the default template takes it (Arabic name, and the
        # English one too while it is empty or was the same as the Arabic one)
        en = t.get('company_name_en')
        db.execute("UPDATE carbon_report_templates SET company_name_ar = %s, company_name_en = %s WHERE id = %s",
                   (name, name if not en or en == t.get('company_name_ar') else en, t['id']))
        db.commit()
    elif step == 'size':
        size = form.get('size')
        if size not in SIZES:
            raise S.CarbonError(S.N_('choose one answer'))
        if size == 'help' and a.get('size') != 'help':
            ask_consultant(period_id, user, 'size', 'size against the regulator threshold', db)
        a['size'] = size
    elif step == 'branches':
        names = parse_branches(form.get('branches'))
        have = {}
        for r in _rows(db, "SELECT id, name, is_active FROM carbon_sites ORDER BY is_active DESC, id"):
            have.setdefault(r['name'].strip().lower(), r)
        added = 0
        for n in names:
            old = have.get(n.lower())
            if old is None:
                S.save_site({'name': n, 'site_type': 'branch', 'is_active': True}, None, db)
                added += 1
            elif not old['is_active']:      # a branch closed earlier and written again: open it again
                db.execute("UPDATE carbon_sites SET is_active = TRUE, closed_on = NULL WHERE id = %s", (old['id'],))
                db.commit()
        if not _rows(db, "SELECT id FROM carbon_sites WHERE is_active LIMIT 1"):
            raise S.CarbonError(S.N_('write at least one branch'))
        a['branches_added'] = a.get('branches_added', 0) + added
    elif step == 'uses':
        unknown = []
        for s in _rows(db, "SELECT id, name FROM carbon_sites WHERE is_active ORDER BY name"):
            if not form.get(f'shown_{s["id"]}'):     # not on the page that was sent (added meanwhile): untouched
                if s['name'] in (a.get('uses_unknown') or []):
                    unknown.append(s['name'])
                continue
            kinds = [k for k in USE_KINDS if form.get(f'use_{s["id"]}_{k}')]
            db.execute("UPDATE carbon_sites SET simple_kinds = %s WHERE id = %s",
                       (json.dumps([k for k in kinds if k != 'unknown']), s['id']))
            if 'unknown' in kinds or not kinds:
                unknown.append(s['name'])
        db.commit()
        if set(unknown) - set(a.get('uses_unknown') or []):
            ask_consultant(period_id, user, 'uses', ', '.join(unknown)[:500], db)
        a['uses_unknown'] = unknown
    elif step == 'people':
        users = {u['id'] for u in X.assignable_users(db)}
        changes = []
        for s in _rows(db, "SELECT id, responsible_user_id FROM carbon_sites WHERE is_active"):
            key = f'person_{s["id"]}'
            if key not in form:                      # not on the page that was sent: untouched
                continue
            try:
                uid = int(form.get(key)) if form.get(key) else None
            except (TypeError, ValueError):
                raise S.CarbonError(S.N_('unknown person'))
            if uid and uid not in users:
                raise S.CarbonError(S.N_('unknown person'))
            if uid != s.get('responsible_user_id'):
                changes.append((s['id'], uid))
        for sid, uid in changes:                     # every answer checked before anything is written
            X.set_responsible(sid, uid, user, period_id, db)
    i = STEPS.index(step)
    nxt = STEPS[i + 1] if i + 1 < len(STEPS) else None
    _save(a, db, finish=user if nxt is None else None)
    if nxt is None:
        X.log(period_id, 'onboarding_done', user.id, None, None, None, None, db)
    return nxt


def sites(db=None):
    db = db or get_db()
    rows = _rows(db, """SELECT s.id, s.name, s.simple_kinds, s.responsible_user_id FROM carbon_sites s
                        WHERE s.is_active ORDER BY s.name""")
    for r in rows:
        r['kinds'] = X._kinds(r.get('simple_kinds'))
    return rows


def pending_help(db=None):
    """First-time questions still waiting for the consultant: [(topic, detail)] (the size, branches unsure of their bills)."""
    a = answers(db)
    out = []
    if a.get('size') == 'help':
        out.append(('size', None))
    if a.get('uses_unknown'):
        out.append(('uses', ', '.join(a['uses_unknown'])))
    return out
