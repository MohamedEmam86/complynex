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
"""Custody typologies (securities custodians), registered with the core engine (aml/tm_engine.py) on import.

Sources the scenarios follow:
  * FRA Board Decision 161/2024 (AML/CFT supervisory controls) art. 12 — red-flag indicators, incl. the securities
    sector; art. 13 — targeted financial sanctions.
  * FRA Board Decision 61/2017 as amended (latest 226/2025) — protection of client accounts in the securities
    field: no transfers between client accounts or deposits by anyone but the owner (except spouse and relatives up
    to the second degree, art. 2); powers of attorney not relied on after five years (art. 3); custody contract and
    the client's own bank account for payouts (arts. 4-5); minors' accounts (art. 6); dormant accounts (arts. 7-9).
  * EMLCU CDD procedures for FRA-supervised institutions (September 2026).
Every default is a starting point: rules arrive PENDING and are approved per institution after review/backtest.
"""
from datetime import timedelta

from aml import tm_engine as E
from aml.tm_profiles import attr, attr_date, is_no, is_yes

PAYOUT = ['DIVIDEND_PAYOUT', 'COUPON_PAYOUT', 'SALE_PROCEEDS_PAYOUT', 'REDEMPTION_PAYOUT', 'CASH_WITHDRAWAL']
SEC_MOVES = ['SECURITIES_TRANSFER_IN', 'SECURITIES_TRANSFER_OUT']
OFF_MARKET = ['OFF_MARKET_TRANSFER_OUT', 'OFF_MARKET_TRANSFER_IN']
CASH_IN = ['CASH_DEPOSIT', 'CHEQUE_DEPOSIT', 'TRANSFER_IN']
DEPOSIT_CERT = ['CERTIFICATE_DEPOSIT']
SELL_OR_OUT = ['SECURITIES_SALE', 'SECURITIES_TRANSFER_OUT', 'OFF_MARKET_TRANSFER_OUT']
# spouse and relatives up to the second degree (FRA 61/2017 art. 2)
RELATIVES = ['SELF', 'SPOUSE', 'PARENT', 'CHILD', 'SIBLING', 'GRANDPARENT', 'GRANDCHILD']
_p = E._p


def _t(t):
    return (t.get('transaction_type') or '').upper()


def _rel(tx):
    return str(attr(tx, 'relationship', '') or '').strip().upper().replace(' ', '_')


def _allowed(p):
    return tuple(x.strip().upper() for x in (p.get('allowed_relations') or RELATIVES))


def cus01(tx, h, cust, p, ctx):
    """Payout to a bank account that is not the client's own."""
    if _t(tx) not in E._types(p.get('types'), tuple(PAYOUT)) or not is_no(tx, 'payout_to_owner'):
        return None
    if E._amt(tx) >= float(p['threshold']):
        who = attr(tx, 'beneficiary_name') or tx.get('counterparty_name') or '?'
        return E.Hit('CUS01', f"{E._amt(tx):,.2f} paid out to an account not in the client's name ({who})",
                     value=E._amt(tx))


def cus02(tx, h, cust, p, ctx):
    """Bank account changed shortly before a payout."""
    if _t(tx) not in E._types(p.get('types'), tuple(PAYOUT)):
        return None
    changed = attr_date(tx, 'bank_account_changed_date')
    if not changed or E._amt(tx) < float(p['threshold']):
        return None
    gap = (tx['_ts'].replace(hour=0, minute=0, second=0, microsecond=0) - changed).days
    if 0 <= gap <= int(p['days']):
        return E.Hit('CUS02', f"Payout of {E._amt(tx):,.2f} {gap} day(s) after the client's bank account was changed",
                     value=gap)


def cus03(tx, h, cust, p, ctx):
    """Securities moved between custodians again and again."""
    types = E._types(p.get('types'), tuple(SEC_MOVES))
    if _t(tx) not in types:
        return None
    win = [t for t in h.customer_window(tx, tx['_ts'] - timedelta(days=int(p['days']))) if _t(t) in types]
    if len(win) >= p['threshold']:
        return E.Hit('CUS03', f"{len(win)} transfers of securities between custodians within {int(p['days'])} days",
                     related_ids=[t.get('id') for t in win if t is not tx][-50:], value=len(win))


