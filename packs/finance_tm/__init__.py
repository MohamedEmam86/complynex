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
Non-bank finance transaction-monitoring pack — consumer finance, micro / small / medium enterprise finance, financial
leasing, factoring and mortgage finance. Optional: the core knows nothing about it. Enabling it adds its rules as
PENDING versions and offers the "Non-bank finance" upload template (extra columns go to transactions.attributes).
"""
from aml.tm_profiles import Field, Profile, install_pack_rules, installer_id, register_profile
from regcontrols.api import Pack, register_pack

from . import rules as R

PACK_CODE = 'finance_tm'

TX_TYPES = {
    'DISBURSEMENT': ('Financing disbursed', 'صرف التمويل'),
    'INSTALMENT_PAYMENT': ('Instalment paid', 'سداد قسط'),
    'PARTIAL_PREPAYMENT': ('Partial early payment', 'سداد معجل جزئي'),
    'EARLY_SETTLEMENT': ('Full early settlement', 'سداد معجل كلي'),
    'LEASE_PAYMENT': ('Lease instalment', 'قسط تأجير تمويلي'),
    'LEASE_BUYOUT': ('Early purchase of the leased asset', 'شراء الأصل المؤجر قبل نهاية العقد'),
    'INVOICE_PURCHASE': ('Invoice purchased (factoring)', 'شراء فاتورة (تخصيم)'),
    'INVOICE_COLLECTION': ('Invoice collected from the debtor', 'تحصيل فاتورة من المدين'),
    'REFUND': ('Refund to the client', 'رد مبلغ للعميل'),
}
RELATIONS = ('SELF', 'SPOUSE', 'PARENT', 'CHILD', 'SIBLING', 'GRANDPARENT', 'GRANDCHILD', 'OTHER_RELATIVE', 'NONE')

FIELDS = [
    Field('product', 'Product', 'المنتج', 'choice',
          choices=('CONSUMER', 'MICRO', 'SME', 'LEASING', 'FACTORING', 'MORTGAGE'), example='CONSUMER'),
    Field('contract_number', 'Contract number', 'رقم العقد', 'text', example='FIN-0001'),
    Field('disbursement_date', 'Date the financing was granted', 'تاريخ منح التمويل', 'date', example='2026-08-01'),
    Field('financed_amount', 'Financed amount', 'قيمة التمويل', 'number', example='150000'),
    Field('payment_method', 'Payment method', 'طريقة السداد', 'choice',
          choices=('CASH', 'BANK_TRANSFER', 'CHEQUE', 'WALLET', 'CARD', 'FAWRY'), example='CASH'),
    Field('payer_is_borrower', 'Paid by the borrower himself?', 'السداد من العميل نفسه؟', 'yesno', example='Y'),
    Field('payer_name', 'Payer name', 'اسم الدافع', 'text'),
    Field('relationship', 'Relationship of the payer to the client', 'صلة الدافع بالعميل', 'choice',
          choices=RELATIONS, example='SELF'),
    Field('payer_bank_country', 'Country of the paying account', 'دولة الحساب الدافع', 'text', example='Egypt'),
    Field('client_in_default', 'Client in default / overdue?', 'العميل متعثر / متأخر؟', 'yesno', example='N'),
    Field('collateral_owner_relationship', 'Collateral owner (relationship to client)', 'مالك الضمان (صلته بالعميل)',
          'choice', choices=RELATIONS),
    Field('guarantee_bank_country', 'Country of the guaranteeing bank', 'دولة البنك الضامن', 'text'),
    Field('debtor_name', 'Debtor (factoring)', 'المدين (تخصيم)', 'text'),
]

EXAMPLES = [
    {'customer_reference': 'FIN-4001', 'customer_name': 'Client A', 'transaction_date': '2026-12-01 10:00',
     'transaction_type': 'INSTALMENT_PAYMENT', 'amount': 4500, 'currency': 'EGP', 'product': 'CONSUMER',
     'contract_number': 'FIN-0001', 'disbursement_date': '2026-08-01', 'payment_method': 'FAWRY',
     'payer_is_borrower': 'Y', 'payer_bank_country': 'Egypt', 'client_in_default': 'N'},
    {'customer_reference': 'FIN-4002', 'customer_name': 'Client B', 'transaction_date': '2026-12-02 13:00',
     'transaction_type': 'EARLY_SETTLEMENT', 'amount': 210000, 'currency': 'EGP', 'product': 'SME',
     'contract_number': 'FIN-0002', 'disbursement_date': '2026-10-20', 'payment_method': 'CASH',
     'payer_is_borrower': 'N', 'payer_name': 'Person X', 'relationship': 'NONE'},
]

DEMO = {
    'customers': [
        {'ref': 'F01', 'name': 'عميل تمويل تجريبي ١ — مشروع صغير (DEMO)', 'type': 'INDIVIDUAL'},
        {'ref': 'F02', 'name': 'عميل تمويل تجريبي ٢ — تمويل استهلاكي (DEMO)', 'type': 'INDIVIDUAL'},
        {'ref': 'F03', 'name': 'شركة النيل للتوريدات — تخصيم تجريبي (DEMO)', 'type': 'CORPORATE'},
        {'ref': 'F04', 'name': 'شركة الدلتا للنقل — تأجير تجريبي (DEMO)', 'type': 'CORPORATE'},
    ],
    'transactions': [
        # F01: several SME financings in weeks, then early full settlement by an unrelated person in cash
        {'customer': 'F01', 'days_ago': 70, 'type': 'DISBURSEMENT', 'amount': 200000,
         'attrs': {'product': 'SME', 'contract_number': 'FIN-DEMO-11'}},
        {'customer': 'F01', 'days_ago': 50, 'type': 'DISBURSEMENT', 'amount': 150000,
         'attrs': {'product': 'MICRO', 'contract_number': 'FIN-DEMO-12'}},
        {'customer': 'F01', 'days_ago': 30, 'type': 'DISBURSEMENT', 'amount': 180000,
         'attrs': {'product': 'SME', 'contract_number': 'FIN-DEMO-13'}},
        {'customer': 'F01', 'days_ago': 6, 'type': 'EARLY_SETTLEMENT', 'amount': 185000, 'counterparty_name': 'دافع (DEMO)',
         'attrs': {'product': 'SME', 'contract_number': 'FIN-DEMO-13', 'disbursement_date': -24, 'payment_method': 'CASH',
                   'payer_is_borrower': 'N', 'payer_name': 'دافع (DEMO)', 'relationship': 'NONE'}},
        # F02: consumer client in default pays a lot; cash instalments from different people
        {'customer': 'F02', 'days_ago': 20, 'type': 'INSTALMENT_PAYMENT', 'amount': 6000,
         'attrs': {'product': 'CONSUMER', 'payment_method': 'CASH', 'payer_is_borrower': 'N', 'payer_name': 'فرد أ (DEMO)',
                   'relationship': 'OTHER_RELATIVE', 'client_in_default': 'Y'}},
        {'customer': 'F02', 'days_ago': 14, 'type': 'INSTALMENT_PAYMENT', 'amount': 6000,
         'attrs': {'product': 'CONSUMER', 'payment_method': 'CASH', 'payer_is_borrower': 'N', 'payer_name': 'فرد ب (DEMO)',
                   'relationship': 'OTHER_RELATIVE', 'client_in_default': 'Y'}},
        {'customer': 'F02', 'days_ago': 7, 'type': 'PARTIAL_PREPAYMENT', 'amount': 90000,
         'attrs': {'product': 'CONSUMER', 'payment_method': 'CASH', 'payer_is_borrower': 'N', 'payer_name': 'فرد ج (DEMO)',
                   'relationship': 'NONE', 'client_in_default': 'Y'}},
        # F03: factoring invoices, one far above the usual; guarantee from a bank abroad
        {'customer': 'F03', 'days_ago': 90, 'type': 'INVOICE_PURCHASE', 'amount': 40000, 'attrs': {'product': 'FACTORING', 'debtor_name': 'مدين أ (DEMO)'}},
        {'customer': 'F03', 'days_ago': 60, 'type': 'INVOICE_PURCHASE', 'amount': 45000, 'attrs': {'product': 'FACTORING', 'debtor_name': 'مدين أ (DEMO)'}},
        {'customer': 'F03', 'days_ago': 30, 'type': 'INVOICE_PURCHASE', 'amount': 38000, 'attrs': {'product': 'FACTORING', 'debtor_name': 'مدين ب (DEMO)'}},
        {'customer': 'F03', 'days_ago': 4, 'type': 'INVOICE_PURCHASE', 'amount': 260000,
         'attrs': {'product': 'FACTORING', 'debtor_name': 'مدين جديد (DEMO)', 'guarantee_bank_country': 'Cyprus'}},
        # F04: lease instalments paid from an account abroad; a normal instalment
        {'customer': 'F04', 'days_ago': 35, 'type': 'LEASE_PAYMENT', 'amount': 55000,
         'attrs': {'product': 'LEASING', 'payment_method': 'BANK_TRANSFER', 'payer_is_borrower': 'Y', 'payer_bank_country': 'Egypt'}},
        {'customer': 'F04', 'days_ago': 5, 'type': 'LEASE_PAYMENT', 'amount': 55000,
         'attrs': {'product': 'LEASING', 'payment_method': 'BANK_TRANSFER', 'payer_is_borrower': 'Y',
                   'payer_bank_country': 'Seychelles'}},
    ],
}

register_profile(Profile(
    code='finance', name_en='Non-bank finance', name_ar='التمويل غير المصرفي',
    description_en='Consumer, micro, SME, leasing, factoring and mortgage finance: disbursements, instalments, early '
                   'settlements, invoices, with payer, payment method, default status and collateral.',
    description_ar='التمويل الاستهلاكي ومتناهي الصغر والمشروعات والتأجير والتخصيم والتمويل العقاري: الصرف والأقساط والسداد '
                   'المعجل والفواتير، مع الدافع وطريقة السداد وحالة التعثر والضمانات.',
    tx_types=TX_TYPES, fields=FIELDS, examples=EXAMPLES, pack_code=PACK_CODE, demo=DEMO,
    rule_codes=tuple(R.SPECS)))


def install(db, user_id=None):
    return install_pack_rules(db, R.RULES, PACK_CODE,
                              'Added by the non-bank finance transaction-monitoring pack: set the values for this '
                              'company, backtest and approve before use',
                              user_id if user_id is not None else installer_id())


PACK = register_pack(Pack(
    code=PACK_CODE,
    name_en='Non-bank finance transaction-monitoring scenarios',
    name_ar='سيناريوهات مراقبة المعاملات للتمويل غير المصرفي',
    description_en=('Eight scenarios from the FRA red flags for consumer, SME, leasing, factoring and mortgage finance '
                    '(decision 161/2024, art. 12): early settlement, third-party payers, cash from many people, many '
                    'financings, payments from abroad, unusual invoices, defaulted clients paying large sums, third-party '
                    'collateral — and the finance upload template.'),
    description_ar=('تمن سيناريوهات من مؤشرات الهيئة للتمويل الاستهلاكي والمشروعات والتأجير والتخصيم والعقاري (قرار 161/2024 '
                    'م12): سداد معجل، دافع من طرف تالت، كاش من ناس كتير، تمويلات كتير، سداد من بره، فواتير غير معتادة، '
                    'عميل متعثر بيسدد مبالغ كبيرة، ضمان مملوك لطرف تالت — ومعاها قالب الرفع.'),
    version='1',
    install=install,
))
