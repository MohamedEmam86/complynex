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
Brokerage transaction-monitoring pack — scenarios, transaction types and extra fields for securities brokers.
Optional: the core engine and the upload screen know nothing about it. Enabling it adds its rules as PENDING
versions and offers the "Securities brokerage" upload template (extra columns go to transactions.attributes).
"""
from aml.tm_profiles import Field, Profile, install_pack_rules, installer_id, register_profile
from regcontrols.api import Pack, register_pack

from . import rules as R

PACK_CODE = 'brokerage_tm'

TX_TYPES = {
    'SECURITIES_PURCHASE': ('Securities purchase', 'شراء أوراق مالية'),
    'SECURITIES_SALE': ('Securities sale', 'بيع أوراق مالية'),
    'CASH_DEPOSIT': ('Cash deposit', 'إيداع نقدي'),
    'CHEQUE_DEPOSIT': ('Cheque deposit', 'إيداع شيك'),
    'TRANSFER_IN': ('Bank transfer in', 'تحويل بنكي وارد'),
    'CASH_WITHDRAWAL': ('Cash withdrawal', 'سحب نقدي'),
    'TRANSFER_OUT': ('Bank transfer out', 'تحويل بنكي صادر'),
    'CHEQUE_ISSUED': ('Cheque issued to the client', 'شيك صادر للعميل'),
    'INTERNAL_TRANSFER_OUT': ('Transfer to another client account at the company', 'تحويل لحساب عميل تاني في الشركة'),
    'INTERNAL_TRANSFER_IN': ('Transfer from another client account at the company', 'تحويل من حساب عميل تاني في الشركة'),
}
RELATIONS = ('SELF', 'SPOUSE', 'PARENT', 'CHILD', 'SIBLING', 'GRANDPARENT', 'GRANDCHILD', 'OTHER_RELATIVE', 'NONE')

FIELDS = [
    Field('investor_code', 'Unified investor code', 'الكود الموحد للمستثمر', 'text', example='2002001',
          aliases=('unified_code', 'الكود الموحد')),
    Field('isin', 'Security (ISIN or code)', 'الورقة المالية (ISIN أو الكود)', 'text', example='EGS00000X000'),
    Field('quantity', 'Quantity', 'الكمية', 'number', example='1000'),
    Field('price', 'Execution price', 'سعر التنفيذ', 'number', example='12.50'),
    Field('market_price', 'Market price at the time', 'سعر السوق وقتها', 'number', example='12.40',
          help_en='Closing or reference price of the session.', help_ar='سعر الإقفال أو السعر المرجعي للجلسة.'),
    Field('declared_annual_income', 'Declared annual income (KYC)', 'الدخل السنوي المعلن (اعرف عميلك)', 'number',
          example='600000'),
    Field('depositor_is_owner', 'Deposited by the client himself?', 'الإيداع من العميل نفسه؟', 'yesno', example='Y'),
    Field('depositor_name', 'Depositor name', 'اسم المودع', 'text'),
    Field('relationship', 'Relationship of the depositor to the client', 'صلة المودع بالعميل', 'choice',
          choices=RELATIONS, example='SELF'),
    Field('cheque_number', 'Cheque number', 'رقم الشيك', 'text'),
    Field('order_channel', 'Order channel', 'قناة الأمر', 'choice', choices=('BRANCH', 'PHONE', 'ONLINE', 'APP'),
          example='ONLINE'),
]

EXAMPLES = [
    {'customer_reference': 'BRK-2001', 'customer_name': 'Client A', 'transaction_date': '2026-12-01 10:15',
     'transaction_type': 'SECURITIES_PURCHASE', 'amount': 125000, 'currency': 'EGP', 'investor_code': '2002001',
     'isin': 'EGS00000X000', 'quantity': 10000, 'price': 12.5, 'market_price': 12.4,
     'declared_annual_income': 600000, 'order_channel': 'ONLINE'},
    {'customer_reference': 'BRK-2002', 'customer_name': 'Client B', 'transaction_date': '2026-12-01 11:00',
     'transaction_type': 'CASH_DEPOSIT', 'amount': 48000, 'currency': 'EGP', 'depositor_is_owner': 'N',
     'depositor_name': 'Person Z', 'relationship': 'NONE'},
]

DEMO = {
    'customers': [
        {'ref': 'B01', 'name': 'عميل سمسرة تجريبي ١ — كريم (DEMO)', 'type': 'INDIVIDUAL'},
        {'ref': 'B02', 'name': 'عميل سمسرة تجريبي ٢ — هالة (DEMO)', 'type': 'INDIVIDUAL'},
        {'ref': 'B03', 'name': 'شركة الفنار للتجارة — تجريبي (DEMO)', 'type': 'CORPORATE'},
        {'ref': 'B04', 'name': 'عميل سمسرة تجريبي ٤ — سامي (DEMO)', 'type': 'INDIVIDUAL'},
    ],
    'transactions': [
        # B01: funded, no trade, withdrawn — and cash deposits just below the limit
        {'customer': 'B01', 'days_ago': 12, 'type': 'CASH_DEPOSIT', 'amount': 45000, 'attrs': {'depositor_is_owner': 'Y'}},
        {'customer': 'B01', 'days_ago': 11, 'type': 'CASH_DEPOSIT', 'amount': 47000, 'attrs': {'depositor_is_owner': 'Y'}},
        {'customer': 'B01', 'days_ago': 10, 'type': 'CASH_DEPOSIT', 'amount': 49000, 'attrs': {'depositor_is_owner': 'Y'}},
        {'customer': 'B01', 'days_ago': 3, 'type': 'TRANSFER_OUT', 'amount': 138000, 'counterparty_name': 'حساب بنكي (DEMO)'},
        # B02: activity far above declared income, same-day buy/sell at a loss, far from market price
        {'customer': 'B02', 'days_ago': 20, 'type': 'TRANSFER_IN', 'amount': 900000,
         'attrs': {'declared_annual_income': 180000, 'depositor_is_owner': 'Y'}},
        {'customer': 'B02', 'days_ago': 8, 'type': 'SECURITIES_PURCHASE', 'amount': 450000,
         'attrs': {'isin': 'EGDEMO000010', 'quantity': 30000, 'price': 15.0, 'market_price': 13.2,
                   'declared_annual_income': 180000}},
        {'customer': 'B02', 'days_ago': 8, 'type': 'SECURITIES_SALE', 'amount': 396000, 'hour': 13,
         'attrs': {'isin': 'EGDEMO000010', 'quantity': 30000, 'price': 13.2, 'market_price': 13.2,
                   'declared_annual_income': 180000}},
        # B03: repeated cheques, then repeated transfers to other client accounts
        {'customer': 'B03', 'days_ago': 25, 'type': 'CHEQUE_DEPOSIT', 'amount': 70000, 'attrs': {'cheque_number': 'DEMO-11'}},
        {'customer': 'B03', 'days_ago': 20, 'type': 'CHEQUE_DEPOSIT', 'amount': 65000, 'attrs': {'cheque_number': 'DEMO-12'}},
        {'customer': 'B03', 'days_ago': 15, 'type': 'CHEQUE_DEPOSIT', 'amount': 80000, 'attrs': {'cheque_number': 'DEMO-13'}},
        {'customer': 'B03', 'days_ago': 9, 'type': 'CHEQUE_DEPOSIT', 'amount': 75000, 'attrs': {'cheque_number': 'DEMO-14'}},
        {'customer': 'B03', 'days_ago': 6, 'type': 'INTERNAL_TRANSFER_OUT', 'amount': 60000, 'counterparty_name': 'عميل آخر (DEMO)'},
        {'customer': 'B03', 'days_ago': 4, 'type': 'INTERNAL_TRANSFER_OUT', 'amount': 55000, 'counterparty_name': 'عميل آخر (DEMO)'},
        {'customer': 'B03', 'days_ago': 2, 'type': 'INTERNAL_TRANSFER_OUT', 'amount': 70000, 'counterparty_name': 'عميل ثالث (DEMO)'},
        # B04: third-party deposit; and a normal trade
        {'customer': 'B04', 'days_ago': 5, 'type': 'CASH_DEPOSIT', 'amount': 30000, 'counterparty_name': 'مودع (DEMO)',
         'attrs': {'depositor_is_owner': 'N', 'depositor_name': 'مودع (DEMO)', 'relationship': 'NONE'}},
        {'customer': 'B04', 'days_ago': 4, 'type': 'SECURITIES_PURCHASE', 'amount': 29500,
         'attrs': {'isin': 'EGDEMO000011', 'price': 5.9, 'market_price': 5.9}},
    ],
}

register_profile(Profile(
    code='brokerage', name_en='Securities brokerage', name_ar='السمسرة في الأوراق المالية',
    description_en='Client accounts at a broker: funding, withdrawals, trades with prices, cheques and internal '
                   'transfers, with the declared income for proportion checks.',
    description_ar='حسابات العملاء عند شركة السمسرة: التغذية والسحب والتداول بالأسعار والشيكات والتحويلات الداخلية، '
                   'مع الدخل المعلن عشان نقارن حجم التعامل بيه.',
    tx_types=TX_TYPES, fields=FIELDS, examples=EXAMPLES, pack_code=PACK_CODE, demo=DEMO,
    rule_codes=tuple(R.SPECS)))


def install(db, user_id=None):
    return install_pack_rules(db, R.RULES, PACK_CODE,
                              'Added by the brokerage transaction-monitoring pack: set the values for this '
                              'institution, backtest and approve before use',
                              user_id if user_id is not None else installer_id())


PACK = register_pack(Pack(
    code=PACK_CODE,
    name_en='Brokerage transaction-monitoring scenarios',
    name_ar='سيناريوهات مراقبة المعاملات لشركات السمسرة',
    description_en=('Eight brokerage scenarios from the FRA securities red flags (decision 161/2024, art. 12): funding '
                    'withdrawn without trading, activity beyond declared income, prices far from the market, repeated '
                    'internal transfers, repeated cheques, cash just below the limit, same-day loss trades, third-party '
                    'deposits — and the brokerage upload template.'),
    description_ar=('تمن سيناريوهات للسمسرة من مؤشرات الهيئة لقطاع الأوراق المالية (قرار 161/2024 م12): تغذية وسحب من غير '
                    'تداول، تعامل أكبر من الدخل المعلن، أسعار بعيدة عن السوق، تحويلات داخلية متكررة، شيكات متكررة، كاش '
                    'تحت الحد، بيع وشراء في نفس الجلسة بخسارة، إيداع من طرف تالت — ومعاها قالب الرفع.'),
    version='1',
    install=install,
))
