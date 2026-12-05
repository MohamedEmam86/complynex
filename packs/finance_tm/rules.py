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
"""Non-bank finance typologies (consumer finance, micro / small / medium enterprise finance, financial leasing,
factoring, mortgage finance), registered with the core engine on import.

Each scenario follows the FRA red-flag indicators of Board Decision 161/2024, art. 12, for those activities
(activity and indicator number in brackets). Defaults are starting points: rules arrive PENDING.
"""
from datetime import timedelta

from aml import tm_engine as E
from aml.tm_profiles import attr, attr_date, is_no, is_yes

REPAY = ['INSTALMENT_PAYMENT', 'EARLY_SETTLEMENT', 'PARTIAL_PREPAYMENT', 'LEASE_PAYMENT']
EARLY = ['EARLY_SETTLEMENT', 'PARTIAL_PREPAYMENT', 'LEASE_BUYOUT']
DISBURSE = ['DISBURSEMENT', 'INVOICE_PURCHASE']
RELATIVES = ['SELF', 'SPOUSE', 'PARENT', 'CHILD', 'SIBLING', 'GRANDPARENT', 'GRANDCHILD']
_p = E._p
_REF = 'FRA Board Decision 161/2024, art. 12 —'


def _t(t):
    return (t.get('transaction_type') or '').upper()


def _rel(tx):
    return str(attr(tx, 'relationship', '') or '').strip().upper().replace(' ', '_')


def _allowed(p):
    return tuple(x.upper() for x in (p.get('allowed_relations') or RELATIVES))


def fin01(tx, h, cust, p, ctx):
    """Early full / large settlement shortly after the financing was granted."""
    if _t(tx) not in E._types(p.get('types'), tuple(EARLY)):
        return None
    granted = attr_date(tx, 'disbursement_date')
    if not granted or E._amt(tx) < float(p['threshold']):
        return None
    age = (tx['_ts'] - granted).days
    if 0 <= age <= int(p['days']):
        who = '' if not is_no(tx, 'payer_is_borrower') else f" by {attr(tx, 'payer_name') or 'a third party'}"
        return E.Hit('FIN01', f"{_t(tx)} of {E._amt(tx):,.2f}{who} {age} day(s) after the financing was granted",
                     value=age)


def fin02(tx, h, cust, p, ctx):
    """Repayment made by someone other than the borrower (not a close relative)."""
    if _t(tx) not in E._types(p.get('types'), tuple(REPAY + EARLY)) or not is_no(tx, 'payer_is_borrower'):
        return None
    if _rel(tx) in _allowed(p) or E._amt(tx) < float(p['threshold']):
        return None
    return E.Hit('FIN02', f"{_t(tx)} of {E._amt(tx):,.2f} paid by {attr(tx, 'payer_name') or 'a third party'} "
                          f"(relationship: {_rel(tx) or 'not stated'})", value=E._amt(tx))


def fin03(tx, h, cust, p, ctx):
    """Cash repayments for one client from several different depositors."""
    types = E._types(p.get('types'), tuple(REPAY + EARLY))
    if _t(tx) not in types or str(attr(tx, 'payment_method', '')).upper() != 'CASH':
        return None
    start = tx['_ts'] - timedelta(days=int(p['days']))
    n = h.distinct_count(tx, start, ('FIN03', types, int(p['days'])),
                         lambda t: (str(attr(t, 'payer_name') or '').strip().lower() or None)
                         if _t(t) in types and str(attr(t, 'payment_method', '')).upper() == 'CASH' else None)
    if n >= p['threshold']:
        return E.Hit('FIN03', f"Cash repayments from {n} different people within {int(p['days'])} days", value=n)


def fin04(tx, h, cust, p, ctx):
    """Several financings in a short period."""
    if _t(tx) != 'DISBURSEMENT':
        return None
    win = [t for t in h.customer_window(tx, tx['_ts'] - timedelta(days=int(p['days']))) if _t(t) == 'DISBURSEMENT']
    if len(win) >= p['threshold']:
        return E.Hit('FIN04', f"{len(win)} financings within {int(p['days'])} days "
                              f"(total {sum(E._amt(t) for t in win):,.2f})",
                     related_ids=[t.get('id') for t in win if t is not tx], value=len(win))