def cus04(tx, h, cust, p, ctx):
    """Off-market transfer of securities to / from someone who is not a close relative."""
    if _t(tx) not in E._types(p.get('types'), tuple(OFF_MARKET)):
        return None
    rel = _rel(tx)
    if rel in _allowed(p) or E._amt(tx) < float(p['threshold']):
        return None
    other = attr(tx, 'beneficiary_name') or tx.get('counterparty_name') or '?'
    return E.Hit('CUS04', f"Off-market transfer of {E._amt(tx):,.2f} with {other} "
                          f"(relationship: {rel or 'not stated'})", value=E._amt(tx))


def cus05(tx, h, cust, p, ctx):
    """Money deposited into the client's account by someone else (not a close relative)."""
    if _t(tx) not in E._types(p.get('types'), tuple(CASH_IN)) or not is_no(tx, 'depositor_is_owner'):
        return None
    if _rel(tx) in _allowed(p) or E._amt(tx) < float(p['threshold']):
        return None
    who = attr(tx, 'depositor_name') or tx.get('counterparty_name') or '?'
    return E.Hit('CUS05', f"{E._amt(tx):,.2f} deposited by a third party ({who}, relationship: {_rel(tx) or 'not stated'})",
                 value=E._amt(tx))


def cus06(tx, h, cust, p, ctx):
    """Dealing through a power of attorney older than the allowed age (five years)."""
    if not is_yes(tx, 'via_power_of_attorney'):
        return None
    issued = attr_date(tx, 'poa_date')
    if not issued:
        return E.Hit('CUS06', 'Dealing through a power of attorney whose date is not recorded', value=0)
    age = (tx['_ts'] - issued).days
    if age > float(p['threshold']) * 365:
        return E.Hit('CUS06', f"Dealing through a power of attorney issued {age // 365} year(s) ago", value=age)


def cus07(tx, h, cust, p, ctx):
    """Activity on a minor's account without a recorded court / guardianship approval."""
    if not is_yes(tx, 'is_minor_account') or is_yes(tx, 'guardian_court_approval'):
        return None
    if E._amt(tx) >= float(p['threshold']):
        return E.Hit('CUS07', f"{_t(tx)} of {E._amt(tx):,.2f} on a minor's account with no court approval recorded",
                     value=E._amt(tx))


def cus08(tx, h, cust, p, ctx):
    """Securities deposited from certificates, then sold or moved out shortly after."""
    outs = E._types(p.get('out_types'), tuple(SELL_OR_OUT))
    if _t(tx) not in outs:
        return None
    ins = E._types(p.get('in_types'), tuple(DEPOSIT_CERT))
    win = h.customer_window(tx, tx['_ts'] - timedelta(days=int(p['days'])))
    deps = [t for t in win if _t(t) in ins]
    if deps and E._amt(tx) >= float(p['threshold']):
        return E.Hit('CUS08', f"{_t(tx)} of {E._amt(tx):,.2f} within {int(p['days'])} days of a certificate deposit",
                     related_ids=[t.get('id') for t in deps][-20:], value=E._amt(tx))


def cus09(tx, h, cust, p, ctx):
    """A dormant account is reactivated and moves a large value soon after."""
    react = attr_date(tx, 'reactivation_date')
    if not react or E._amt(tx) < float(p['threshold']):
        return None
    gap = (tx['_ts'].replace(hour=0, minute=0, second=0, microsecond=0) - react).days
    if 0 <= gap <= int(p['days']):
        return E.Hit('CUS09', f"{E._amt(tx):,.2f} moved {gap} day(s) after the dormant account was reactivated",
                     value=E._amt(tx))


def cus10(tx, h, cust, p, ctx):
    """Many payouts to different bank accounts (pass-through of proceeds)."""
    types = E._types(p.get('types'), tuple(PAYOUT))
    if _t(tx) not in types:
        return None
    start = tx['_ts'] - timedelta(days=int(p['days']))
    n = h.distinct_count(tx, start, ('CUS10', types, int(p['days'])),
                         lambda t: (str(attr(t, 'payout_account', '') or t.get('counterparty_account') or '').strip() or None)
                         if _t(t) in types else None)
    if n >= p['threshold']:
        return E.Hit('CUS10', f"Payouts to {n} different bank accounts within {int(p['days'])} days", value=n)


