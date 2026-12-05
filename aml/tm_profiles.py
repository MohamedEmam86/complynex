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
Sector profiles of transaction monitoring: what a transaction of a given activity looks like (its extra fields and
transaction types), so one engine can monitor custodians, brokers, insurers, finance companies, payment providers …

The core knows no sector. Content packs register a profile with ``register_profile(...)``; the upload screen then
offers that sector's template (its columns, with Arabic and English guidance), stores the extra columns in
transactions.attributes and the profile code in transactions.sector_profile, and accepts the sector's transaction
types. The pack's rules read those attributes (``attr(tx, key)``).
"""
from dataclasses import dataclass, field

TYPE_CHOICES = ('text', 'number', 'date', 'yesno', 'choice')


@dataclass
class Field:
    key: str
    label_en: str
    label_ar: str
    kind: str = 'text'                  # text | number | date | yesno | choice
    help_en: str = ''
    help_ar: str = ''
    choices: tuple = ()
    example: str = ''
    aliases: tuple = ()                 # other column headings accepted on upload


@dataclass
class Profile:
    code: str
    name_en: str
    name_ar: str
    description_en: str = ''
    description_ar: str = ''
    tx_types: dict = field(default_factory=dict)      # CODE -> (label_en, label_ar)
    fields: list = field(default_factory=list)       # [Field]
    examples: list = field(default_factory=list)     # template example rows: dicts of core + extra columns
    pack_code: str = ''
    # demonstration data (scripts/tm_sector_demo.py): {'customers': [{ref, name, type}],
    # 'transactions': [{customer, days_ago, type, amount, counterparty_name?, attrs: {...}}]}
    demo: dict = field(default_factory=dict)
    rule_codes: tuple = ()                           # the pack's scenario codes (demo, guide)


PROFILES = {}


def register_profile(profile):
    PROFILES[profile.code] = profile
    return profile


def profiles(enabled_only=True, db=None):
    """Profiles offered on this installation (those of enabled packs)."""
    try:
        from aml import tm_engine as E
        E.ensure_packs_loaded()
    except Exception:
        pass
    out = []
    for p in sorted(PROFILES.values(), key=lambda x: x.name_en):
        if enabled_only and p.pack_code:
            try:
                from regcontrols.packs import is_enabled
                if not is_enabled(p.pack_code, db):
                    continue
            except Exception:
                continue
        out.append(p)
    return out


def get(code):
    return PROFILES.get(code) if code else None


def _norm(h):
    return ''.join(ch for ch in str(h or '').strip().lower() if ch.isalnum())


def column_map(profile, headers):
    """{field key: heading in the file} for the profile's fields found among the file's headings
    (by key, English label, Arabic label or alias; case, spaces and punctuation ignored)."""
    if not profile:
        return {}
    by_norm = {_norm(h): h for h in headers}
    out = {}
    for f in profile.fields:
        for cand in (f.key, f.label_en, f.label_ar) + tuple(f.aliases):
            h = by_norm.get(_norm(cand))
            if h is not None:
                out[f.key] = h
                break
    return out


_YES = {'y', 'yes', 'true', '1', 'نعم', 'اه', 'أيوه', 'ايوه'}
_NO = {'n', 'no', 'false', '0', 'لا', 'لأ'}


def clean(f, value):
    """A cell as stored in attributes ('' / None -> None). Dates as ISO text, yes/no as 'Y'/'N'."""
    if value is None:
        return None
    s = str(value).strip()
    if s in ('', 'nan', 'NaT', 'None'):
        return None
    if f.kind == 'number':
        try:
            return float(s.replace(',', ''))
        except ValueError:
            return None
    if f.kind == 'yesno':
        low = s.lower()
        return 'Y' if low in _YES else ('N' if low in _NO else None)
    if f.kind == 'date':
        try:
            import pandas as pd
            return pd.to_datetime(s, dayfirst=not s[:4].isdigit()).strftime('%Y-%m-%d')
        except Exception:
            return None
    if f.kind == 'choice' and f.choices:
        up = s.upper().replace(' ', '_')
        return up if up in f.choices else s
    return s[:300]


def attributes(profile, row, cmap):
    out = {}
    for f in profile.fields if profile else ():
        h = cmap.get(f.key)
        if h is None:
            continue
        v = clean(f, row.get(h))
        if v is not None:
            out[f.key] = v
    return out


def install_pack_rules(db, rules, pack_code, reason, user_id=None):
    """Idempotent install of a pack's rules: each rule code once, as a PENDING version (four eyes: someone other
    than the proposer approves it before it monitors anything)."""
    import json
    added = 0
    for r in rules:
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
             r['severity'], json.dumps(r.get('parameters') or {}), r.get('reference'), pack_code, reason, user_id))
        added += 1
    db.commit()
    return {'rules_added': added, 'rules_in_pack': len(rules)}


def installer_id():
    """The signed-in user enabling a pack (proposer of its rules). None outside a request."""
    try:
        from flask_login import current_user
        if current_user and current_user.is_authenticated:
            return int(current_user.id)
    except Exception:
        pass
    return None


# ------------------------------------------------------------------ helpers for pack rules
def attr(tx, key, default=None):
    a = tx.get('attributes')
    if isinstance(a, str):
        import json
        try:
            a = json.loads(a or '{}')
        except ValueError:
            a = {}
        tx['attributes'] = a
    if not isinstance(a, dict):
        return default
    v = a.get(key)
    return default if v in (None, '') else v


def attr_date(tx, key):
    from datetime import datetime
    v = attr(tx, key)
    if not v:
        return None
    try:
        return datetime.strptime(str(v)[:10], '%Y-%m-%d')
    except ValueError:
        return None


def is_yes(tx, key):
    return str(attr(tx, key, '')).upper() == 'Y'


def is_no(tx, key):
    return str(attr(tx, key, '')).upper() == 'N'


def template_xlsx(profile):
    """The sector's upload template: sheet 1 = columns + example rows; sheet 2 = a bilingual guide."""
    import io

    from openpyxl import Workbook
    from openpyxl.styles import Alignment, Font, PatternFill
    from openpyxl.utils import get_column_letter
    core = [('customer_reference', 'Customer reference', 'كود العميل', 'CUST-001'),
            ('customer_name', 'Customer name', 'اسم العميل', ''),
            ('transaction_date', 'Transaction date', 'تاريخ العملية', '2026-12-01 10:00'),
            ('transaction_type', 'Transaction type', 'نوع العملية', ''),
            ('amount', 'Amount', 'المبلغ', '100000'),
            ('currency', 'Currency', 'العملة', 'EGP'),
            ('counterparty_name', 'Counterparty name', 'اسم الطرف الآخر', ''),
            ('counterparty_account', 'Counterparty account', 'حساب الطرف الآخر', ''),
            ('counterparty_country', 'Counterparty country', 'دولة الطرف الآخر', 'Egypt'),
            ('purpose_of_transaction', 'Purpose', 'الغرض', '')]
    cols = core + [(f.key, f.label_en, f.label_ar, f.example) for f in profile.fields]
    wb = Workbook()
    ws = wb.active
    ws.title = 'transactions'
    head = PatternFill('solid', fgColor='0B2540')
    for i, (k, *_r) in enumerate(cols, 1):
        c = ws.cell(row=1, column=i, value=k)
        c.font, c.fill = Font(bold=True, color='FFFFFF'), head
        ws.column_dimensions[get_column_letter(i)].width = max(14, len(k) + 4)
    for r, ex in enumerate(profile.examples or [], 2):
        for i, (k, *_r) in enumerate(cols, 1):
            ws.cell(row=r, column=i, value=ex.get(k, ''))
    ws.freeze_panes = 'A2'
    g = wb.create_sheet('guide')
    g.sheet_view.rightToLeft = False
    hdr = ('column', 'English', 'العربية', 'format / values', 'شرح')
    for i, h in enumerate(hdr, 1):
        c = g.cell(row=1, column=i, value=h)
        c.font, c.fill = Font(bold=True, color='FFFFFF'), head
    types = ', '.join(profile.tx_types) if profile.tx_types else ''
    rows = [(k, en, ar, (types if k == 'transaction_type' else ''), '') for k, en, ar, _e in core]
    for f in profile.fields:
        fmt = {'yesno': 'Y / N', 'date': 'YYYY-MM-DD', 'number': '0.00',
               'choice': ', '.join(f.choices)}.get(f.kind, 'text')
        rows.append((f.key, f.label_en + (' — ' + f.help_en if f.help_en else ''), f.label_ar, fmt, f.help_ar))
    for r, row in enumerate(rows, 2):
        for i, v in enumerate(row, 1):
            g.cell(row=r, column=i, value=v).alignment = Alignment(wrap_text=True, vertical='top')
    for i, w in enumerate((26, 48, 34, 30, 48), 1):
        g.column_dimensions[get_column_letter(i)].width = w
    if profile.tx_types:
        r0 = len(rows) + 3
        g.cell(row=r0, column=1, value='transaction_type').font = Font(bold=True)
        for j, (code, (en, ar)) in enumerate(profile.tx_types.items(), 1):
            g.cell(row=r0 + j, column=1, value=code)
            g.cell(row=r0 + j, column=2, value=en)
            g.cell(row=r0 + j, column=3, value=ar)
    buf = io.BytesIO()
    wb.save(buf)
    return buf.getvalue()
