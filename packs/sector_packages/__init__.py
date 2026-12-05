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
Sector access packages — ready-made user packages for the Egyptian non-bank financial sector (custodians,
brokers, insurers, finance companies, payment service providers) and a screening-only officer.

Optional: the core (access/packages.py) knows nothing about it. While the pack is enabled, its templates are copied
once into Admin > Access packages, where the administrator edits, renames or deletes them like any other package.
Feature keys are patterns: a module this installation does not have is simply left out.
"""
from access.packages import register_preset
from regcontrols.api import Pack, register_pack

PACK_CODE = 'sector_packages'

_COMMON = ['general.notifications', 'general.search', 'general.guides', 'general.attachments', 'general.support']
_SCREEN = ['screening.name.*', 'screening.internal.view', 'screening.ongoing.*', 'screening.lists.view']
_AML = ['aml.*', 'cases.view', 'amlkyc.*', 'reporting.view']

PRESETS = [
    ('sector_custody', 'Custodian (securities custody)', 'أمين حفظ',
     'Sanctions & PEP screening, re-screening on list updates, customers / beneficial owners, transaction '
     'monitoring with the custody scenarios, freeze log, escalations, STR and regulatory reports.',
     _SCREEN + _AML + _COMMON),
    ('sector_brokerage', 'Securities brokerage', 'شركة سمسرة في الأوراق المالية',
     'Screening, customers / beneficial owners, transaction monitoring with the brokerage scenarios, escalations, '
     'STR and regulatory reports.',
     _SCREEN + _AML + _COMMON),
    ('sector_insurance', 'Insurance company', 'شركة تأمين',
     'Screening, customers / beneficial owners, transaction monitoring with the insurance scenarios, consumer '
     'complaints, STR and regulatory reports.',
     _SCREEN + _AML + ['consumer.*'] + _COMMON),
    ('sector_finance', 'Non-bank finance (consumer, micro, SME, leasing, factoring)',
     'تمويل غير مصرفي (استهلاكي، متناهي الصغر، مشروعات، تأجير، تخصيم)',
     'Screening, customers / beneficial owners, transaction monitoring with the finance scenarios, consumer '
     'complaints, lending conduct (when installed), STR and regulatory reports.',
     _SCREEN + _AML + ['consumer.*', 'lending.*'] + _COMMON),
    ('sector_psp', 'Payment service provider', 'مقدم خدمات دفع',
     'Screening, merchant KYC / KYB, transaction monitoring with the payment scenarios, escalations, STR and reports.',
     _SCREEN + _AML + ['merchant_kyc.*'] + _COMMON),
    ('sector_screening_officer', 'Screening officer (screening only)', 'مسؤول فحص (فحص فقط)',
     'Name screening, bulk screening and decisions on hits — nothing else.',
     ['screening.name.*', 'screening.ongoing.view'] + _COMMON),
]

for _code, _en, _ar, _desc, _feats in PRESETS:
    register_preset(_code, _en, _ar, _desc, _feats, mode='cms', cms_level='edit', pack_code=PACK_CODE)


def install(db, user_id=None):
    """Copies the templates into Admin > Access packages (never overwrites an edited package)."""
    from access.packages import install_presets
    return {'packages_added': install_presets(db, actor_id=user_id, pack_code=PACK_CODE)}


PACK = register_pack(Pack(
    code=PACK_CODE,
    name_en='Sector user packages',
    name_ar='باقات المستخدمين حسب القطاع',
    description_en=('Ready-made access packages for custodians, brokers, insurers, finance companies, payment '
                    'service providers and screening officers. Apply one when creating a user, then add extras.'),
    description_ar=('باقات صلاحيات جاهزة لأمناء الحفظ وشركات السمسرة والتأمين والتمويل ومقدمي خدمات الدفع ومسؤولي الفحص. '
                    'اختار الباقة وإنت بتعمل اليوزر، وبعدين ضيف أي خدمة زيادة.'),
    version='1',
    install=install,
))
