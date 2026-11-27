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
Carbon accounting — help for the people who enter and check the numbers (pure functions, no Flask, no DB).

  * site_checklist   what a site still owes for the period: one cell per (source, month) with its state, so a
                     branch officer sees "January electricity bill missing" instead of a gap in a total;
  * explain_entry    how one figure was built: the bill quantity, the unit conversion, the factor version with its
                     source and GWP basis, the boundary share, the Scope 2 coverage — the chain a reviewer follows
                     from a total back to the invoice;
  * uncertainty      a quantified uncertainty of the inventory (GHG Protocol uncertainty guidance, first-order
                     propagation): per source the activity and factor uncertainties combine as a product, sources
                     add as independent sums; one factor shared by several sites stays fully correlated because
                     the sources are grouped by factor before they are combined.
"""

from datetime import date
from math import sqrt

from .engine import compute_entry_emissions, convert_quantity, is_reported_separately, norm_unit

# --------------------------------------------------------------------------- site checklist
CELL_DONE, CELL_NO_EVIDENCE, CELL_ZERO, CELL_NA, CELL_OUT, CELL_MISSING = (
    'done', 'no_evidence', 'zero', 'not_applicable', 'out_of_boundary', 'missing')


def _ym(d):
    return (d.year, d.month) if d else None


def month_list(start, end, today=None):
    """Months of the period up to the current month (a future month is never 'missing')."""
    today = today or date.today()
    last = min(end, today)
    out, y, m = [], start.year, start.month
    while (y, m) <= (last.year, last.month):
        out.append(date(y, m, 1))
        y, m = (y + 1, 1) if m == 12 else (y, m + 1)
    return out


def site_checklist(site_id, entries, prior_entries, months, has_evidence, extra_codes=()):
    """Rows (one per source this site reports monthly) x months.

    A source is expected for the site when it was recorded for that site in this or the previous period with a
    month (Scope 1 / Scope 2 monthly bills), or when it is added explicitly (extra_codes).
    Returns {'rows': [{'code', 'activity', 'scope', 'cells': [{'month', 'state', 'entry_ids'}]}], 'done', 'total',
             'coverage_pct'}."""
    sid = str(site_id)
    mine = [e for e in entries if str(e.get('site_id') or '') == sid]
    prev = [e for e in prior_entries if str(e.get('site_id') or '') == sid]
    codes = {}
    for e in prev + mine:
        if e.get('activity_month') and e.get('scope') in ('scope1', 'scope2') and (e.get('basis') or 'location') != 'market':
            codes.setdefault(e.get('factor_code') or e.get('f_code'), (e.get('activity'), e.get('scope')))
    for c, label, scope in extra_codes:
        codes.setdefault(c, (label, scope))
    rows, done, total = [], 0, 0
    for code, (label, scope) in sorted(codes.items(), key=lambda kv: (kv[1][1] or '', kv[1][0] or '')):
        cells = []
        for m in months:
            hit = [e for e in mine if (e.get('factor_code') or e.get('f_code')) == code and _ym(e.get('activity_month')) == _ym(m)
                   and (e.get('basis') or 'location') != 'market']
            st = (hit[0].get('data_status') or 'measured') if hit else None
            if not hit:
                state = CELL_MISSING
            elif st == 'not_applicable':
                state = CELL_NA
            elif st == 'out_of_boundary':
                state = CELL_OUT
            elif not all(has_evidence(e) for e in hit):
                state = CELL_NO_EVIDENCE
            elif st == 'zero_documented':
                state = CELL_ZERO
            else:
                state = CELL_DONE
            total += 1
            done += state in (CELL_DONE, CELL_ZERO, CELL_NA, CELL_OUT)
            cells.append({'month': m, 'state': state, 'entry_ids': [e.get('id') for e in hit]})
        rows.append({'code': code, 'activity': label, 'scope': scope, 'cells': cells})
    return {'rows': rows, 'done': done, 'total': total,
            'coverage_pct': round(100.0 * done / total, 1) if total else None}


# --------------------------------------------------------------------------- how a figure was built
def explain_entry(e, factor=None, entity=None, approach=None, coverage=None):
    """Steps from the bill to the recorded tCO2e, recomputed from the stored values (so a reviewer can see the
    stored figure is the arithmetic of the stored inputs). Returns {'steps': [...], 'recomputed', 'matches'}."""
    q_raw, u_raw = e.get('quantity_raw'), e.get('unit_raw')
    q, u = float(e.get('quantity') or 0), e.get('unit')
    f = float(e['factor_kgco2e_used']) if e.get('factor_kgco2e_used') is not None else None
    share = float(e['boundary_share']) if e.get('boundary_share') is not None else 1.0
    steps = [{'key': 'record', 'quantity': q_raw if q_raw is not None else q, 'unit': u_raw or u,
              'status': e.get('data_status') or 'measured'}]
    if q_raw is not None and u_raw and norm_unit(u_raw) != norm_unit(u):
        steps.append({'key': 'convert', 'from_qty': q_raw, 'from_unit': u_raw, 'to_qty': q, 'to_unit': u,
                      'ratio': convert_quantity(1, u_raw, u)})
    steps.append({'key': 'factor', 'value': f, 'unit': u, 'source': e.get('factor_source_used'),
                  'vintage': e.get('factor_vintage_used'), 'gwp': e.get('gwp_basis_used'),
                  'code': e.get('factor_code'), 'version': (factor or {}).get('version_label'),
                  'effective_from': (factor or {}).get('effective_from'), 'effective_to': (factor or {}).get('effective_to')})
    gross = compute_entry_emissions(q, f)
    steps.append({'key': 'gross', 'quantity': q, 'factor': f, 'tco2e': gross})
    steps.append({'key': 'share', 'share': share, 'approach': approach, 'entity': (entity or {}).get('name'),
                  'ownership_pct': (entity or {}).get('ownership_pct'), 'tco2e': round(gross * share, 6)})
    if e.get('scope') == 'scope2' and coverage:
        steps.append({'key': 'scope2', 'basis': e.get('basis') or 'location', 'consumed_kwh': coverage.get('consumed'),
                      'covered_kwh': coverage.get('covered')})
    if is_reported_separately(e):
        steps.append({'key': 'separate', 'status': e.get('data_status')})
    recomputed = round(gross * share, 6)
    stored = float(e.get('tco2e') or 0)
    # the share is stored as NUMERIC(6,4): allow the rounding of the stored share
    tol = max(1e-6, 1e-4 * abs(gross))
    return {'steps': steps, 'recomputed': recomputed, 'stored': stored, 'matches': abs(recomputed - stored) <= tol}


# --------------------------------------------------------------------------- uncertainty
# Default relative uncertainties (95 % confidence, %) when the preparer has not assessed a source. They are
# deliberately cautious and always shown as "default" so the preparer replaces them with an assessment.
DEFAULT_ACTIVITY_PCT = {'measured': 5.0, 'zero_documented': 0.0}
DEFAULT_ACTIVITY_NO_EVIDENCE_PCT = 20.0
DEFAULT_FACTOR_PCT = 10.0

BANDS = ((5.0, 'high'), (15.0, 'good'), (30.0, 'fair'))   # GHG Protocol uncertainty tool rating bands


def band(pct):
    if pct is None:
        return None
    for limit, name in BANDS:
        if pct <= limit:
            return name
    return 'poor'


def combine_product(*pcts):
    """Relative uncertainty of a product (quantity x factor): square root of the sum of squares."""
    return sqrt(sum(float(p or 0) ** 2 for p in pcts))


def combine_sum(values_and_pcts):
    """Relative uncertainty of a sum of independent sources [(tCO2e, pct)] -> (absolute tCO2e, pct of the total)."""
    total = sum(v for v, _p in values_and_pcts)
    absolute = sqrt(sum((v * (p or 0) / 100.0) ** 2 for v, p in values_and_pcts))
    return absolute, (100.0 * absolute / total if total else None)


def uncertainty(entries, assessed=None, has_evidence=None):
    """Inventory uncertainty, sources grouped by factor code (one factor = fully correlated across its sites).

    assessed: {factor_code: {'activity_pct', 'factor_pct', 'note'}} set by the preparer.
    Returns {'sources': [...largest uncertainty first], 'total_tco2e', 'absolute_tco2e', 'pct', 'band', 'dominant'}."""
    assessed = assessed or {}
    groups = {}
    for e in entries:
        if is_reported_separately(e) or (e.get('scope') == 'scope2' and (e.get('basis') or 'location') == 'market'):
            continue
        code = e.get('factor_code') or e.get('f_code') or f"#{e.get('id')}"
        g = groups.setdefault(code, {'code': code, 'activity': e.get('activity'), 'scope': e.get('scope'),
                                     'tco2e': 0.0, 'n': 0, 'no_evidence': 0, 'items': []})
        t = float(e.get('tco2e') or 0)
        ev = has_evidence(e) if has_evidence is not None else True
        g['tco2e'] += t
        g['n'] += 1
        g['no_evidence'] += 0 if ev else 1
        g['items'].append((t, ev))
    sources = []
    for code, g in groups.items():
        a = assessed.get(code) or {}
        fac = float(a['factor_pct']) if a.get('factor_pct') is not None else DEFAULT_FACTOR_PCT
        # Factor error: one factor for every bill of the source -> fully correlated, applies to the group total.
        # Quantity error: each bill / meter reading is an independent measurement -> added in quadrature.
        if a.get('activity_pct') is not None:
            act_of = lambda ev: float(a['activity_pct'])  # noqa: E731
        else:
            act_of = lambda ev: DEFAULT_ACTIVITY_PCT['measured'] if ev else DEFAULT_ACTIVITY_NO_EVIDENCE_PCT  # noqa: E731
        u_fac = g['tco2e'] * fac / 100.0
        u_act = sqrt(sum((t * act_of(ev) / 100.0) ** 2 for t, ev in g['items']))
        absolute = sqrt(u_fac ** 2 + u_act ** 2)
        pct = 100.0 * absolute / g['tco2e'] if g['tco2e'] else 0.0
        act_shown = float(a['activity_pct']) if a.get('activity_pct') is not None else (
            DEFAULT_ACTIVITY_NO_EVIDENCE_PCT if g['no_evidence'] else DEFAULT_ACTIVITY_PCT['measured'])
        g.pop('items')
        sources.append(dict(g, tco2e=round(g['tco2e'], 3), activity_pct=act_shown, factor_pct=fac, pct=round(pct, 2),
                            absolute=round(absolute, 3), assessed=bool(a), note=a.get('note')))
    absolute = sqrt(sum(s['absolute'] ** 2 for s in sources))
    tot = sum(s['tco2e'] for s in sources)
    pct = 100.0 * absolute / tot if tot else None
    for s in sources:
        s['beyond_first_order'] = s['pct'] > 60   # first-order propagation is reliable up to about 60 %
    sources.sort(key=lambda s: -s['absolute'])
    total = round(sum(s['tco2e'] for s in sources), 3)
    var = sum(s['absolute'] ** 2 for s in sources)
    for s in sources:
        s['share_of_variance'] = round(100.0 * s['absolute'] ** 2 / var, 1) if var else None
    return {'sources': sources, 'total_tco2e': total, 'absolute_tco2e': round(absolute, 3),
            'pct': round(pct, 2) if pct is not None else None, 'band': band(pct),
            'dominant': sources[0] if sources and sources[0]['absolute'] > 0 else None,
            'largest': max(sources, key=lambda s: s['tco2e']) if sources else None,
            'defaults_used': sum(1 for s in sources if not s['assessed'])}


# --------------------------------------------------------------------------- reduction hierarchy
ACTION_TYPES = ('avoid', 'reduce', 'substitute', 'offset_residual')


def top_sources(entries, n=8):
    """Largest location-based sources per (site, factor): where a reduction action starts."""
    agg = {}
    for e in entries:
        if is_reported_separately(e) or (e.get('scope') == 'scope2' and (e.get('basis') or 'location') == 'market'):
            continue
        k = (e.get('site_id'), e.get('factor_code') or e.get('f_code'))
        a = agg.setdefault(k, {'site_id': k[0], 'site_name': e.get('site_name'), 'code': k[1], 'activity': e.get('activity'),
                               'scope': e.get('scope'), 'tco2e': 0.0})
        a['tco2e'] += float(e.get('tco2e') or 0)
    total = sum(a['tco2e'] for a in agg.values()) or 0
    rows = sorted(agg.values(), key=lambda a: -a['tco2e'])[:n]
    for r in rows:
        r['tco2e'] = round(r['tco2e'], 3)
        r['share_pct'] = round(100.0 * r['tco2e'] / total, 1) if total else None
    return rows
