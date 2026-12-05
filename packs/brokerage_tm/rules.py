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
"""Securities brokerage typologies, registered with the core engine (aml/tm_engine.py) on import.

Each scenario follows a red-flag indicator of FRA Board Decision 161/2024, art. 12, "indicators specific to
securities activities" (numbers in brackets), or FRA Board Decision 61/2017 as amended (client-account protection).
Every default is a starting point: rules arrive PENDING and are approved per institution.
"""
from datetime import timedelta

from aml import tm_engine as E
from aml.tm_profiles import attr, is_no

BUY = ['SECURITIES_PURCHASE']
SELL = ['SECURITIES_SALE']
TRADES = BUY + SELL
FUNDING = ['CASH_DEPOSIT', 'CHEQUE_DEPOSIT', 'TRANSFER_IN']
WITHDRAW = ['CASH_WITHDRAWAL', 'TRANSFER_OUT', 'CHEQUE_ISSUED']
INTERNAL_OUT = ['INTERNAL_TRANSFER_OUT']
CHEQUES = ['CHEQUE_DEPOSIT']
RELATIVES = ['SELF', 'SPOUSE', 'PARENT', 'CHILD', 'SIBLING', 'GRANDPARENT', 'GRANDCHILD']
_p = E._p
_REF = 'FRA Board Decision 161/2024, art. 12 — securities indicator'


def _t(t):
    return (t.get('transaction_type') or '').upper()


def _num(v):
    try:
        return float(str(v).replace(',', ''))
    except (TypeError, ValueError):
        return None


def brk01(tx, h, cust, p, ctx):
    """[1] Account funded with a large amount, then withdrawn without any trade."""
    outs = E._types(p.get('out_types'), tuple(WITHDRAW))
    if _t(tx) not in outs:
        return None
    win = h.customer_window(tx, tx['_ts'] - timedelta(days=int(p['days'])))
    ins = E._types(p.get('in_types'), tuple(FUNDING))
    trades = E._types(p.get('trade_types'), tuple(TRADES))
    funded = sum(E._amt(t) for t in win if _t(t) in ins)
    if funded < float(p['threshold']) or any(_t(t) in trades for t in win):
        return None
    out = sum(E._amt(t) for t in win if _t(t) in outs)
    if out >= funded * float(p['out_pct']) / 100.0:
        return E.Hit('BRK01', f"{funded:,.2f} deposited and {out:,.2f} withdrawn within {int(p['days'])} days "
                              f"with no trade", related_ids=[t.get('id') for t in win if t is not tx][-50:], value=out)


def brk02(tx, h, cust, p, ctx):
    """[2][6] Activity out of proportion to the client's declared annual income."""
    income = _num(attr(tx, 'declared_annual_income'))
    if not income or income <= 0:
        return None
    total = h.customer_sum(tx, tx['_ts'] - timedelta(days=int(p['days'])))
    ratio = total / income
    if ratio >= float(p['threshold']):
        return E.Hit('BRK02', f"{total:,.2f} moved within {int(p['days'])} days = {ratio:,.1f} x the declared annual "
                              f"income ({income:,.0f})", value=round(ratio, 2))


def brk03(tx, h, cust, p, ctx):
    """[3] Trades far from the market price (no interest in the best price)."""
    if _t(tx) not in TRADES:
        return None
    price, mkt = _num(attr(tx, 'price')), _num(attr(tx, 'market_price'))
    if not price or not mkt:
        return None
    dev = abs(price - mkt) / mkt * 100.0
    if dev >= float(p['threshold']):
        return E.Hit('BRK03', f"{_t(tx)} at {price:,.2f} while the market price was {mkt:,.2f} ({dev:,.1f}% away)",
                     value=round(dev, 1))


def brk04(tx, h, cust, p, ctx):
    """[5] Repeated requests to move money to other accounts at the company."""
    types = E._types(p.get('types'), tuple(INTERNAL_OUT))
    if _t(tx) not in types:
        return None
    win = [t for t in h.customer_window(tx, tx['_ts'] - timedelta(days=int(p['days']))) if _t(t) in types]
    if len(win) >= p['threshold']:
        return E.Hit('BRK04', f"{len(win)} transfers to other client accounts at the company within "
                              f"{int(p['days'])} days", related_ids=[t.get('id') for t in win if t is not tx][-50:],
                     value=len(win))


