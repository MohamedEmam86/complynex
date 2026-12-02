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
Carbon — what was done in each stage of the file, where the report is now, and every file that left the system.

  * stage_doc(period, stage)  the content of "download what was done in this stage" (PDF and Excel share it):
                              a summary (required / done / missing), then sections of rows, every row saying who
                              did what and when;
  * timeline(period)          one list of everything that happened: workflow sign-offs, bills, help requests,
                              returns, reminders, regulator dates, offset purchases and retirements, exports;
  * record_export(...)        stores the exact bytes of a file that left the system with its SHA-256.

Labels are bilingual pairs (en, ar) so the same document renders in either language and in a bilingual Excel.
Times are shown in Cairo time and say so.
"""

import hashlib
import json
import os
from datetime import date, datetime, timedelta

from database.db import get_db

from . import accounting as A
from . import service as S
from . import simple as X

STAGES = X.STAGES          # collect, consultant, management, verifier, submit
STAGE_LABEL = {
    'collect': ('Collecting bills', 'جمع الفواتير'),
    'consultant': ('Consultant review', 'مراجعة الاستشاري'),
    'management': ('Management approval', 'موافقة الإدارة'),
    'verifier': ('Independent verifier', 'المُحقِّق المستقل'),
    'submit': ('Submission & offset', 'التقديم والتعويض'),
}
STATE_LABEL = {
    'done': ('Uploaded', 'اترفعت'), 'zero': ('Zero, documented', 'صفر موثّق'), 'no_evidence': ('Photo missing', 'الصورة ناقصة'),
    'missing': ('Missing', 'ناقصة'), 'help': ('With the consultant', 'عند الاستشاري'), 'returned': ('Returned to the branch', 'راجعة للفرع'),
    'not_applicable': ('No bill (confirmed)', 'مفيش فاتورة (متأكدة)'), 'out_of_boundary': ('Outside the boundary', 'خارج الحدود'),
}
BILL_STATUS = {'recorded': ('Recorded', 'متسجّلة'), 'needs_help': ('With the consultant', 'عند الاستشاري'),
               'returned': ('Returned to the branch', 'راجعة للفرع')}
EVENT_LABEL = {
    'bill_upload': ('Bill uploaded', 'فاتورة اترفعت'), 'bill_help': ('Help asked on a bill', 'طلب مساعدة في فاتورة'),
    'bill_resolved': ('Consultant entered the figure', 'الاستشاري حدّد الرقم'), 'bill_accepted': ('Consultant kept an unusual figure', 'الاستشاري ساب رقم غير معتاد'),
    'bill_returned': ('Bill returned to the branch', 'فاتورة رجعت للفرع'), 'bill_resubmitted': ('Branch answered a returned bill', 'الفرع رد على فاتورة راجعة'),
    'no_bill': ('No bill this month (confirmed)', 'مفيش فاتورة الشهر ده (متأكدة)'), 'reminder': ('Reminder sent', 'تذكير اتبعت'),
    'responsible_set': ('Responsible person set', 'تحديد المسؤول'), 'person_added': ('Person added', 'إضافة شخص'),
    'person_link': ('New sign-in link', 'رابط دخول جديد'), 'export': ('File exported', 'ملف اتصدّر'),
    'export_again': ('Approved file downloaded again (same copy)', 'الملف المعتمد اتنزّل تاني (نفس النسخة)'),
    'report_template': ('Report template saved', 'قالب التقرير اتحفظ'),
    'onboarding_help': ('The company asked the consultant on a first-time question', 'الشركة طلبت الاستشاري في سؤال من أسئلة البداية'),
    'onboarding_done': ('First-time questions answered', 'أسئلة البداية اتجاوبت'),
    'submit': ('Sent to the consultant for review', 'اتبعت للاستشاري للمراجعة'), 'review': ('Consultant review done', 'مراجعة الاستشاري خلصت'),
    'approve': ('Approved by management', 'الإدارة اعتمدت'), 'return': ('Returned for correction', 'رجع للتصحيح'),
    'unlock': ('Approval reopened', 'الاعتماد اتفتح تاني'), 'sent_to_verifier': ('Sent to the independent verifier', 'اتبعت للمُحقِّق المستقل'),
    'certified': ('Verified by the independent verifier', 'المُحقِّق المستقل أكّد التقرير'),
    'submitted': ('Submitted to the regulator', 'اتقدّم للجهة الرقابية'), 'offset_bought': ('Offset certificates bought', 'شهادات تعويض اتشرت'),
    'offset_retired': ('Offset certificates retired', 'شهادات تعويض اتلغت'),
}
EVENT_STAGE = {'bill_upload': 'collect', 'bill_help': 'collect', 'no_bill': 'collect', 'reminder': 'collect', 'responsible_set': 'collect',
               'bill_resolved': 'consultant', 'bill_accepted': 'consultant', 'bill_returned': 'consultant', 'bill_resubmitted': 'collect',
               'submit': 'consultant', 'review': 'consultant', 'return': 'consultant', 'approve': 'management', 'unlock': 'management',
               'sent_to_verifier': 'verifier', 'certified': 'verifier', 'submitted': 'submit', 'offset_bought': 'submit',
               'offset_retired': 'submit', 'export': None}
WF_LABEL = {'preparing': ('Preparing', 'قيد الإعداد'), 'in_review': ('With the consultant for review', 'عند الاستشاري للمراجعة'),
            'reviewed': ('Reviewed, awaiting approval', 'اتراجع ومستني الاعتماد'), 'approved': ('Approved', 'معتمد')}
FRA_LABEL = {'Draft': ('Draft', 'مسودة'), 'Internal Review': ('Internal review', 'مراجعة داخلية'),
             'Sent to Verifier': ('With the verifier', 'عند المُحقِّق'), 'Certified': ('Verified', 'المُحقِّق أكّده'),
             'Submitted': ('Submitted', 'اتقدّم')}
CAIRO = 'Africa/Cairo'


# --------------------------------------------------------------------------- pure helpers
def cairo(dt):
    """A server timestamp or date in Cairo time; dates stay dates. The carbon tables store naive server-local time
    (DEFAULT now() and datetime.now(), both in the server's zone), so a naive value is read as server-local."""
    if dt is None or (isinstance(dt, date) and not isinstance(dt, datetime)):
        return dt
    from zoneinfo import ZoneInfo
    return dt.astimezone(ZoneInfo(CAIRO)).replace(tzinfo=None)


def css_string(v):
    """Text placed inside a CSS string ("...") of the PDF's @page header/footer: escape backslash and quotes, drop
    line breaks and angle brackets (the text sits in raw <style>, so HTML escaping would print as &amp;)."""
    from markupsafe import Markup
    v = str(v or '')
    for ch in '\r\n<>':
        v = v.replace(ch, ' ')
    return Markup(v.replace('\\', '\\5c ').replace('"', '\\22 '))


def fmt_time(dt):
    v = cairo(dt)
    if v is None:
        return ''
    return v.strftime('%Y-%m-%d %H:%M') if isinstance(v, datetime) else v.strftime('%Y-%m-%d')


def inventory_hash(entries):
    """SHA-256 of the figures of a period (id, source, site, month, quantity, unit, tCO2e), independent of order:
    the fingerprint of the approved version."""
    rows = sorted((int(e['id']), e.get('factor_code') or e.get('f_code') or '', str(e.get('site_id') or ''),
                   str(e.get('activity_month') or ''), f"{float(e.get('quantity') or 0):.6f}", e.get('unit') or '',
                   f"{float(e.get('tco2e') or 0):.6f}", e.get('data_status') or 'measured') for e in entries)
    return hashlib.sha256(json.dumps(rows, ensure_ascii=False).encode('utf-8')).hexdigest()


def section(title, columns, rows, numeric=()):
    """title: (en, ar); columns: [(en, ar)]; numeric: indexes of number columns."""
    return {'title': title, 'columns': columns, 'rows': [list(r) for r in rows], 'numeric': tuple(numeric)}


def merge_timeline(items):
    """Newest first; items: dicts with 'at' (datetime or date)."""
    def key(i):
        a = i.get('at')
        if isinstance(a, datetime):
            return a
        if isinstance(a, date):
            return datetime(a.year, a.month, a.day, 23, 59, 59)
        return datetime.min
    return sorted(items, key=lambda i: (key(i), i.get('seq', 0)), reverse=True)


def offset_deadline(submitted_on, days):
    if not submitted_on or days in (None, ''):
        return None
    return submitted_on + timedelta(days=int(days))


# --------------------------------------------------------------------------- database
def _rows(db, sql, args=()):
    return [dict(r) for r in db.execute(sql, args).fetchall()]


def _names(db, ids):
    ids = [i for i in set(ids) if i]
    if not ids:
        return {}
    return {r['id']: r['name'] for r in _rows(db, """SELECT id, COALESCE(NULLIF(trim(COALESCE(first_name, '') || ' ' ||
                                                     COALESCE(last_name, '')), ''), email) AS name FROM users WHERE id = ANY(%s)""", (ids,))}


def exports(period_id, db=None):
    db = db or get_db()
    try:
        return _rows(db, """SELECT x.*, COALESCE(NULLIF(trim(COALESCE(u.first_name, '') || ' ' || COALESCE(u.last_name, '')), ''), u.email)
                            AS user_name FROM carbon_exports x LEFT JOIN users u ON u.id = x.exported_by
                            WHERE x.reporting_period_id = %s ORDER BY x.exported_at DESC, x.id DESC""", (period_id,))
    except Exception:
        db.rollback()
        return []


def obligation(period_id, db):
    try:
        ob = db.execute("SELECT * FROM carbon_offset_obligations WHERE reporting_period_id = %s ORDER BY id DESC LIMIT 1",
                        (period_id,)).fetchone()
        ob = dict(ob) if ob else None
        buys = _rows(db, "SELECT * FROM carbon_offset_purchases WHERE obligation_id = %s ORDER BY purchase_date, id",
                     (ob['id'],)) if ob else []
        return ob, buys
    except Exception:
        db.rollback()
        return None, []


def timeline(period_id, db=None):
    db = db or get_db()
    p = S.period(period_id, db)
    items, seq = [], 0
    for e in S.workflow_events(period_id, db):
        seq += 1
        items.append({'at': e['at'], 'kind': e['action'], 'who': e.get('user_name'), 'note': e.get('note'), 'seq': seq})
    for e in X.events(period_id, db):
        seq += 1
        d = e.get('details') or {}
        if isinstance(d, str):
            try:
                d = json.loads(d)
            except ValueError:
                d = {}
        items.append({'at': e['at'], 'kind': e['kind'], 'who': e.get('user_name'), 'site': e.get('site_name'),
                      'note': e.get('note'), 'details': d, 'bill_id': e.get('bill_id'), 'seq': seq})
    for k, col in (('sent_to_verifier', 'sent_to_verifier_at'), ('certified', 'certified_at'), ('submitted', 'submitted_to_fra_at')):
        if p and p.get(col):
            note = p.get('verifier_name') if k != 'submitted' else p.get('fra_receipt_ref')
            items.append({'at': p[col], 'kind': k, 'who': None, 'note': note, 'seq': 0})
    _ob, buys = obligation(period_id, db)
    for b in buys:
        if b.get('purchase_date'):
            items.append({'at': b['purchase_date'], 'kind': 'offset_bought', 'note': f"{b.get('project_name') or ''} · {float(b.get('quantity_tco2e') or 0):g} tCO2e", 'seq': 0})
        if b.get('retired_on'):
            items.append({'at': b['retired_on'], 'kind': 'offset_retired', 'note': b.get('serial_numbers') or b.get('retirement_ref'), 'seq': 0})
    for i in items:
        i['stage'] = EVENT_STAGE.get(i['kind'])
        i['label'] = EVENT_LABEL.get(i['kind'], (i['kind'], i['kind']))
    return merge_timeline(items)


def where_now(period_id, db=None):
    """Current stage, what is needed to move on, and the next dates."""
    db = db or get_db()
    p = S.period(period_id, db)
    wf = S.workflow(period_id, db)
    st = X.stage(wf.get('status'), p.get('fra_status'))
    sites = X.sites_for(None, True, db)
    ov = X.overview(period_id, sites, db)
    pr = ov['progress']
    need = []
    if st == 1:
        if pr['missing']:
            need.append(('%d bills still to collect' % pr['missing'], 'فاضل %d فاتورة تتجمع' % pr['missing']))
        if ov['help']:
            need.append(('%d bills wait for the consultant' % len(ov['help']), '%d فاتورة مستنية الاستشاري' % len(ov['help'])))
        if ov['returned']:
            need.append(('%d bills returned to the branches' % len(ov['returned']), '%d فاتورة راجعة للفروع' % len(ov['returned'])))
        if not need:
            need.append(('Send the file to the consultant for review', 'ابعت الملف للاستشاري يراجعه'))
    elif st == 2:
        need.append(('The consultant reviews the figures', 'الاستشاري بيراجع الأرقام'))
    elif st == 3:
        need.append(('The responsible manager approves', 'المدير المسؤول يعتمد'))
    elif st == 4:
        need.append(('The independent verifier checks and certifies', 'المُحقِّق المستقل يراجع ويأكّد'))
    else:
        need.append(('Buy and retire the offset certificates', 'شراء شهادات التعويض وإلغاؤها'))
    dates = []
    first = S.param('carbon.first_report_deadline', None)
    if first and not p.get('submitted_to_fra_at'):
        dates.append((('Submission to the regulator', 'التقديم للجهة الرقابية'), str(first)))
    ob, _ = obligation(period_id, db)
    off = offset_deadline(p.get('submitted_to_fra_at'), S.param('carbon.offset_deadline_days', None))
    if ob and ob.get('deadline_date'):
        off = ob['deadline_date']
    if off:
        dates.append((('Offset purchase deadline', 'آخر موعد لشراء التعويض'), str(off)))
    return {'stage': st, 'stage_key': STAGES[st - 1], 'need': need, 'dates': dates, 'progress': pr, 'workflow': wf,
            'period': p, 'overview': ov}


def stage_doc(period_id, stage, db=None):
    """Everything about one stage: {'period', 'stage', 'label', 'status', 'summary': [(label, value)], 'sections'}."""
    if stage not in STAGES:
        raise S.CarbonError(S.N_('unknown stage'))
    db = db or get_db()
    p = S.period(period_id, db)
    wf = S.workflow(period_id, db)
    now = where_now(period_id, db)
    ents = S.entries(period_id, db)
    byid = {e['id']: e for e in ents}
    names = _names(db, [e.get('created_by') for e in ents] + [e.get('reviewed_by') for e in ents]
                   + [wf.get(k) for k in ('prepared_by', 'reviewed_by', 'approved_by')])
    tl = timeline(period_id, db)
    summary, sections = [], []

    def tl_section(keys, title=(('What happened', 'اللي حصل'))):
        rows = [(fmt_time(i['at']), i.get('who') or '', tuple(i['label']), i.get('site') or '',
                 i.get('note') or '') for i in tl if i['kind'] in keys]
        return section(title, [('When (Cairo time)', 'إمتى (توقيت القاهرة)'), ('Who', 'مين'), ('What', 'إيه'),
                               ('Branch', 'الفرع'), ('Note', 'ملاحظة')], rows)

    if stage == 'collect':
        ov = now['overview']
        pr = ov['progress']
        summary = [(('Bills required', 'الفواتير المطلوبة'), pr['total']), (('Collected', 'اتجمعت'), pr['done']),
                   (('Missing', 'ناقصة'), pr['missing']), (('With the consultant', 'عند الاستشاري'), len(ov['help'])),
                   (('Returned to branches', 'راجعة للفروع'), len(ov['returned']))]
        rows = []
        need_ev = [e['id'] for e in ents if not e.get('evidence_path')]
        with_photo = {r['record_id'] for r in _rows(db, """SELECT DISTINCT record_id FROM generic_attachments WHERE module = 'carbon'
                      AND record_type = 'carbon_entry' AND record_id = ANY(%s) AND COALESCE(is_deleted, 0) = 0""", (need_ev,))} if need_ev else set()

        def has_ev(e):
            return (not A.needs_evidence(e)) or bool(e.get('evidence_path')) or e['id'] in with_photo

        for s, g in ov['grids']:
            for r in g['rows']:
                for c in r['cells']:
                    es = [byid[i] for i in c.get('entry_ids') or [] if i in byid]
                    qty = round(sum(float(e.get('quantity_raw') or e.get('quantity') or 0) for e in es), 4) if es else None
                    tco2e = round(sum(float(e.get('tco2e') or 0) for e in es), 4) if es else None
                    who = ', '.join(sorted({names.get(e.get('created_by'), '') for e in es if e.get('created_by')}))
                    at = max((e['created_at'] for e in es if e.get('created_at')), default=None)
                    ev = (('yes', 'نعم') if es and all(has_ev(e) for e in es) else (('no', 'لا') if es else ''))
                    st = STATE_LABEL.get(c['state'], (c['state'], c['state']))
                    rows.append((s['name'], s.get('responsible_name') or '', r.get('activity') or r.get('kind') or '',
                                 c['month'].strftime('%Y-%m'), tuple(st), qty, es[0].get('unit_raw') or es[0].get('unit') if es else '',
                                 tco2e, ev, who, fmt_time(at)))
        sections.append(section(('Branches × months', 'الفروع × الشهور'),
                                [('Branch', 'الفرع'), ('Responsible', 'المسؤول'), ('Source', 'المصدر'), ('Month', 'الشهر'),
                                 ('Status', 'الحالة'), ('Quantity on the bill', 'الكمية في الفاتورة'), ('Unit', 'الوحدة'),
                                 ('tCO2e', 'طن مكافئ ثاني أكسيد الكربون'), ('Photo of the bill', 'صورة الفاتورة'),
                                 ('Recorded by', 'سجّلها'), ('Recorded at (Cairo time)', 'وقت التسجيل (توقيت القاهرة)')],
                                rows, numeric=(5, 7)))
        bl = X.bills(period_id, db)
        sections.append(section(('Bills uploaded', 'الفواتير المرفوعة'),
                                [('Bill', 'الفاتورة'), ('Branch', 'الفرع'), ('Type', 'النوع'), ('From', 'من'), ('To', 'لحد'),
                                 ('Quantity', 'الكمية'), ('Status', 'الحالة'), ('Uploaded by', 'رفعها'), ('Uploaded at (Cairo time)', 'وقت الرفع (توقيت القاهرة)')],
                                [(f"#{b['id']}", b.get('site_name') or '', b['kind'], str(b.get('month_from') or ''), str(b.get('month_to') or ''),
                                  float(b['quantity']) if b.get('quantity') is not None else None,
                                  BILL_STATUS.get(b['status'], (b['status'], b['status'])), b.get('created_by_name') or '',
                                  fmt_time(b.get('created_at'))) for b in bl], numeric=(5,)))
        sections.append(tl_section(('bill_upload', 'bill_help', 'no_bill', 'reminder', 'responsible_set', 'bill_resubmitted')))
    elif stage == 'consultant':
        dq = S.data_quality(period_id, db)
        crit = sum(1 for i in dq['issues'] if i['severity'] == 'critical')
        summary = [(('Workflow status', 'حالة الملف'), WF_LABEL.get(wf.get('status') or 'preparing')),
                   (('Sent for review', 'اتبعت للمراجعة'), fmt_time(wf.get('prepared_at'))),
                   (('Reviewed by', 'راجعه'), names.get(wf.get('reviewed_by'), '')), (('Reviewed at', 'وقت المراجعة'), fmt_time(wf.get('reviewed_at'))),
                   (('Critical data-quality issues', 'مشاكل جودة حرجة'), crit), (('Warnings', 'تنبيهات'), len(dq['issues']) - crit)]
        changes = []
        for i in tl:
            if i['kind'] in ('bill_resolved', 'bill_resubmitted', 'bill_accepted', 'bill_returned'):
                d = i.get('details') or {}
                changes.append((fmt_time(i['at']), i.get('who') or '', tuple(i['label']), f"#{i.get('bill_id') or ''}",
                                i.get('site') or '', d.get('quantity'), d.get('reason') or '', i.get('note') or ''))
        sections.append(section(('Corrections and decisions', 'التعديلات والقرارات'),
                                [('When (Cairo time)', 'إمتى (توقيت القاهرة)'), ('Who', 'مين'), ('What', 'إيه'), ('Bill', 'الفاتورة'),
                                 ('Branch', 'الفرع'), ('New figure', 'الرقم الجديد'), ('Reason', 'السبب'), ('Note', 'ملاحظة')], changes, numeric=(5,)))
        sections.append(section(('Data-quality checks', 'فحوص جودة البيانات'), [('Severity', 'الدرجة'), ('Check', 'الفحص'), ('Detail', 'التفاصيل')],
                                [(i['severity'], i['code'], i['message']) for i in dq['issues']]))
        sections.append(tl_section(('submit', 'review', 'return')))
    elif stage == 'management':
        inv = S.inventory(period_id, db)
        summary = [(('Status', 'الحالة'), WF_LABEL.get(wf.get('status') or 'preparing')),
                   (('Approved by', 'اعتمده'), names.get(wf.get('approved_by'), '')), (('Approved at', 'وقت الاعتماد'), fmt_time(wf.get('approved_at'))),
                   (('Total tCO2e (location-based)', 'الإجمالي طن مكافئ ثاني أكسيد الكربون'), inv['totals']['total_location_based']),
                   (('Entries', 'عدد القيود'), len(inv['entries'])),
                   (('Fingerprint of the figures (SHA-256)', 'بصمة الأرقام (SHA-256)'), inventory_hash(inv['entries']))]
        sections.append(section(('Totals by scope', 'الإجمالي حسب النطاق'), [('Item', 'البند'), ('tCO2e', 'طن مكافئ ثاني أكسيد الكربون')],
                                [(('Scope 1', 'النطاق 1'), inv['totals']['scope1']), (('Scope 2 location-based', 'النطاق 2 (الموقع)'), inv['totals']['scope2_location']),
                                 (('Scope 2 market-based', 'النطاق 2 (السوق)'), inv['totals']['scope2_market']), (('Scope 3', 'النطاق 3'), inv['totals']['scope3']),
                                 (('Total', 'الإجمالي'), inv['totals']['total_location_based'])], numeric=(1,)))
        sections.append(tl_section(('approve', 'unlock')))
    elif stage == 'verifier':
        summary = [(('Verifier', 'المُحقِّق'), p.get('verifier_name') or ''), (('Contact', 'التواصل'), p.get('verifier_contact') or ''),
                   (('Sent to the verifier', 'اتبعت للمُحقِّق'), fmt_time(p.get('sent_to_verifier_at'))),
                   (('Certified on', 'تاريخ التأكيد'), fmt_time(p.get('certified_at'))), (('Regulator status', 'الحالة لدى الجهة الرقابية'), FRA_LABEL.get(p.get('fra_status') or 'Draft'))]
        sections.append(section(('Verification notes', 'ملاحظات التحقق'), [('Note', 'الملاحظة')],
                                [(p.get('verification_notes'),)] if p.get('verification_notes') else []))
        sections.append(section(('Files given to the verifier', 'الملفات اللي اتسلّمت للمُحقِّق'),
                                [('File', 'الملف'), ('Kind', 'النوع'), ('Exported by', 'صدّره'), ('At (Cairo time)', 'إمتى (توقيت القاهرة)'), ('SHA-256', 'SHA-256')],
                                [(x['filename'], x['kind'], x.get('user_name') or '', fmt_time(x['exported_at']), x['sha256'])
                                 for x in exports(period_id, db)]))
        sections.append(tl_section(('sent_to_verifier', 'certified')))
    else:   # submit
        ob, buys = obligation(period_id, db)
        dl = (ob or {}).get('deadline_date') or offset_deadline(p.get('submitted_to_fra_at'), S.param('carbon.offset_deadline_days', None))
        req = float(ob['required_tco2e']) if ob and ob.get('required_tco2e') is not None else None
        bought = round(sum(float(b.get('quantity_tco2e') or 0) for b in buys), 3)
        retired = round(sum(float(b.get('quantity_tco2e') or 0) for b in buys if b.get('retired_on')), 3)
        summary = [(('Submitted to the regulator', 'اتقدّم للجهة الرقابية'), fmt_time(p.get('submitted_to_fra_at'))),
                   (('Receipt reference', 'رقم الإيصال'), p.get('fra_receipt_ref') or ''), (('Offset required (tCO2e)', 'التعويض المطلوب'), req),
                   (('Bought', 'المشترى'), bought), (('Retired', 'الملغى'), retired),
                   (('Remaining', 'المتبقي'), round(req - retired, 3) if req is not None else None), (('Deadline', 'آخر موعد'), str(dl or ''))]
        sections.append(section(('Offset certificates', 'شهادات التعويض'),
                                [('Project', 'المشروع'), ('Registry ref.', 'مرجع السجل'), ('Serial numbers', 'الأرقام التسلسلية'), ('tCO2e', 'طن'),
                                 ('Bought on', 'تاريخ الشراء'), ('Retired on', 'تاريخ الإلغاء'), ('Retirement ref.', 'مرجع الإلغاء')],
                                [(b.get('project_name'), b.get('registry_reference'), b.get('serial_numbers'), float(b.get('quantity_tco2e') or 0),
                                  str(b.get('purchase_date') or ''), str(b.get('retired_on') or ''), b.get('retirement_ref')) for b in buys], numeric=(3,)))
        sections.append(tl_section(('submitted', 'offset_bought', 'offset_retired')))
    return {'period': p, 'stage': stage, 'label': STAGE_LABEL[stage], 'status': wf.get('status') or 'preparing',
            'fra_status': p.get('fra_status') or 'Draft', 'status_label': WF_LABEL.get(wf.get('status') or 'preparing'),
            'fra_label': FRA_LABEL.get(p.get('fra_status') or 'Draft'), 'now': now, 'summary': summary, 'sections': sections}


def timeline_doc(period_id, db=None):
    db = db or get_db()
    p = S.period(period_id, db)
    now = where_now(period_id, db)
    rows = [(fmt_time(i['at']), STAGE_LABEL[i['stage']] if i.get('stage') else '', i.get('who') or '',
             tuple(i['label']), i.get('site') or '', i.get('note') or '') for i in timeline(period_id, db)]
    st = now['workflow'].get('status') or 'preparing'
    return {'period': p, 'stage': 'timeline', 'label': ('Where the report is', 'التقرير وصل لفين'), 'status': st,
            'fra_status': p.get('fra_status') or 'Draft', 'now': now, 'status_label': WF_LABEL.get(st),
            'fra_label': FRA_LABEL.get(p.get('fra_status') or 'Draft'),
            'summary': [(('Current stage', 'المرحلة الحالية'), STAGE_LABEL[now['stage_key']])]
            + [(lbl, d) for lbl, d in now['dates']],
            'sections': [section(('Timeline', 'الخط الزمني'), [('When (Cairo time)', 'إمتى (توقيت القاهرة)'), ('Stage', 'المرحلة'), ('Who', 'مين'),
                                                                ('What', 'إيه'), ('Branch', 'الفرع'), ('Note', 'ملاحظة')], rows)]}


def next_version(period_id, kind, stage=None, db=None):
    """Lock the period's exports (until commit, so two quick clicks cannot take the same number) and give the next
    version of this kind of file."""
    db = db or get_db()
    db.execute("SELECT pg_advisory_xact_lock(%s, %s)", (7202, int(period_id)))
    return db.execute("SELECT COALESCE(max(version), 0) + 1 AS v FROM carbon_exports WHERE reporting_period_id = %s "
                      "AND kind = %s AND COALESCE(stage, '') = %s", (period_id, kind, stage or '')).fetchone()['v']


def stored_export(period_id, kind, key, db=None):
    """The last stored file of this kind with this content key (an approved report is served again, unchanged)."""
    db = db or get_db()
    try:
        r = db.execute("""SELECT * FROM carbon_exports WHERE reporting_period_id = %s AND kind = %s AND content_key = %s
                          ORDER BY id DESC LIMIT 1""", (period_id, kind, key)).fetchone()
        return dict(r) if r else None
    except Exception:
        db.rollback()
        return None


def export_dir(period_id):
    """(relative, absolute) folder of the stored copies of a period."""
    from flask import current_app
    rel_dir = os.path.join('uploads', 'carbon_exports', str(int(period_id)))
    full = os.path.join(current_app.root_path, rel_dir)
    os.makedirs(full, exist_ok=True)
    return rel_dir, full


def record_export(period_id, kind, stage, data, filename, user, status=None, db=None, template_id=None, content_key=None,
                  path=None):
    """Store the exact bytes that left the system and their SHA-256; log it on the timeline.
    data: the bytes, or None with path: a finished file in the export folder (moved into place, hashed by chunks).
    Returns (row id, sha256, version, stored relative path)."""
    from flask import current_app
    db = db or get_db()
    if data is None:
        h = hashlib.sha256()
        with open(path, 'rb') as fh:
            for chunk in iter(lambda: fh.read(1 << 20), b''):
                h.update(chunk)
        sha, size = h.hexdigest(), os.path.getsize(path)
    else:
        sha, size = hashlib.sha256(data).hexdigest(), len(data)
    version = next_version(period_id, kind, stage, db)
    rel_dir, _ = export_dir(period_id)
    safe = ''.join(ch for ch in filename if ch.isalnum() or ch in '._-')[:120] or 'export'
    rel = os.path.join(rel_dir, f"{sha[:12]}_{safe}").replace('\\', '/')
    full = os.path.join(current_app.root_path, rel)
    if data is None:
        os.replace(path, full)
    else:
        with open(full + '.part', 'wb') as fh:
            fh.write(data)
        os.replace(full + '.part', full)
    xid = db.execute("""INSERT INTO carbon_exports (reporting_period_id, kind, stage, version, sha256, size_bytes, status_at_export,
                        filename, storage_path, exported_by, template_id, content_key)
                        VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""",
                     (period_id, kind, stage, version, sha, size, status, safe, rel, user.id, template_id,
                      content_key)).fetchone()['id']
    db.commit()
    X.log(period_id, 'export', user.id, None, None, f"{safe} · v{version}", {'export_id': xid, 'sha256': sha, 'kind': kind}, db)
    return xid, sha, version, rel
