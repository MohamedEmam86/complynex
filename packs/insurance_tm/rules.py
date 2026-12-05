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
"""Insurance typologies (life / savings / investment-linked policies), registered with the core engine on import.

Each scenario follows a red-flag indicator of FRA Board Decision 161/2024, art. 12, "indicators specific to
insurance" (numbers in brackets). Defaults are starting points: rules arrive PENDING and are approved per company.
"""
from datetime import timedelta

from aml import tm_engine as E
from aml.tm_profiles import attr, attr_date, is_no, is_yes

PREMIUMS = ['PREMIUM_PAYMENT', 'TOP_UP']
EXITS = ['SURRENDER', 'CANCELLATION', 'FREE_LOOK_CANCELLATION', 'PARTIAL_WITHDRAWAL']
PAYOUTS = EXITS + ['CLAIM_PAYOUT', 'MATURITY_PAYOUT', 'PREMIUM_REFUND']
RELATIVES = ['SELF', 'SPOUSE', 'PARENT', 'CHILD', 'SIBLING', 'GRANDPARENT', 'GRANDCHILD']
_p = E._p
_REF = 'FRA Board Decision 161/2024, art. 12 — insurance indicator'


def _t(t):
    return (t.get('transaction_type') or '').upper()


def _num(v):
    try:
        return float(str(v).replace(',', ''))
    except (TypeError, ValueError):
        return None


def _days_since_start(tx):
    start = attr_date(tx, 'policy_start_date')
    return (tx['_ts'] - start).days if start else None


def _rel(tx):
    return str(attr(tx, 'relationship', '') or '').strip().upper().replace(' ', '_')


def _home(p):
    return str(p.get('home_country') or 'EGYPT').strip().upper()


def ins01(tx, h, cust, p, ctx):
    """[7][8] Single premium or a large top-up paid in one go."""
    if _t(tx) not in PREMIUMS:
        return None
    one_go = is_yes(tx, 'single_premium') or _t(tx) == 'TOP_UP'
    if one_go and E._amt(tx) >= float(p['threshold']):
        what = 'single premium' if is_yes(tx, 'single_premium') else 'top-up'
        return E.Hit('INS01', f"{what} of {E._amt(tx):,.2f} paid in one go (policy {attr(tx, 'policy_number') or '?'})",
                     value=E._amt(tx))


def ins02(tx, h, cust, p, ctx):
    """[2][9][13] Surrender / cancellation shortly after the policy started."""
    if _t(tx) not in E._types(p.get('types'), tuple(EXITS)):
        return None
    age = _days_since_start(tx)
    if age is not None and 0 <= age <= int(p['days']) and E._amt(tx) >= float(p['threshold']):
        pen = _num(attr(tx, 'penalty_amount'))
        extra = f", penalty {pen:,.2f} accepted" if pen else ''
        return E.Hit('INS02', f"{_t(tx)} of {E._amt(tx):,.2f} {age} day(s) after the policy started{extra}", value=age)


def ins03(tx, h, cust, p, ctx):
    """[9][12] Beneficiary changed to someone with no clear link to the client."""
    if _t(tx) != 'BENEFICIARY_CHANGE':
        return None
    rel = _rel(tx)
    if rel in tuple(x.upper() for x in (p.get('allowed_relations') or RELATIVES)):
        return None
    age = _days_since_start(tx)
    return E.Hit('INS03', f"Beneficiary changed to {attr(tx, 'new_beneficiary') or '?'} (relationship: {rel or 'not stated'})"
                          + (f", {age} day(s) after the policy started" if age is not None else ''), value=age or 0)


def ins04(tx, h, cust, p, ctx):
    """[10] Policy loan at (near) the maximum shortly after a single-premium policy started."""
    if _t(tx) != 'POLICY_LOAN':
        return None
    age, pct = _days_since_start(tx), _num(attr(tx, 'loan_pct_of_value'))
    if age is not None and age <= int(p['days']) and pct is not None and pct >= float(p['threshold']):
        return E.Hit('INS04', f"Loan of {pct:,.0f}% of the policy value {age} day(s) after it started", value=pct)


def ins05(tx, h, cust, p, ctx):
    """[11] Premium paid from abroad, or a refund / surrender sent abroad."""
    if _t(tx) not in PREMIUMS + PAYOUTS:
        return None
    country = str((attr(tx, 'payer_country') if _t(tx) in PREMIUMS else attr(tx, 'payee_country')) or '').strip().upper()
    if country and country not in (_home(p), 'EG', 'مصر') and E._amt(tx) >= float(p['threshold']):
        way = 'paid from' if _t(tx) in PREMIUMS else 'sent to'
        return E.Hit('INS05', f"{_t(tx)} of {E._amt(tx):,.2f} {way} {country}", value=E._amt(tx))


def ins06(tx, h, cust, p, ctx):
    """Premium paid by a third party with no clear link to the policyholder."""
    if _t(tx) not in PREMIUMS or not is_no(tx, 'payer_is_policyholder'):
        return None
    rel = _rel(tx)
    if rel in tuple(x.upper() for x in (p.get('allowed_relations') or RELATIVES)) or E._amt(tx) < float(p['threshold']):
        return None
    return E.Hit('INS06', f"Premium of {E._amt(tx):,.2f} paid by {attr(tx, 'payer_name') or 'a third party'} "
                          f"(relationship: {rel or 'not stated'})", value=E._amt(tx))


