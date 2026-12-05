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
Insurance transaction-monitoring pack — scenarios, transaction types and extra fields for insurers (life, savings and
investment-linked policies first). Optional: the core knows nothing about it. Enabling it adds its rules as PENDING
versions and offers the "Insurance" upload template (extra columns go to transactions.attributes).
"""
from aml.tm_profiles import Field, Profile, install_pack_rules, installer_id, register_profile
from regcontrols.api import Pack, register_pack

from . import rules as R

PACK_CODE = 'insurance_tm'

TX_TYPES = {
    'PREMIUM_PAYMENT': ('Premium payment', 'سداد قسط'),
    'TOP_UP': ('Top-up / increase of the policy value', 'زيادة قيمة الوثيقة'),
    'SURRENDER': ('Surrender (full)', 'استرداد كلي'),
    'PARTIAL_WITHDRAWAL': ('Partial withdrawal', 'استرداد جزئي'),
    'CANCELLATION': ('Cancellation', 'إلغاء الوثيقة'),
    'FREE_LOOK_CANCELLATION': ('Cancellation in the cooling-off period', 'إلغاء في فترة المراجعة'),
    'PREMIUM_REFUND': ('Premium refund', 'رد قسط'),
    'POLICY_LOAN': ('Loan against the policy', 'قرض بضمان الوثيقة'),
    'BENEFICIARY_CHANGE': ('Change of beneficiary', 'تغيير المستفيد'),
    'CLAIM_PAYOUT': ('Claim paid', 'صرف تعويض'),
    'MATURITY_PAYOUT': ('Maturity paid', 'صرف عند الاستحقاق'),
}
RELATIONS = ('SELF', 'SPOUSE', 'PARENT', 'CHILD', 'SIBLING', 'GRANDPARENT', 'GRANDCHILD', 'OTHER_RELATIVE', 'NONE')

FIELDS = [
    Field('policy_number', 'Policy number', 'رقم الوثيقة', 'text', example='POL-0001'),
    Field('product', 'Product', 'المنتج', 'choice', choices=('LIFE', 'SAVINGS', 'INVESTMENT_LINKED', 'MEDICAL', 'MOTOR',
                                                             'PROPERTY', 'OTHER'), example='SAVINGS'),
    Field('policy_start_date', 'Policy start date', 'تاريخ بداية الوثيقة', 'date', example='2026-06-01'),
    Field('single_premium', 'Single-premium policy?', 'وثيقة بقسط وحيد؟', 'yesno', example='N'),
    Field('sum_assured', 'Sum assured', 'مبلغ التأمين', 'number', example='500000'),
    Field('payer_is_policyholder', 'Premium paid by the policyholder?', 'القسط مدفوع من حامل الوثيقة؟', 'yesno',
          example='Y'),
    Field('payer_name', 'Premium payer name', 'اسم دافع القسط', 'text'),
    Field('payer_country', 'Country the premium came from', 'الدولة اللي جه منها القسط', 'text', example='Egypt'),
    Field('payee_is_policyholder', 'Payout to the policyholder?', 'الصرف لحامل الوثيقة؟', 'yesno', example='Y'),
    Field('payee_name', 'Payout receiver name', 'اسم مستلم الصرف', 'text'),
    Field('payee_country', 'Country the payout goes to', 'الدولة اللي رايح لها الصرف', 'text', example='Egypt'),
    Field('relationship', 'Relationship to the client (payer / new beneficiary)', 'الصلة بالعميل (الدافع / المستفيد الجديد)',
          'choice', choices=RELATIONS, example='SELF'),
    Field('new_beneficiary', 'New beneficiary (beneficiary change)', 'المستفيد الجديد (عند التغيير)', 'text'),
    Field('penalty_amount', 'Penalty / surrender charge accepted', 'غرامة / رسوم الاسترداد المقبولة', 'number'),
    Field('loan_pct_of_value', 'Policy loan as % of the policy value', 'القرض كنسبة من قيمة الوثيقة', 'number'),
]

EXAMPLES = [
    {'customer_reference': 'INS-3001', 'customer_name': 'Client A', 'transaction_date': '2026-12-01 09:30',
     'transaction_type': 'PREMIUM_PAYMENT', 'amount': 12000, 'currency': 'EGP', 'policy_number': 'POL-0001',
     'product': 'SAVINGS', 'policy_start_date': '2026-06-01', 'single_premium': 'N', 'payer_is_policyholder': 'Y',
     'payer_country': 'Egypt'},
    {'customer_reference': 'INS-3002', 'customer_name': 'Client B', 'transaction_date': '2026-12-02 12:00',
     'transaction_type': 'SURRENDER', 'amount': 380000, 'currency': 'EGP', 'policy_number': 'POL-0002',
     'product': 'INVESTMENT_LINKED', 'policy_start_date': '2026-10-15', 'penalty_amount': 40000,
     'payee_is_policyholder': 'Y', 'payee_country': 'Egypt'},
]

DEMO = {
    'customers': [
        {'ref': 'I01', 'name': 'عميل تأمين تجريبي ١ — وليد (DEMO)', 'type': 'INDIVIDUAL'},
        {'ref': 'I02', 'name': 'عميل تأمين تجريبي ٢ — رانيا (DEMO)', 'type': 'INDIVIDUAL'},
        {'ref': 'I03', 'name': 'عميل تأمين تجريبي ٣ — طارق (DEMO)', 'type': 'INDIVIDUAL'},
        {'ref': 'I04', 'name': 'شركة الريادة للمقاولات — تجريبي (DEMO)', 'type': 'CORPORATE'},
    ],
    'transactions': [
        # I01: large single premium from abroad, max loan soon after, then early surrender with a penalty
        {'customer': 'I01', 'days_ago': 70, 'type': 'PREMIUM_PAYMENT', 'amount': 1200000,
         'attrs': {'policy_number': 'POL-DEMO-01', 'product': 'INVESTMENT_LINKED', 'policy_start_date': 0,
                   'single_premium': 'Y', 'payer_is_policyholder': 'Y', 'payer_country': 'United Arab Emirates'}},
        {'customer': 'I01', 'days_ago': 40, 'type': 'POLICY_LOAN', 'amount': 1000000,
         'attrs': {'policy_number': 'POL-DEMO-01', 'policy_start_date': -30, 'loan_pct_of_value': 85}},
        {'customer': 'I01', 'days_ago': 10, 'type': 'SURRENDER', 'amount': 150000,
         'attrs': {'policy_number': 'POL-DEMO-01', 'policy_start_date': -60, 'penalty_amount': 50000,
                   'payee_is_policyholder': 'Y', 'payee_country': 'Egypt'}},
        # I02: beneficiary changed to an unrelated person, then a refund paid to someone else
        {'customer': 'I02', 'days_ago': 50, 'type': 'PREMIUM_PAYMENT', 'amount': 60000,
         'attrs': {'policy_number': 'POL-DEMO-02', 'product': 'LIFE', 'policy_start_date': 0, 'payer_is_policyholder': 'Y'}},
        {'customer': 'I02', 'days_ago': 20, 'type': 'BENEFICIARY_CHANGE', 'amount': 0,
         'attrs': {'policy_number': 'POL-DEMO-02', 'policy_start_date': -30, 'new_beneficiary': 'شخص (DEMO)',
                   'relationship': 'NONE'}},
        {'customer': 'I02', 'days_ago': 5, 'type': 'PREMIUM_REFUND', 'amount': 55000,
         'attrs': {'policy_number': 'POL-DEMO-02', 'payee_is_policyholder': 'N', 'payee_name': 'شخص (DEMO)',
                   'payee_country': 'Egypt'}},
        # I03: premium paid by an unrelated third party; several new policies in weeks
        {'customer': 'I03', 'days_ago': 45, 'type': 'PREMIUM_PAYMENT', 'amount': 40000,
         'attrs': {'policy_number': 'POL-DEMO-31', 'policy_start_date': 0, 'payer_is_policyholder': 'Y'}},
        {'customer': 'I03', 'days_ago': 30, 'type': 'PREMIUM_PAYMENT', 'amount': 45000,
         'attrs': {'policy_number': 'POL-DEMO-32', 'policy_start_date': 0, 'payer_is_policyholder': 'Y'}},
        {'customer': 'I03', 'days_ago': 15, 'type': 'PREMIUM_PAYMENT', 'amount': 50000, 'counterparty_name': 'دافع (DEMO)',
         'attrs': {'policy_number': 'POL-DEMO-33', 'policy_start_date': 0, 'payer_is_policyholder': 'N',
                   'payer_name': 'دافع (DEMO)', 'relationship': 'NONE'}},
        # I04: a normal corporate premium
        {'customer': 'I04', 'days_ago': 25, 'type': 'PREMIUM_PAYMENT', 'amount': 85000,
         'attrs': {'policy_number': 'POL-DEMO-41', 'product': 'PROPERTY', 'policy_start_date': -200,
                   'payer_is_policyholder': 'Y', 'payer_country': 'Egypt'}},
    ],
}

register_profile(Profile(
    code='insurance', name_en='Insurance', name_ar='التأمين',
    description_en='Policies and their money flows: premiums, top-ups, surrenders, cancellations, refunds, policy '
                   'loans and beneficiary changes, with payer / payee and country.',
    description_ar='الوثائق وحركة فلوسها: الأقساط والزيادات والاسترداد والإلغاء ورد الأقساط والقروض بضمان الوثيقة وتغيير '
                   'المستفيد، مع الدافع والمستلم والدولة.',
    tx_types=TX_TYPES, fields=FIELDS, examples=EXAMPLES, pack_code=PACK_CODE, demo=DEMO,
    rule_codes=tuple(R.SPECS)))


def install(db, user_id=None):
    return install_pack_rules(db, R.RULES, PACK_CODE,
                              'Added by the insurance transaction-monitoring pack: set the values for this company, '
                              'backtest and approve before use', user_id if user_id is not None else installer_id())


PACK = register_pack(Pack(
    code=PACK_CODE,
    name_en='Insurance transaction-monitoring scenarios',
    name_ar='سيناريوهات مراقبة المعاملات لشركات التأمين',
    description_en=('Eight insurance scenarios from the FRA insurance red flags (decision 161/2024, art. 12): large '
                    'single premiums, early surrender, unrelated beneficiaries, maximum policy loans, money from or to '
                    'abroad, third-party payers, many policies, payouts to others — and the insurance upload template.'),
    description_ar=('تمن سيناريوهات للتأمين من مؤشرات الهيئة لقطاع التأمين (قرار 161/2024 م12): قسط وحيد كبير، استرداد '
                    'مبكر، مستفيد مالوش صلة، قرض بأقصى قيمة، فلوس من أو للخارج، دافع من طرف تالت، وثائق كتير، صرف لحد '
                    'تاني — ومعاها قالب الرفع.'),
    version='1',
    install=install,
))