SPECS = {
    'CUS01': ({'op': '>=', 'measure': 'amount', 'needs': ('amount',), 'params': {
        'threshold': _p(0, 'amount', 'Minimum payout', 'أقل مبلغ صرف'),
        'types': _p(PAYOUT, 'types', 'Payout types', 'أنواع الصرف')}}, cus01),
    'CUS02': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum payout', 'أقل مبلغ صرف'),
        'days': _p(30, 'days', 'Days since the bank account changed', 'عدد الأيام من تغيير الحساب البنكي'),
        'types': _p(PAYOUT, 'types', 'Payout types', 'أنواع الصرف')}}, cus02),
    'CUS03': ({'op': '>=', 'measure': 'count', 'needs': ('date',), 'params': {
        'threshold': _p(3, 'count', 'Transfers between custodians', 'عدد مرات النقل بين أمناء الحفظ'),
        'days': _p(90, 'days', 'Window', 'الفترة'),
        'types': _p(SEC_MOVES, 'types', 'Transfer types', 'أنواع النقل')}}, cus03),
    'CUS04': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum value', 'أقل قيمة'),
        'allowed_relations': _p(RELATIVES, 'types', 'Relationships allowed (FRA 61/2017)', 'صلات القرابة المسموح بها (قرار 61/2017)'),
        'types': _p(OFF_MARKET, 'types', 'Off-market transfer types', 'أنواع النقل خارج المقصورة')}}, cus04),
    'CUS05': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum deposit', 'أقل مبلغ إيداع'),
        'allowed_relations': _p(RELATIVES, 'types', 'Relationships allowed (FRA 61/2017)', 'صلات القرابة المسموح بها (قرار 61/2017)'),
        'types': _p(CASH_IN, 'types', 'Deposit types', 'أنواع الإيداع')}}, cus05),
    'CUS06': ({'op': '>', 'measure': 'count', 'needs': ('date',), 'currency': False, 'params': {
        'threshold': _p(5, 'count', 'Maximum age of the power of attorney (years)', 'أقصى عمر للتوكيل (بالسنين)')}}, cus06),
    'CUS07': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum value', 'أقل قيمة')}}, cus07),
    'CUS08': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum value sold / moved', 'أقل قيمة مباعة / منقولة'),
        'days': _p(30, 'days', 'Days after the certificate deposit', 'عدد الأيام بعد إيداع الشهادات'),
        'in_types': _p(DEPOSIT_CERT, 'types', 'Certificate deposit types', 'أنواع إيداع الشهادات'),
        'out_types': _p(SELL_OR_OUT, 'types', 'Sale / transfer-out types', 'أنواع البيع / النقل للخارج')}}, cus08),
    'CUS09': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(100000, 'amount', 'Minimum value after reactivation', 'أقل قيمة بعد إعادة التنشيط'),
        'days': _p(30, 'days', 'Days after reactivation', 'عدد الأيام بعد إعادة التنشيط')}}, cus09),
    'CUS10': ({'op': '>=', 'measure': 'count', 'needs': ('date',), 'params': {
        'threshold': _p(3, 'count', 'Different payout accounts', 'عدد حسابات الصرف المختلفة'),
        'days': _p(90, 'days', 'Window', 'الفترة'),
        'types': _p(PAYOUT, 'types', 'Payout types', 'أنواع الصرف')}}, cus10),
}

for _code, (_spec, _fn) in SPECS.items():
    E.register_rule(_code, _spec, _fn)

_REF161 = 'FRA Board Decision 161/2024, art. 12 (securities red flags)'
_REF61 = 'FRA Board Decision 61/2017 as amended (226/2025)'

