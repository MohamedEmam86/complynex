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
Custody transaction-monitoring pack — scenarios, transaction types and extra fields for securities custodians
(أمناء الحفظ). Optional: the core engine (aml/tm_engine.py) and the upload screen know nothing about it.

Enabling it (Compliance Controls > Content packs):
  * adds its rules to tm_rules as PENDING versions (nothing monitors until a compliance officer reviews the
    parameters, backtests and approves them — the values are starting points, set per institution);
  * offers the "Securities custody" template on Transactions > Upload: the custody columns (payout to owner,
    relationship, power of attorney, minor's account, reactivation …) are stored in transactions.attributes.
"""
import json

from aml.tm_profiles import Field, Profile, register_profile
from regcontrols.api import Pack, register_pack

from . import rules as R

PACK_CODE = 'custody_tm'

TX_TYPES = {
    'SECURITIES_PURCHASE': ('Securities purchase', 'شراء أوراق مالية'),
    'SECURITIES_SALE': ('Securities sale', 'بيع أوراق مالية'),
    'SECURITIES_TRANSFER_IN': ('Securities transferred in from another custodian', 'نقل أوراق من أمين حفظ آخر'),
    'SECURITIES_TRANSFER_OUT': ('Securities transferred out to another custodian', 'نقل أوراق لأمين حفظ آخر'),
    'OFF_MARKET_TRANSFER_IN': ('Off-market transfer in (gift, inheritance …)', 'نقل ملكية وارد خارج المقصورة (هبة، ميراث …)'),
    'OFF_MARKET_TRANSFER_OUT': ('Off-market transfer out', 'نقل ملكية صادر خارج المقصورة'),
    'CERTIFICATE_DEPOSIT': ('Deposit of securities from certificates', 'إيداع أوراق من شهادات'),
    'DIVIDEND_PAYOUT': ('Dividend paid out', 'صرف كوبون / توزيعات'),
    'COUPON_PAYOUT': ('Bond coupon paid out', 'صرف عائد سندات'),
    'SALE_PROCEEDS_PAYOUT': ('Sale proceeds paid out', 'صرف حصيلة بيع'),
    'REDEMPTION_PAYOUT': ('Redemption paid out', 'صرف قيمة استرداد'),
    'CASH_DEPOSIT': ('Cash deposit', 'إيداع نقدي'),
    'CHEQUE_DEPOSIT': ('Cheque deposit', 'إيداع شيك'),
    'TRANSFER_IN': ('Bank transfer in', 'تحويل بنكي وارد'),
    'CASH_WITHDRAWAL': ('Cash withdrawal', 'سحب نقدي'),
    'TRANSFER_OUT': ('Bank transfer out', 'تحويل بنكي صادر'),
}

RELATIONS = ('SELF', 'SPOUSE', 'PARENT', 'CHILD', 'SIBLING', 'GRANDPARENT', 'GRANDCHILD', 'OTHER_RELATIVE', 'NONE')

FIELDS = [
    Field('investor_code', 'Unified investor code', 'الكود الموحد للمستثمر', 'text',
          'The client\'s unified code at the central depository.', 'كود العميل الموحد لدى مصر للمقاصة.',
          example='1234567', aliases=('unified_code', 'الكود الموحد')),
    Field('custody_account', 'Custody account number', 'رقم حساب الحفظ', 'text', example='CA-0001'),
    Field('isin', 'Security (ISIN or code)', 'الورقة المالية (ISIN أو الكود)', 'text', example='EGS00000X000'),
    Field('quantity', 'Quantity', 'الكمية', 'number', example='1000'),
    Field('payout_to_owner', 'Paid to the client\'s own bank account?', 'الصرف لحساب العميل نفسه؟', 'yesno',
          'Payouts only: Y if the receiving bank account is in the client\'s name.',
          'للصرف بس: Y لو الحساب البنكي المستلم باسم العميل.', example='Y'),
    Field('payout_account', 'Receiving bank account', 'الحساب البنكي المستلم', 'text', example='EG00 0000 0000'),
    Field('beneficiary_name', 'Receiving party name', 'اسم الطرف المستلم', 'text'),
    Field('bank_account_changed_date', 'Date the client\'s bank account last changed', 'تاريخ آخر تغيير للحساب البنكي',
          'date', example='2026-11-15'),
    Field('depositor_is_owner', 'Deposited by the client himself?', 'الإيداع من العميل نفسه؟', 'yesno',
          'Deposits only: N if someone else paid the money in.', 'للإيداع بس: N لو حد تاني هو اللي أودع.', example='Y'),
    Field('depositor_name', 'Depositor name', 'اسم المودع', 'text'),
    Field('relationship', 'Relationship of the other party to the client', 'صلة الطرف الآخر بالعميل', 'choice',
          'For third-party deposits and off-market transfers.', 'للإيداع من طرف تالت ونقل الملكية خارج المقصورة.',
          choices=RELATIONS, example='SELF'),
    Field('via_power_of_attorney', 'Made through a power of attorney?', 'تم بتوكيل؟', 'yesno', example='N'),
    Field('poa_date', 'Power of attorney date (issued / last renewed)', 'تاريخ التوكيل (إصدار / آخر تجديد)', 'date'),
    Field('is_minor_account', 'Minor\'s account?', 'حساب قاصر؟', 'yesno', example='N'),
    Field('guardian_court_approval', 'Court / guardianship approval on file?', 'إذن المحكمة / نيابة الولاية موجود؟',
          'yesno', example=''),
    Field('reactivation_date', 'Dormant account reactivation date', 'تاريخ إعادة تنشيط الحساب الراكد', 'date'),
    Field('counterparty_custodian', 'Other custodian (transfers)', 'أمين الحفظ الآخر (في النقل)', 'text'),
    Field('channel', 'Channel', 'القناة', 'choice', choices=('BRANCH', 'ONLINE', 'APP', 'BROKER'), example='BRANCH'),
]

EXAMPLES = [
    {'customer_reference': 'INV-1001', 'customer_name': 'Client A', 'transaction_date': '2026-12-01 10:00',
     'transaction_type': 'DIVIDEND_PAYOUT', 'amount': 25000, 'currency': 'EGP', 'investor_code': '1001001',
     'custody_account': 'CA-1001', 'isin': 'EGS00000X000', 'payout_to_owner': 'N', 'payout_account': 'EG00 1111',
     'beneficiary_name': 'Person X', 'bank_account_changed_date': '2026-11-25', 'channel': 'BRANCH'},
    {'customer_reference': 'INV-1002', 'customer_name': 'Client B', 'transaction_date': '2026-12-02 12:30',
     'transaction_type': 'OFF_MARKET_TRANSFER_OUT', 'amount': 400000, 'currency': 'EGP', 'investor_code': '1001002',
     'isin': 'EGS00000Y000', 'quantity': 5000, 'beneficiary_name': 'Person Y', 'relationship': 'NONE',
     'via_power_of_attorney': 'Y', 'poa_date': '2019-03-10', 'channel': 'BRANCH'},
]

register_profile(Profile(
    code='custody', name_en='Securities custody', name_ar='أمناء الحفظ',
    description_en='Custody accounts: securities movements, off-market transfers, payouts and deposits, with the '
                   'FRA 61/2017 account-protection fields (payout to owner, relationship, power of attorney, minors, '
                   'dormant accounts).',
    description_ar='حسابات الحفظ: حركة الأوراق المالية، ونقل الملكية خارج المقصورة، والصرف والإيداع، مع خانات قرار '
                   'الهيئة 61/2017 لحماية الحسابات (الصرف لصاحب الحساب، صلة القرابة، التوكيل، القُصّر، الحسابات الراكدة).',
    tx_types=TX_TYPES, fields=FIELDS, examples=EXAMPLES, pack_code=PACK_CODE))


def _installer_id():
    try:
        from flask_login import current_user
        if current_user and current_user.is_authenticated:
            return int(current_user.id)
    except Exception:
        pass
    return None


def install(db, user_id=None):
    """Idempotent: each rule once, as a PENDING version proposed by whoever enables the pack."""
    user_id = user_id if user_id is not None else _installer_id()
    added = 0
    for r in R.RULES:
        if db.execute("SELECT 1 FROM tm_rules WHERE rule_code = %s", (r['rule_code'],)).fetchone():
            continue
        db.execute("""
            INSERT INTO tm_rules (rule_code, rule_name, rule_name_ar, rule_description, rule_category, rule_type,
                                  threshold_value, threshold_currency, time_period_days, severity, parameters,
                                  reference, pack_code, change_reason, is_active, status, created_by, created_at,
                                  version)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,0,'PENDING',%s,NOW(),1)""",
            (r['rule_code'], r['rule_name'], r['rule_name_ar'], r['rule_description'], r['rule_category'],
             r['rule_type'], r['threshold_value'], r.get('threshold_currency'), r.get('time_period_days') or 1,
             r['severity'], json.dumps(r.get('parameters') or {}), r.get('reference'), PACK_CODE,
             'Added by the custody transaction-monitoring pack: set the values for this institution, backtest and '
             'approve before use', user_id))
        added += 1
    db.commit()
    return {'rules_added': added, 'rules_in_pack': len(R.RULES)}


PACK = register_pack(Pack(
    code=PACK_CODE,
    name_en='Custody transaction-monitoring scenarios',
    name_ar='سيناريوهات مراقبة المعاملات لأمناء الحفظ',
    description_en=('Ten custody scenarios (payouts to others\' accounts, bank-account changes before payouts, '
                    'off-market transfers with non-relatives, third-party deposits, expired powers of attorney, '
                    'minors\' accounts, dormant-account reactivation …) and the custody upload template. Rules arrive '
                    'pending: set the values per institution, backtest and approve.'),
    description_ar=('عشر سيناريوهات لأمناء الحفظ (صرف لحساب حد تاني، تغيير الحساب البنكي قبل الصرف، نقل ملكية مع طرف '
                    'مش قريب، إيداع من طرف تالت، توكيل منتهي، حسابات القُصّر، تنشيط حساب راكد …) وقالب رفع خاص '
                    'بالحفظ. القواعد بتتضاف معلقة: اضبط القيم لكل مؤسسة، واختبرها، واعتمدها.'),
    version='1',
    install=install,
))