def brk05(tx, h, cust, p, ctx):
    """[8] Funding by cheques / negotiable instruments again and again."""
    types = E._types(p.get('types'), tuple(CHEQUES))
    if _t(tx) not in types:
        return None
    win = [t for t in h.customer_window(tx, tx['_ts'] - timedelta(days=int(p['days']))) if _t(t) in types]
    if len(win) >= p['threshold']:
        return E.Hit('BRK05', f"{len(win)} cheque deposits within {int(p['days'])} days "
                              f"(total {sum(E._amt(t) for t in win):,.2f})",
                     related_ids=[t.get('id') for t in win if t is not tx][-50:], value=len(win))


def brk06(tx, h, cust, p, ctx):
    """[9] Several cash deposits just below the cash limit (to avoid going through a bank)."""
    if _t(tx) != 'CASH_DEPOSIT':
        return None
    lo, hi = float(p['band_low']) * p['threshold'], p['threshold']
    win = [t for t in h.customer_window(tx, tx['_ts'] - timedelta(days=int(p['days'])))
           if _t(t) == 'CASH_DEPOSIT' and lo <= E._amt(t) < hi]
    if any(t is tx for t in win) and len(win) >= int(p['min_count']):
        return E.Hit('BRK06', f"{len(win)} cash deposits between {lo:,.0f} and {hi:,.0f} within {int(p['days'])} days",
                     related_ids=[t.get('id') for t in win if t is not tx], value=len(win))


def brk07(tx, h, cust, p, ctx):
    """[3][4] Bought and sold the same security in the same session at a loss (value moved, cost ignored)."""
    if _t(tx) not in SELL:
        return None
    isin, sell = attr(tx, 'isin'), _num(attr(tx, 'price'))
    if not isin or not sell:
        return None
    day = tx['_ts'].replace(hour=0, minute=0, second=0, microsecond=0)
    buys = [t for t in h.customer_window(tx, day) if _t(t) in BUY and attr(t, 'isin') == isin and _num(attr(t, 'price'))]
    if not buys:
        return None
    buy = max(_num(attr(t, 'price')) for t in buys)
    loss = (buy - sell) / buy * 100.0
    if loss >= float(p['threshold']):
        return E.Hit('BRK07', f"Bought {isin} at {buy:,.2f} and sold it the same day at {sell:,.2f} ({loss:,.1f}% loss)",
                     related_ids=[t.get('id') for t in buys], value=round(loss, 1))


def brk08(tx, h, cust, p, ctx):
    """FRA 61/2017 art. 2: money deposited by someone other than the client (not a close relative)."""
    if _t(tx) not in FUNDING or not is_no(tx, 'depositor_is_owner'):
        return None
    rel = str(attr(tx, 'relationship', '') or '').strip().upper().replace(' ', '_')
    if rel in tuple(x.upper() for x in (p.get('allowed_relations') or RELATIVES)) or E._amt(tx) < float(p['threshold']):
        return None
    return E.Hit('BRK08', f"{E._amt(tx):,.2f} deposited by {attr(tx, 'depositor_name') or 'a third party'} "
                          f"(relationship: {rel or 'not stated'})", value=E._amt(tx))