def fin05(tx, h, cust, p, ctx):
    """Instalments paid from an account abroad."""
    if _t(tx) not in REPAY + EARLY:
        return None
    c = str(attr(tx, 'payer_bank_country') or '').strip().upper()
    home = str(p.get('home_country') or 'EGYPT').upper()
    if c and c not in (home, 'EG', 'مصر') and E._amt(tx) >= float(p['threshold']):
        return E.Hit('FIN05', f"{_t(tx)} of {E._amt(tx):,.2f} paid from an account in {c}", value=E._amt(tx))


def fin06(tx, h, cust, p, ctx):
    """Factoring: an invoice far larger than the client's usual invoices."""
    if _t(tx) != 'INVOICE_PURCHASE':
        return None
    prev = [E._amt(t) for t in h.customer_window(tx, tx['_ts'] - timedelta(days=int(p['days'])))
            if _t(t) == 'INVOICE_PURCHASE' and t is not tx]
    if len(prev) < 2:
        return None
    avg = sum(prev) / len(prev)
    if avg > 0 and E._amt(tx) >= avg * float(p['threshold']):
        return E.Hit('FIN06', f"Invoice of {E._amt(tx):,.2f} = {E._amt(tx) / avg:,.1f} x the client's average "
                              f"({avg:,.0f})", value=round(E._amt(tx) / avg, 2))


def fin07(tx, h, cust, p, ctx):
    """A defaulted / overdue client suddenly pays a large amount."""
    if _t(tx) not in REPAY + EARLY or not is_yes(tx, 'client_in_default'):
        return None
    if E._amt(tx) >= float(p['threshold']):
        return E.Hit('FIN07', f"{_t(tx)} of {E._amt(tx):,.2f} by a client in default — source of funds to be checked",
                     value=E._amt(tx))


def fin08(tx, h, cust, p, ctx):
    """Financing secured by assets of someone with no clear link to the client, or by a foreign bank guarantee."""
    if _t(tx) not in DISBURSE:
        return None
    owner_rel = str(attr(tx, 'collateral_owner_relationship', '') or '').strip().upper().replace(' ', '_')
    foreign = str(attr(tx, 'guarantee_bank_country') or '').strip().upper()
    bad_owner = owner_rel and owner_rel not in _allowed(p)
    bad_bank = foreign and foreign not in ('EGYPT', 'EG', 'مصر')
    if (bad_owner or bad_bank) and E._amt(tx) >= float(p['threshold']):
        why = []
        if bad_owner:
            why.append(f"collateral owned by a third party ({owner_rel})")
        if bad_bank:
            why.append(f"guarantee from a bank in {foreign}")
        return E.Hit('FIN08', f"Financing of {E._amt(tx):,.2f} with " + ' and '.join(why), value=E._amt(tx))