RULES = [
    {'rule_code': 'CUS01', 'rule_name': 'Payout to an account not in the client\'s name',
     'rule_name_ar': 'صرف لحساب بنكي مش باسم العميل',
     'rule_description': 'Dividends, coupons or sale proceeds paid to a bank account that is not the client\'s own.',
     'rule_category': 'Custody', 'rule_type': 'PATTERN', 'threshold_value': 0, 'threshold_currency': 'EGP',
     'time_period_days': 1, 'severity': 'HIGH', 'reference': _REF61 + ' art. 5; ' + _REF161},
    {'rule_code': 'CUS02', 'rule_name': 'Bank account changed shortly before a payout',
     'rule_name_ar': 'تغيير الحساب البنكي قبل الصرف بفترة قصيرة',
     'rule_description': 'A payout soon after the client\'s bank account details were changed.',
     'rule_category': 'Custody', 'rule_type': 'PATTERN', 'threshold_value': 0, 'threshold_currency': 'EGP',
     'time_period_days': 30, 'severity': 'HIGH', 'reference': _REF161},
    {'rule_code': 'CUS03', 'rule_name': 'Frequent transfers of securities between custodians',
     'rule_name_ar': 'نقل متكرر للأوراق المالية بين أمناء الحفظ',
     'rule_description': 'Securities moved in or out to other custodians several times in a short period.',
     'rule_category': 'Custody', 'rule_type': 'VELOCITY', 'threshold_value': 3, 'time_period_days': 90,
     'severity': 'MEDIUM', 'reference': _REF161},
    {'rule_code': 'CUS04', 'rule_name': 'Off-market transfer with a non-relative',
     'rule_name_ar': 'نقل ملكية خارج المقصورة مع طرف مش قريب',
     'rule_description': 'Off-market transfer of securities with someone who is not the client, the spouse or a '
                         'relative up to the second degree.',
     'rule_category': 'Custody', 'rule_type': 'PATTERN', 'threshold_value': 0, 'threshold_currency': 'EGP',
     'time_period_days': 1, 'severity': 'HIGH', 'reference': _REF61 + ' art. 2; ' + _REF161},
    {'rule_code': 'CUS05', 'rule_name': 'Third-party deposit into the client\'s account',
     'rule_name_ar': 'إيداع في حساب العميل من طرف تالت',
     'rule_description': 'Money deposited by someone other than the account owner, the spouse or a relative up to '
                         'the second degree.',
     'rule_category': 'Custody', 'rule_type': 'PATTERN', 'threshold_value': 0, 'threshold_currency': 'EGP',
     'time_period_days': 1, 'severity': 'HIGH', 'reference': _REF61 + ' art. 2'},
    {'rule_code': 'CUS06', 'rule_name': 'Dealing through an expired power of attorney',
     'rule_name_ar': 'تعامل بتوكيل منتهي (أكتر من 5 سنين)',
     'rule_description': 'A transaction made through a power of attorney issued more than five years ago, or whose '
                         'date is not recorded.',
     'rule_category': 'Custody', 'rule_type': 'PATTERN', 'threshold_value': 5, 'time_period_days': 1,
     'severity': 'HIGH', 'reference': _REF61 + ' art. 3'},
    {'rule_code': 'CUS07', 'rule_name': 'Minor\'s account without court approval',
     'rule_name_ar': 'تعامل على حساب قاصر من غير إذن المحكمة',
     'rule_description': 'Activity on a minor\'s account with no court or guardianship-prosecution approval recorded.',
     'rule_category': 'Custody', 'rule_type': 'PATTERN', 'threshold_value': 0, 'threshold_currency': 'EGP',
     'time_period_days': 1, 'severity': 'HIGH', 'reference': _REF61 + ' art. 6'},
    {'rule_code': 'CUS08', 'rule_name': 'Certificates deposited, then sold or moved quickly',
     'rule_name_ar': 'إيداع شهادات وبيعها أو نقلها بسرعة',
     'rule_description': 'Securities deposited from certificates and sold or transferred out within a short period.',
     'rule_category': 'Custody', 'rule_type': 'PATTERN', 'threshold_value': 0, 'threshold_currency': 'EGP',
     'time_period_days': 30, 'severity': 'MEDIUM', 'reference': _REF161},
    {'rule_code': 'CUS09', 'rule_name': 'Large movement after a dormant account is reactivated',
     'rule_name_ar': 'حركة كبيرة بعد إعادة تنشيط حساب راكد',
     'rule_description': 'A large value moved soon after a dormant account was reactivated.',
     'rule_category': 'Custody', 'rule_type': 'PATTERN', 'threshold_value': 100000, 'threshold_currency': 'EGP',
     'time_period_days': 30, 'severity': 'MEDIUM', 'reference': _REF61 + ' arts. 7-9'},
    {'rule_code': 'CUS10', 'rule_name': 'Payouts to many different bank accounts',
     'rule_name_ar': 'صرف لحسابات بنكية كتير مختلفة',
     'rule_description': 'Payouts of one client sent to several different bank accounts in a short period.',
     'rule_category': 'Custody', 'rule_type': 'VELOCITY', 'threshold_value': 3, 'time_period_days': 90,
     'severity': 'MEDIUM', 'reference': _REF161},
]
