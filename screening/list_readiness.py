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
"Ready to screen?" for a name on an internal list (blacklist / PEP): shows what the system did with the name when it
was entered — the English and Arabic forms, the spelling variants kept as aliases — and proves it is screenable:
its copy in the screened watchlist exists and is active, and a test screening of the name finds it.

Used by the entry page (and right after adding or editing a name), so the officer sees the work done instead of
trusting that it happened in the background.
"""
import json
import logging

log = logging.getLogger(__name__)

TABLES = {'internal_blacklist': ('IBL', 'internal_blacklist'), 'internal_pep': ('IPEP', 'internal_pep')}


def _aliases(v):
    if isinstance(v, list):
        return [str(x) for x in v if str(x).strip()]
    if isinstance(v, str) and v.strip():
        try:
            j = json.loads(v)
            if isinstance(j, list):
                return [str(x) for x in j if str(x).strip()]
        except ValueError:
            return [a.strip() for a in v.split(',') if a.strip()]
    return []


def _norm(s):
    import re
    return re.sub(r'\s+', ' ', str(s or '').strip().lower())


def watchlist_row(db, table, entry):
    prefix, source = TABLES[table]
    sid = entry.get('source_id') or ''
    if not sid:
        return None
    return db.execute("""SELECT source_id, full_name, original_name, aliases, is_active, updated_at
                         FROM screening_watchlist WHERE source = %s AND (source_id = %s OR source_id LIKE %s)
                         ORDER BY is_active DESC LIMIT 1""", (source, sid, sid + '-t%')).fetchone()


def test_screening(name, entry, wl_sid=None, entity_type='INDIVIDUAL'):
    """Screen the name with the real engine; (found, best score, how many matches)."""
    try:
        from screening.routes import get_engine
        res = get_engine().screen_person(name=name, entity_type=entity_type or 'INDIVIDUAL', include_media=False,
                                         screening_type='READINESS_CHECK')
    except Exception:
        log.warning('readiness: test screening failed', exc_info=True)
        return None, None, 0
    matches = res.get('matches') or []
    names = {_norm(entry.get('full_name')), _norm(entry.get('original_name'))} - {''}
    best = None
    sids = {x for x in (wl_sid, entry.get('source_id')) if x}
    for m in matches:
        sid = str(m.get('source_id') or m.get('watchlist_id') or '')
        mnames = {_norm(m.get(k)) for k in ('watchlist_name', 'watchlist_name_ar', 'name', 'matched_name', 'full_name')}
        if (sid and (sid in sids or any(sid.startswith(x + '-t') for x in sids))) or (mnames & names):
            sc = m.get('match_score') or m.get('score') or m.get('similarity') or m.get('final_score')
            try:
                sc = float(sc)
            except (TypeError, ValueError):
                sc = None
            best = sc if best is None or (sc or 0) > best else best
            return True, best, len(matches)
    return False, None, len(matches)


def readiness(db, table, entry_id, screen=True):
    if table not in TABLES:
        raise ValueError(table)
    e = db.execute(f"SELECT * FROM {table} WHERE id = %s", (entry_id,)).fetchone()
    if not e:
        return None
    e = dict(e)
    aliases = _aliases(e.get('aliases'))
    wl = watchlist_row(db, table, e)
    out = {'english': e.get('full_name') or '', 'arabic': e.get('original_name') or '',
           'aliases': aliases, 'variants': len(aliases),
           'in_watchlist': bool(wl and wl.get('is_active')),
           'watchlist_aliases': len(_aliases(wl.get('aliases'))) if wl else 0,
           'aliases_synced': bool(wl) and len(_aliases(wl.get('aliases'))) >= len(aliases),
           'found': None, 'score': None, 'tested_with': None}
    if screen and out['in_watchlist']:
        probe = e.get('original_name') or e.get('full_name')
        found, score, _n = test_screening(probe, e, wl.get('source_id') if wl else None, e.get('entity_type'))
        out.update(found=found, score=score, tested_with=probe)
    out['ready'] = bool(out['in_watchlist'] and out['found'] is not False)
    return out