SPECS = {
    'BRK01': ({'op': '>=', 'measure': 'amount', 'needs': ('date',), 'params': {
        'threshold': _p(100000, 'amount', 'Minimum amount deposited', 'أقل مبلغ متودع'),
        'days': _p(30, 'days', 'Window', 'الفترة'),
        'out_pct': _p(80, 'percent', 'Share withdrawn again', 'نسبة اللي اتسحب تاني'),
        'in_types': _p(FUNDING, 'types', 'Funding types', 'أنواع التغذية'),
        'out_types': _p(WITHDRAW, 'types', 'Withdrawal types', 'أنواع السحب'),
        'trade_types': _p(TRADES, 'types', 'Trade types', 'أنواع التداول')}}, brk01),
    'BRK02': ({'op': '>=', 'measure': 'ratio', 'needs': ('date',), 'params': {
        'threshold': _p(3, 'ratio', 'Times the declared annual income', 'كام ضعف الدخل السنوي المعلن'),
        'days': _p(90, 'days', 'Window', 'الفترة')}}, brk02),
    'BRK03': ({'op': '>=', 'measure': 'percent', 'currency': False, 'params': {
        'threshold': _p(10, 'percent', 'Distance from the market price', 'البعد عن سعر السوق')}}, brk03),
    'BRK04': ({'op': '>=', 'measure': 'count', 'needs': ('date',), 'params': {
        'threshold': _p(3, 'count', 'Internal transfers', 'عدد التحويلات الداخلية'),
        'days': _p(30, 'days', 'Window', 'الفترة'),
        'types': _p(INTERNAL_OUT, 'types', 'Internal transfer types', 'أنواع التحويل الداخلي')}}, brk04),
    'BRK05': ({'op': '>=', 'measure': 'count', 'needs': ('date',), 'params': {
        'threshold': _p(4, 'count', 'Cheque deposits', 'عدد إيداعات الشيكات'),
        'days': _p(30, 'days', 'Window', 'الفترة'),
        'types': _p(CHEQUES, 'types', 'Cheque types', 'أنواع الشيكات')}}, brk05),
    'BRK06': ({'op': '>=', 'measure': 'count', 'params': {
        'threshold': _p(50000, 'amount', 'Cash limit set by the regulator / the company', 'حد التعامل النقدي'),
        'days': _p(7, 'days', 'Window', 'الفترة'),
        'min_count': _p(3, 'count', 'Deposits just below the limit', 'عدد الإيداعات تحت الحد مباشرة'),
        'band_low': _p(0.8, 'ratio', 'Lower edge of the band (x limit)', 'بداية النطاق (× الحد)')}}, brk06),
    'BRK07': ({'op': '>=', 'measure': 'percent', 'currency': False, 'params': {
        'threshold': _p(5, 'percent', 'Loss on the same-day round trip', 'نسبة الخسارة في نفس الجلسة')}}, brk07),
    'BRK08': ({'op': '>=', 'measure': 'amount', 'params': {
        'threshold': _p(0, 'amount', 'Minimum deposit', 'أقل مبلغ إيداع'),
        'allowed_relations': _p(RELATIVES, 'types', 'Relationships allowed (FRA 61/2017)', 'صلات القرابة المسموح بها (قرار 61/2017)')}}, brk08),
}

for _code, (_spec, _fn) in SPECS.items():
    E.register_rule(_code, _spec, _fn)


def _r(code, en, ar, desc, ttype, thr, days, sev, ref, cur='EGP'):
    return {'rule_code': code, 'rule_name': en, 'rule_name_ar': ar, 'rule_description': desc,
            'rule_category': 'Brokerage', 'rule_type': ttype, 'threshold_value': thr, 'threshold_currency': cur,
            'time_period_days': days, 'severity': sev, 'reference': ref}


RULES = [
    _r('BRK01', 'Funds deposited and withdrawn without trading', 'تغذية الحساب وسحبها من غير تداول',
       'A large deposit withdrawn again with no trade in between.', 'PATTERN', 100000, 30, 'HIGH', _REF + ' 1'),
    _r('BRK02', 'Activity out of proportion to declared income', 'تعاملات مش متناسبة مع الدخل المعلن',
       'Value moved in the period is a multiple of the client\'s declared annual income.', 'THRESHOLD', 3, 90,
       'MEDIUM', _REF + ' 2, 6', None),
    _r('BRK03', 'Trades far from the market price', 'تداول بسعر بعيد عن سعر السوق',
       'Buy or sell at a price far from the market price (no interest in the best price).', 'PATTERN', 10, 1,
       'MEDIUM', _REF + ' 3', None),
    _r('BRK04', 'Repeated transfers to other client accounts', 'تحويلات متكررة لحسابات تانية في الشركة',
       'Several requests to move money to other accounts at the company.', 'VELOCITY', 3, 30, 'HIGH',
       _REF + ' 5; FRA 61/2017 art. 2', None),
    _r('BRK05', 'Repeated funding by cheques', 'تغذية متكررة بشيكات',
       'Account funded by cheques or negotiable instruments again and again.', 'VELOCITY', 4, 30, 'MEDIUM',
       _REF + ' 8', None),
    _r('BRK06', 'Cash deposits just below the cash limit', 'إيداعات نقدية تحت حد التعامل النقدي',
       'Several cash deposits just below the cash limit within a few days.', 'PATTERN', 50000, 7, 'HIGH',
       _REF + ' 9'),
    _r('BRK07', 'Same-day buy and sell at a loss', 'شراء وبيع في نفس الجلسة بخسارة',
       'The same security bought and sold on the same day at a loss.', 'PATTERN', 5, 1, 'MEDIUM',
       _REF + ' 3, 4', None),
    _r('BRK08', 'Third-party deposit into the client\'s account', 'إيداع في حساب العميل من طرف تالت',
       'Money deposited by someone other than the client, the spouse or a relative up to the second degree.',
       'PATTERN', 0, 1, 'HIGH', 'FRA Board Decision 61/2017 as amended, art. 2'),
]