SPECS = {
    'FIN01': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum settlement', 'أقل مبلغ سداد'),
        'days': _p(180, 'days', 'Days since the financing was granted', 'عدد الأيام من منح التمويل'),
        'types': _p(EARLY, 'types', 'Early settlement types', 'أنواع السداد المعجل')}}, fin01),
    'FIN02': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum payment', 'أقل مبلغ سداد'),
        'allowed_relations': _p(RELATIVES, 'types', 'Relationships that are expected', 'صلات القرابة المتوقعة'),
        'types': _p(REPAY + EARLY, 'types', 'Repayment types', 'أنواع السداد')}}, fin02),
    'FIN03': ({'op': '>=', 'measure': 'count', 'needs': ('date',), 'params': {
        'threshold': _p(3, 'count', 'Different cash depositors', 'عدد المودعين المختلفين'),
        'days': _p(30, 'days', 'Window', 'الفترة'),
        'types': _p(REPAY + EARLY, 'types', 'Repayment types', 'أنواع السداد')}}, fin03),
    'FIN04': ({'op': '>=', 'measure': 'count', 'needs': ('date',), 'params': {
        'threshold': _p(3, 'count', 'Financings', 'عدد التمويلات'),
        'days': _p(90, 'days', 'Window', 'الفترة')}}, fin04),
    'FIN05': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum payment', 'أقل مبلغ سداد')}}, fin05),
    'FIN06': ({'op': '>=', 'measure': 'ratio', 'needs': ('date',), 'params': {
        'threshold': _p(3, 'ratio', 'Times the client\'s average invoice', 'كام ضعف متوسط فواتير العميل'),
        'days': _p(180, 'days', 'Window for the average', 'فترة حساب المتوسط')}}, fin06),
    'FIN07': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(50000, 'amount', 'Minimum payment', 'أقل مبلغ سداد')}}, fin07),
    'FIN08': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum financing', 'أقل مبلغ تمويل'),
        'allowed_relations': _p(RELATIVES, 'types', 'Relationships that are expected', 'صلات القرابة المتوقعة')}}, fin08),
}

for _code, (_spec, _fn) in SPECS.items():
    E.register_rule(_code, _spec, _fn)


def _r(code, en, ar, desc, ttype, thr, days, sev, ref, cur='EGP'):
    return {'rule_code': code, 'rule_name': en, 'rule_name_ar': ar, 'rule_description': desc,
            'rule_category': 'Finance', 'rule_type': ttype, 'threshold_value': thr, 'threshold_currency': cur,
            'time_period_days': days, 'severity': sev, 'reference': ref}


RULES = [
    _r('FIN01', 'Early settlement soon after the financing', 'سداد معجل بعد منح التمويل بفترة قصيرة',
       'Full or large early settlement within months of the financing.', 'PATTERN', 0, 180, 'HIGH',
       _REF + ' SME finance 1; consumer finance 2; mortgage finance 5, 9'),
    _r('FIN02', 'Repayment by an unrelated third party', 'سداد من طرف تالت مالوش صلة',
       'Instalments or settlement paid by someone other than the borrower and not a close relative.', 'PATTERN', 0, 1,
       'HIGH', _REF + ' consumer finance 5; mortgage finance 5'),
    _r('FIN03', 'Cash repayments from several people', 'سداد نقدي من أشخاص كتير مختلفين',
       'Cash repayments for one client deposited by several different people.', 'PATTERN', 3, 30, 'HIGH',
       _REF + ' consumer finance 3; leasing 4; mortgage finance 8', None),
    _r('FIN04', 'Several financings in a short period', 'تمويلات كتير في فترة قصيرة',
       'The client obtains several financings within a few months.', 'VELOCITY', 3, 90, 'MEDIUM',
       _REF + ' SME finance 4', None),
    _r('FIN05', 'Instalments paid from abroad', 'أقساط مدفوعة من حساب بره مصر',
       'Instalments paid from an account held abroad.', 'PATTERN', 0, 1, 'MEDIUM', _REF + ' leasing 1'),
    _r('FIN06', 'Factoring invoice far above the usual', 'فاتورة تخصيم أكبر بكتير من المعتاد',
       'An invoice much larger than the client\'s average invoice.', 'PATTERN', 3, 180, 'MEDIUM',
       _REF + ' factoring 3, 8, 9', None),
    _r('FIN07', 'Large payment by a client in default', 'سداد كبير من عميل متعثر',
       'A client in default suddenly pays a large amount (source of funds to be checked).', 'THRESHOLD', 50000, 1,
       'HIGH', _REF + ' consumer finance 2; mortgage finance 5, 7'),
    _r('FIN08', 'Third-party collateral or foreign bank guarantee', 'ضمان مملوك لطرف تالت أو ضمان بنك أجنبي',
       'Financing secured by assets of an unrelated person or by a guarantee from a bank abroad.', 'PATTERN', 0, 1,
       'MEDIUM', _REF + ' mortgage finance 3, 4; factoring 10'),
]