def ins07(tx, h, cust, p, ctx):
    """[4][6] Several new policies bought in a short period."""
    if _t(tx) not in PREMIUMS:
        return None
    start = tx['_ts'] - timedelta(days=int(p['days']))
    n = h.distinct_count(tx, start, ('INS07', int(p['days'])),
                         lambda t: (attr(t, 'policy_number') or None) if _t(t) in PREMIUMS else None)
    if n >= p['threshold']:
        return E.Hit('INS07', f"Premiums on {n} different policies within {int(p['days'])} days", value=n)


def ins08(tx, h, cust, p, ctx):
    """[9][13] Surrender / refund paid to someone other than the policyholder."""
    if _t(tx) not in PAYOUTS or not is_no(tx, 'payee_is_policyholder'):
        return None
    if E._amt(tx) >= float(p['threshold']):
        return E.Hit('INS08', f"{_t(tx)} of {E._amt(tx):,.2f} paid to {attr(tx, 'payee_name') or 'a third party'}",
                     value=E._amt(tx))


SPECS = {
    'INS01': ({'op': '>=', 'measure': 'amount', 'needs': ('amount',), 'params': {
        'threshold': _p(250000, 'amount', 'Minimum single premium / top-up', 'أقل قسط وحيد / زيادة')}}, ins01),
    'INS02': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum value', 'أقل قيمة'),
        'days': _p(180, 'days', 'Days since the policy started', 'عدد الأيام من بداية الوثيقة'),
        'types': _p(EXITS, 'types', 'Surrender / cancellation types', 'أنواع الاسترداد / الإلغاء')}}, ins02),
    'INS03': ({'op': 'flag', 'measure': 'flag', 'needs': (), 'params': {
        'allowed_relations': _p(RELATIVES, 'types', 'Relationships that are expected', 'صلات القرابة المتوقعة')}}, ins03),
    'INS04': ({'op': '>=', 'measure': 'percent', 'currency': False, 'params': {
        'threshold': _p(80, 'percent', 'Loan as a share of the policy value', 'القرض كنسبة من قيمة الوثيقة'),
        'days': _p(180, 'days', 'Days since the policy started', 'عدد الأيام من بداية الوثيقة')}}, ins04),
    'INS05': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum value', 'أقل قيمة')}}, ins05),
    'INS06': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum premium', 'أقل قسط'),
        'allowed_relations': _p(RELATIVES, 'types', 'Relationships that are expected', 'صلات القرابة المتوقعة')}}, ins06),
    'INS07': ({'op': '>=', 'measure': 'count', 'needs': ('date',), 'params': {
        'threshold': _p(3, 'count', 'Different policies', 'عدد الوثائق المختلفة'),
        'days': _p(90, 'days', 'Window', 'الفترة')}}, ins07),
    'INS08': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum payout', 'أقل مبلغ صرف')}}, ins08),
}

for _code, (_spec, _fn) in SPECS.items():
    E.register_rule(_code, _spec, _fn)


def _r(code, en, ar, desc, ttype, thr, days, sev, ref, cur='EGP'):
    return {'rule_code': code, 'rule_name': en, 'rule_name_ar': ar, 'rule_description': desc,
            'rule_category': 'Insurance', 'rule_type': ttype, 'threshold_value': thr, 'threshold_currency': cur,
            'time_period_days': days, 'severity': sev, 'reference': ref}


RULES = [
    _r('INS01', 'Large single premium or top-up', 'قسط وحيد أو زيادة كبيرة دفعة واحدة',
       'A single premium or a large top-up paid in one go.', 'THRESHOLD', 250000, 1, 'MEDIUM', _REF + ' 7, 8'),
    _r('INS02', 'Early surrender or cancellation', 'استرداد أو إلغاء مبكر للوثيقة',
       'Surrender or cancellation within months of the policy start, often accepting a penalty.', 'PATTERN', 0, 180,
       'HIGH', _REF + ' 2, 9, 13'),
    _r('INS03', 'Beneficiary changed to an unrelated person', 'تغيير المستفيد لشخص مالوش صلة',
       'The beneficiary is changed to someone with no clear link to the client.', 'PATTERN', 0, 1, 'HIGH',
       _REF + ' 9, 12', None),
    _r('INS04', 'Maximum policy loan soon after a single premium', 'اقتراض أقصى قيمة من الوثيقة بعد فترة قصيرة',
       'A loan near the policy value shortly after a single-premium policy started.', 'PATTERN', 80, 180, 'HIGH',
       _REF + ' 10', None),
    _r('INS05', 'Premium from abroad or payout sent abroad', 'قسط من الخارج أو استرداد للخارج',
       'Premiums paid by transfers from abroad, or surrender / refund sent to a foreign party.', 'PATTERN', 0, 1,
       'HIGH', _REF + ' 11'),
    _r('INS06', 'Premium paid by an unrelated third party', 'قسط مدفوع من طرف تالت مالوش صلة',
       'The premium is paid by someone with no clear link to the policyholder.', 'PATTERN', 0, 1, 'MEDIUM',
       _REF + ' 9, 12'),
    _r('INS07', 'Several policies bought in a short period', 'شراء وثائق كتير في فترة قصيرة',
       'Premiums on several different policies within a few months.', 'VELOCITY', 3, 90, 'MEDIUM', _REF + ' 4, 6',
       None),
    _r('INS08', 'Payout to someone other than the policyholder', 'صرف لحد غير حامل الوثيقة',
       'A surrender, refund or claim paid to someone other than the policyholder.', 'PATTERN', 0, 1, 'HIGH',
       _REF + ' 9, 13'),
]
