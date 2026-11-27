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
Carbon Footprint & Climate — calculation engine.

Pure functions only: nothing here touches the database or Flask. Every
number this module produces can be traced back to `quantity x factor`,
with the factor's source/vintage/citation carried alongside the result so
the UI can show "why is this the number" next to every figure — that
transparency was the single biggest gap found in the two Integrys Excel
workbooks reviewed for this project (hardcoded cell references, silent
off-by-one row shifts, and no visible link between a total and the factor
that produced it).

GHG Protocol basics this module encodes:
  - Scope 1: direct emissions (owned/controlled combustion, fugitive refrigerant losses).
  - Scope 2: indirect emissions from purchased electricity/heat/steam/cooling.
      Reported on BOTH a location-based basis (grid average factor) and a
      market-based basis (contractual instruments e.g. PPAs/RECs), per the
      GHG Protocol Scope 2 Guidance dual-reporting requirement.
  - Scope 3: all other value-chain emissions, split across the 15 standard
      categories (8 upstream, 7 downstream) defined in the GHG Protocol
      Corporate Value Chain (Scope 3) Standard.
"""
from collections import defaultdict

SCOPE3_CATEGORIES = {
    1: "Purchased Goods & Services",
    2: "Capital Goods",
    3: "Fuel- and Energy-Related Activities",
    4: "Upstream Transportation & Distribution",
    5: "Waste Generated in Operations",
    6: "Business Travel",
    7: "Employee Commuting",
    8: "Upstream Leased Assets",
    9: "Downstream Transportation & Distribution",
    10: "Processing of Sold Products",
    11: "Use of Sold Products",
    12: "End-of-Life Treatment of Sold Products",
    13: "Downstream Leased Assets",
    14: "Franchises",
    15: "Investments",
}

SCOPE_LABELS = {
    'scope1': 'Scope 1 — Direct Emissions',
    'scope2': 'Scope 2 — Purchased Energy',
    'scope3': 'Scope 3 — Value Chain',
}


def compute_entry_emissions(quantity, factor_kgco2e):
    """value (tCO2e) = quantity x factor(kgCO2e/unit) / 1000.

    This is the ONE formula every activity entry in this module runs
    through. It is intentionally this simple and intentionally the only
    place it is implemented — every dashboard total, scope subtotal, and
    intensity metric downstream is a sum or ratio built on top of this,
    never a re-derivation of it. That is the fix for the row-shift and
    formula-drift bugs found in the reviewed Excel workbooks.
    """
    if quantity is None or factor_kgco2e is None:
        return 0.0
    return round((float(quantity) * float(factor_kgco2e)) / 1000.0, 6)


# ---------------------------------------------------------------------------
# Units: an entry may be recorded in the unit printed on the bill and is
# converted to the factor's unit. Only exact conversions inside one physical
# dimension are made; anything else (litres of fuel against a factor per m3
# of gas, km against passenger-km) is refused, never guessed.
# ---------------------------------------------------------------------------

_UNIT_ALIASES = {
    'liter': 'litre', 'liters': 'litre', 'litres': 'litre', 'l': 'litre', 'lt': 'litre',
    'm³': 'm3', 'cubicmetre': 'm3', 'cubicmeter': 'm3',
    'kilowatt-hour': 'kwh', 'kilowatthour': 'kwh', 'megawatt-hour': 'mwh', 'megawatthour': 'mwh',
    'tonne': 't', 'tonnes': 't', 'metricton': 't', 'kilogram': 'kg', 'kgs': 'kg',
    'kilometre': 'km', 'kilometer': 'km', 'kms': 'km',
}

_DIMENSIONS = {
    'energy': {'wh': 0.001, 'kwh': 1.0, 'mwh': 1000.0, 'gwh': 1_000_000.0, 'mj': 1 / 3.6, 'gj': 1000 / 3.6},
    'mass': {'g': 0.001, 'kg': 1.0, 't': 1000.0},
    'distance': {'m': 0.001, 'km': 1.0, 'mile': 1.609344, 'miles': 1.609344},
}


def norm_unit(u):
    k = (u or '').strip().lower().replace(' ', '').replace('³', '3').replace('_', '')
    return _UNIT_ALIASES.get(k, k)


def _dimension(u):
    for dim, table in _DIMENSIONS.items():
        if u in table:
            return dim, table[u]
    return None, None


def convert_quantity(quantity, from_unit, to_unit):
    """quantity in from_unit expressed in to_unit, or None when no exact conversion exists."""
    if quantity is None:
        return None
    a, b = norm_unit(from_unit), norm_unit(to_unit)
    if a == b:
        return float(quantity)
    da, fa = _dimension(a)
    db_, fb = _dimension(b)
    if da is None or da != db_:
        return None
    return float(quantity) * fa / fb


def to_kwh(quantity, unit):
    return convert_quantity(quantity, unit, 'kwh')


# ---------------------------------------------------------------------------
# Scope 2 dual reporting
# ---------------------------------------------------------------------------

def scope2_location_market(entries):
    """GHG Protocol Scope 2 dual reporting, per site and month.

    Consumption is recorded once with the grid factor (basis 'location'). A contractual
    instrument (basis 'market') covers part or all of that consumption. Market-based =
    instrument entries + the UNCOVERED share of the location-based figure (grid factor as
    fallback). Coverage is measured in kWh, so 30 MWh of certificates on 100 MWh of
    consumption leaves 70% of the grid figure in the market-based total.
    Returns (location_tco2e, market_tco2e) unrounded."""
    groups = {}
    for e in entries:
        if e.get('scope') != 'scope2':
            continue
        g = groups.setdefault((e.get('site_id'), e.get('activity_month')),
                              {'lt': 0.0, 'lq': 0.0, 'mt': 0.0, 'mq': 0.0, 'market': False, 'qty_ok': True})
        t = float(e.get('tco2e') or 0)
        q = to_kwh(e.get('quantity'), e.get('unit'))
        if (e.get('basis') or 'location') == 'market':
            g['market'] = True
            g['mt'] += t
            if q is None:
                g['qty_ok'] = False
            else:
                g['mq'] += q
        else:
            g['lt'] += t
            if q is None:
                g['qty_ok'] = False
            else:
                g['lq'] += q
    # TODO(compliance-review): the Scope 2 Guidance prefers a residual-mix factor for uncovered consumption
    # where one is published; none is published for Egypt, so the grid average is the fallback.
    loc = sum(g['lt'] for g in groups.values())
    mkt = 0.0
    for g in groups.values():
        if not g['market']:
            mkt += g['lt']
        elif g['qty_ok'] and g['lq'] > 0:
            uncovered = max(0.0, 1.0 - g['mq'] / g['lq'])
            mkt += g['mt'] + g['lt'] * uncovered
        else:
            mkt += g['mt']   # quantities not comparable: the data-quality check reports it
    return loc, mkt


def is_reported_separately(e):
    return bool(e.get('reported_separately')) or (e.get('data_status') or 'measured') == 'out_of_boundary'


def compute_scope_totals(entries):
    """entries: iterable of dict-like rows with 'scope' and 'tco2e' (and, for Scope 2,
    'basis', 'site_id', 'activity_month', 'quantity', 'unit').

    Gases outside the GHG Protocol / Kyoto basket (e.g. HCFC-22 / R-22) are disclosed
    separately and never added to the scope totals."""
    rows = [e for e in entries if not is_reported_separately(e)]
    separate = [e for e in entries if is_reported_separately(e)]
    totals = defaultdict(float)
    for e in rows:
        if e['scope'] != 'scope2':
            totals[e['scope']] += float(e['tco2e'] or 0.0)
    loc, mkt = scope2_location_market(rows)
    scope1 = round(totals.get('scope1', 0.0), 3)
    scope2_loc = round(loc, 3)
    scope2_mkt = round(mkt, 3)
    scope3 = round(totals.get('scope3', 0.0), 3)
    return {
        'scope1': scope1,
        'scope2_location': scope2_loc,
        'scope2_market': scope2_mkt,
        'scope3': scope3,
        'total_location_based': round(scope1 + scope2_loc + scope3, 3),
        'total_market_based': round(scope1 + scope2_mkt + scope3, 3),
        'separately_reported_tco2e': round(sum(float(e['tco2e'] or 0) for e in separate
                                               if (e.get('data_status') or 'measured') != 'out_of_boundary'), 3),
        'separately_reported_count': len([e for e in separate if (e.get('data_status') or 'measured') != 'out_of_boundary']),
    }


def regulator_declared_total(totals, scope2_basis='location'):
    """The Scope 1 + Scope 2 total a Scope-1-and-2 regulatory report declares (e.g. FRA
    Decision 36/2026), on the Scope 2 basis stated in that report. Scope 3 never counts."""
    s2 = totals['scope2_market'] if scope2_basis == 'market' else totals['scope2_location']
    return round(float(totals['scope1']) + float(s2), 3)


def threshold_status(values, threshold, strict=True):
    """Applicability test 'issued capital OR net equity exceeds the threshold'.

    True when any known value passes; False only when every value is known and none
    passes; None ('needs data') when the known values do not pass and one is missing.
    strict=True means 'exceeds' (FRA Decision 36/2026 art. 1: يزيد على); False means
    'equal or more'."""
    if threshold in (None, ''):
        return False
    th = float(threshold)
    known = [float(v) for v in values if v not in (None, '')]   # zero or negative equity is a known value
    if any((v > th) if strict else (v >= th) for v in known):
        return True
    if len(known) < len(values):
        return None
    return False


def compute_scope3_breakdown(entries):
    """Returns {category_no: tco2e} for scope3 entries, plus category labels."""
    breakdown = defaultdict(float)
    for e in entries:
        if e['scope'] != 'scope3':
            continue
        cat_no = e.get('ghg_category_no')
        if cat_no is None:
            continue
        breakdown[cat_no] += float(e['tco2e'] or 0.0)
    return {
        cat_no: {
            'label': SCOPE3_CATEGORIES.get(cat_no, f'Category {cat_no}'),
            'tco2e': round(val, 3),
        }
        for cat_no, val in sorted(breakdown.items())
    }


def compute_intensity_metrics(total_tco2e, headcount=None, revenue_egp_000=None):
    """Carbon intensity per FTE and per EGP '000 revenue — the two metrics
    CBE/EGX-listed peers and most GRI 305-4 disclosures expect alongside
    the absolute total, since absolute totals alone don't show whether a
    company is decarbonizing or just shrinking/growing."""
    out = {}
    if headcount:
        out['tco2e_per_fte'] = round(total_tco2e / headcount, 4)
    if revenue_egp_000:
        out['tco2e_per_egp_000_revenue'] = round(total_tco2e / revenue_egp_000, 6)
    return out


def compute_yoy_comparison(current_total, prior_total):
    """Returns absolute + percentage change. Prior-year figure must come
    from a CLOSED reporting period's stored total, never a live recompute
    against a possibly-still-open period — this is what caused one of the
    wrong-YoY-reference bugs found in the Integrys workbook review."""
    if prior_total is None:
        return {'available': False}
    delta = round(current_total - prior_total, 3)
    pct = round((delta / prior_total) * 100, 2) if prior_total else None
    return {
        'available': True,
        'prior_total': round(prior_total, 3),
        'current_total': round(current_total, 3),
        'delta_tco2e': delta,
        'pct_change': pct,
        'direction': 'down' if delta < 0 else ('up' if delta > 0 else 'flat'),
    }


def compute_target_progress(baseline_year, baseline_tco2e, current_tco2e, target_pct, target_year, current_year=None):
    """% progress toward a reduction target, e.g. 'reduce 50% by 2030 vs.
    2026 baseline'. Returns None if there's no usable baseline yet (a
    fresh deployment before the first inventory closes).

    Two different questions, answered separately:
      reduced_vs_base  emissions are below the base year (any reduction at all);
      on_schedule      emissions are at or below the straight-line path from the base year to the target for
                       current_year — a 5 % cut after half the time to a 50 % target is a reduction, but late."""
    if not baseline_tco2e:
        return None
    baseline_tco2e, current_tco2e, target_pct = float(baseline_tco2e), float(current_tco2e or 0), float(target_pct or 0)
    target_tco2e = baseline_tco2e * (1 - (target_pct / 100.0))
    reduction_so_far = baseline_tco2e - current_tco2e
    reduction_needed = baseline_tco2e - target_tco2e
    pct_of_path_walked = round((reduction_so_far / reduction_needed) * 100, 1) if reduction_needed else None
    path = on_schedule = None
    if current_year and baseline_year and target_year and target_year > baseline_year:
        frac = min(1.0, max(0.0, (int(current_year) - int(baseline_year)) / (int(target_year) - int(baseline_year))))
        path = round(baseline_tco2e - reduction_needed * frac, 3)
        on_schedule = current_tco2e <= path + 1e-9
    return {
        'reduced_vs_base': current_tco2e < baseline_tco2e,
        'path_tco2e': path,
        'on_schedule': on_schedule,
        'current_year': current_year,
        'baseline_year': baseline_year,
        'baseline_tco2e': round(baseline_tco2e, 3),
        'target_year': target_year,
        'target_pct': target_pct,
        'target_tco2e': round(target_tco2e, 3),
        'current_tco2e': round(current_tco2e, 3),
        'pct_of_path_walked': pct_of_path_walked,
        'on_track': on_schedule if on_schedule is not None else (pct_of_path_walked is not None and pct_of_path_walked >= 0),
    }
