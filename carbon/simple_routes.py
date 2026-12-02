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
Carbon — simple pages for the company (coordinator and branch officers) and the consultant's review queue.
The logic lives in carbon/simple.py; every figure comes from the same entries as the consultant's pages.

Who sees what (access catalogue, access/catalog.py):
  carbon.simple.branch   a branch officer: his own sites only (carbon_sites.responsible_user_id) — upload bills,
                         confirm "no bill this month", answer a returned bill;
  carbon.simple.view /   the company coordinator: every site, progress, to-do, reminders, who is responsible;
  carbon.simple.manage
  carbon.* (manage)      the consultant: the full module and the "needs your review" queue.
"""

from flask import abort, flash, redirect, render_template, request, url_for
from flask_babel import gettext as _
from flask_login import current_user, login_required

from database.db import get_db
from utils.decorators import permission_required
from utils.file_serving import serve_uploaded_file

from . import assist as AS
from . import service as S
from . import simple as X
from .routes import carbon_bp as bp

MODULE = 'carbon'


def _msg(e):
    codes = {'photo_required': _('Take or choose a photo of the bill.'),
             'photo_type': _('The photo must be JPG, PNG or PDF.'),
             'photo_invalid': _('The file is not a valid photo or PDF.'),
             'photo_size': _('The photo is larger than 10 MB.')}
    m = str(e)
    if m in codes:
        return codes[m]
    return _(m) if '%' not in m else m


def _has(key):
    try:
        from access.gate import current_access
        a = current_access()
        return bool(a and a.has(key))
    except Exception:
        return False


def _see_all():
    """The coordinator, the consultant and administrators see every site; a branch officer his own."""
    return current_user.is_admin() or _has('carbon.simple.view') or _has('carbon.view')


def _consultant():
    return current_user.is_admin() or _has('carbon.manage')


def _period():
    pid = request.values.get('period', type=int)
    p = S.period(pid)
    if pid and not p:
        abort(404)
    if not p:
        abort(404)
    return p


def _site(site_id, see_all=None):
    see_all = _see_all() if see_all is None else see_all
    for s in X.sites_for(current_user, see_all):
        if s['id'] == site_id:
            return s
    abort(404)


def _bill_or_404(bill_id):
    b = X.bill(bill_id)
    if not b:
        abort(404)
    if not (_see_all() or b.get('responsible_user_id') == current_user.id):
        abort(404)
    return b


def _ctx(p, active):
    wf = S.workflow(p['id'])
    return {'p': p, 'active': active, 'see_all': _see_all(), 'is_consultant': _consultant(),
            'can_upload': current_user.is_admin() or _has('carbon.simple.branch') or _has('carbon.manage'),
            'stage': X.stage(wf.get('status'), p.get('fra_status')), 'stages': X.STAGES,
            'deadline': S.param('carbon.first_report_deadline', None)}


# ------------------------------------------------------------------ company
@bp.route('/simple')
@login_required
@permission_required(MODULE, 'view')
def simple():
    if not _see_all():
        return redirect(url_for('carbon.simple_my', **request.args))
    p = _period()
    if 'period' not in request.args:
        return redirect(url_for('carbon.simple', period=p['id']))
    sites = X.sites_for(current_user, True)
    ov = X.overview(p['id'], sites)
    from . import onboarding as O
    return render_template('carbon/simple/home.html', ov=ov, sites=sites, onboarded=O.answers()['done'], **_ctx(p, 'home'))


@bp.route('/simple/branches')
@login_required
@permission_required(MODULE, 'view')
def simple_branches():
    see_all = _see_all()
    p = _period()
    sites = X.sites_for(current_user, see_all)
    sid = request.args.get('site', type=int) or (sites[0]['id'] if sites else None)
    ov = X.overview(p['id'], sites)
    cur = next(((s, g) for s, g in ov['grids'] if s['id'] == sid), (None, None))
    users = X.assignable_users() if see_all and current_user.can_edit(MODULE) else []
    return render_template('carbon/simple/branches.html', ov=ov, sites=sites, site=cur[0], grid=cur[1], users=users,
                           **_ctx(p, 'branches'))


@bp.route('/simple/branches/<int:site_id>/remind', methods=['POST'])
@login_required
@permission_required(MODULE, 'edit')
def simple_remind(site_id):
    if not _see_all():
        abort(403)
    p = _period()
    try:
        X.remind(p['id'], _site(site_id, True), current_user)
        flash(_('Reminder sent.'), 'success')
    except S.CarbonError as e:
        flash(_msg(e), 'danger')
    return redirect(url_for('carbon.simple_branches', period=p['id'], site=site_id))


@bp.route('/simple/branches/<int:site_id>/responsible', methods=['POST'])
@login_required
@permission_required(MODULE, 'edit')
def simple_responsible(site_id):
    if not _see_all():
        abort(403)
    p = _period()
    _site(site_id, True)
    uid = request.form.get('user_id', type=int)
    if uid and uid not in {u['id'] for u in X.assignable_users()}:
        abort(400)
    X.set_responsible(site_id, uid, current_user, p['id'])
    flash(_('Saved.'), 'success')
    return redirect(url_for('carbon.simple_branches', period=p['id'], site=site_id))


@bp.route('/simple/people', methods=['GET', 'POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_people():
    """Who is responsible for which branches: pick a person, tick his branches (a few users for many branches)."""
    if not _see_all():
        abort(403)
    p = _period()
    can = current_user.can_edit(MODULE)
    users = X.assignable_users()
    ids = {u['id'] for u in users}
    if request.method == 'POST':
        if not can:
            abort(403)
        uid = request.form.get('user_id', type=int)
        if uid not in ids:
            abort(400)
        try:
            r = X.assign_sites(uid, request.form.getlist('site_id', type=int), current_user, p['id'],
                               shown=request.form.getlist('shown', type=int) if 'shown' in request.form else None)
            flash(_('Saved: %(n)s branches with this person.', n=r['total']), 'success')
        except S.CarbonError as e:
            flash(_msg(e), 'danger')
        return redirect(url_for('carbon.simple_people', period=p['id'], user=uid))
    return _people_page(p, request.args.get('user', type=int))


def _people_page(p, uid, link=None):
    """link: a one-time sign-in link just made for this person: shown on this response only (never stored)."""
    can = current_user.can_edit(MODULE)
    users = X.assignable_users()
    sites = X.sites_for(current_user, True)
    count = {}
    for s in sites:
        if s.get('responsible_user_id'):
            count[s['responsible_user_id']] = count.get(s['responsible_user_id'], 0) + 1
    cur = next((u for u in users if u['id'] == uid), None)
    from models.user import User
    cur_carbon_only = bool(cur) and X.carbon_only(User.get_by_id(cur['id'])) and (
        _consultant() or X.never_signed_in(cur['id']))
    html = render_template('carbon/simple/people.html', users=users, count=count, cur=cur, sites=sites, can_edit=can,
                           can_add=can and _can_add_people(), adding=request.args.get('add') == '1', link=link,
                           cur_carbon_only=cur_carbon_only, roles=X.PERSON_ROLES, link_hours=X.LINK_HOURS,
                           nobody=sum(1 for s in sites if not s.get('responsible_user_id')), **_ctx(p, 'people'))
    if not link:
        return html
    from flask import make_response
    resp = make_response(html)
    resp.headers['Cache-Control'] = 'no-store'      # the sign-in link is shown once, never kept by the browser
    return resp


def _can_add_people():
    return current_user.is_admin() or _has('carbon.simple.manage') or _has('carbon.manage')


@bp.route('/simple/people/add', methods=['POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_people_add():
    """A new person for the company (only the carbon screens), then his branches are ticked on the same page.
    His one-time sign-in link is shown once, to send him by WhatsApp or e-mail."""
    if not _see_all() or not _can_add_people():
        abort(403)
    p = _period()
    f = request.form
    try:
        u, link = X.add_person(f.get('first_name'), f.get('last_name'), f.get('email'), f.get('role'), current_user, p['id'])
    except S.CarbonError as e:
        flash(_msg(e), 'danger')
        return redirect(url_for('carbon.simple_people', period=p['id'], add=1))
    flash(_('Account made for %(name)s. Send him the link below, then tick the branches he follows.',
            name=f"{u.first_name} {u.last_name or ''}".strip()), 'success')
    return _people_page(p, u.id, link)


@bp.route('/simple/people/<int:user_id>/link', methods=['POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_people_link(user_id):
    """A fresh one-time sign-in link (the first one expired or was lost)."""
    if not _see_all() or not _can_add_people():
        abort(403)
    p = _period()
    try:
        u, link = X.new_link(user_id, current_user, p['id'], consultant=_consultant())
    except S.CarbonError as e:
        flash(_msg(e), 'danger')
        return redirect(url_for('carbon.simple_people', period=p['id'], user=user_id))
    return _people_page(p, u.id, link)


# ------------------------------------------------------------------ branch officer
@bp.route('/simple/my')
@login_required
@permission_required(MODULE, 'view')
def simple_my():
    p = _period()
    if 'period' not in request.args:
        return redirect(url_for('carbon.simple_my', period=p['id']))
    sites = X.sites_for(current_user, _see_all())
    ov = X.overview(p['id'], sites)
    return render_template('carbon/simple/my.html', ov=ov, sites=sites, **_ctx(p, 'my'))


@bp.route('/simple/upload', methods=['GET', 'POST'])
@login_required
@permission_required(MODULE, 'edit')
def simple_upload():
    p = _period()
    sites = X.sites_for(current_user, _see_all())
    sid = request.values.get('site', type=int) or (sites[0]['id'] if len(sites) == 1 else None)
    kind = request.values.get('kind')
    month = request.values.get('month') or ''
    if kind and kind not in X.KINDS:
        abort(400)
    site = _site(sid) if sid else None
    if request.method == 'POST':
        if not site:
            abort(400)
        try:
            bid, res = X.submit(p['id'], site['id'], kind, request.form, request.files.get('photo'), current_user)
            return redirect(url_for('carbon.simple_upload_done', bill_id=bid, period=p['id']))
        except S.CarbonError as e:
            flash(_msg(e), 'danger')
    ref = None
    if site and kind and month and len(month) == 7:
        try:
            code = X.code_for(kind, site['id'], p['id'])
            pr = S.prior_period(p)
            m = S._date(month + '-01')
            ref = X.reference(code, m, site['id'], S.entries(p['id']), S.entries(pr['id']) if pr else []) if code else None
        except S.CarbonError:
            ref = None
    months = AS.month_list(p['start_date'], p['end_date'])
    return render_template('carbon/simple/upload.html', sites=sites, site=site, kind=kind, month=month, months=months,
                           ref=ref, kinds=X.KINDS, form=request.form, **_ctx(p, 'upload'))


@bp.route('/simple/bills/<int:bill_id>/done')
@login_required
@permission_required(MODULE, 'view')
def simple_upload_done(bill_id):
    b = _bill_or_404(bill_id)
    p = S.period(b['reporting_period_id'])
    tco2e = None
    if b.get('entry_ids'):
        rows = [e for e in S.entries(p['id']) if e['id'] in b['entry_ids']]
        tco2e = round(sum(float(e.get('tco2e') or 0) for e in rows), 2)
    grid = X.site_grid(p['id'], b['site_id']) if b.get('site_id') else None
    month_done = None
    if grid and b.get('month_from'):
        cells = [c for r in grid['rows'] for c in r['cells'] if c['month'] == b['month_from']]
        month_done = bool(cells) and all(c['state'] in X.DONE_STATES for c in cells)
    return render_template('carbon/simple/done.html', b=b, tco2e=tco2e, month_done=month_done, **_ctx(p, 'upload'))


@bp.route('/simple/bills/<int:bill_id>')
@login_required
@permission_required(MODULE, 'view')
def simple_bill(bill_id):
    b = _bill_or_404(bill_id)
    p = S.period(b['reporting_period_id'])
    return render_template('carbon/simple/bill.html', b=b, months=AS.month_list(p['start_date'], p['end_date']),
                           **_ctx(p, 'my'))


@bp.route('/simple/bills/<int:bill_id>/resubmit', methods=['POST'])
@login_required
@permission_required(MODULE, 'edit')
def simple_resubmit(bill_id):
    b = _bill_or_404(bill_id)
    try:
        st = X.resubmit(bill_id, request.files.get('photo'), request.form, current_user)
        flash(_('Sent. The consultant will look at it.') if st == 'needs_help' else _('Saved.'), 'success')
        return redirect(url_for('carbon.simple_upload_done', bill_id=bill_id, period=b['reporting_period_id']))
    except S.CarbonError as e:
        flash(_msg(e), 'danger')
        return redirect(url_for('carbon.simple_bill', bill_id=bill_id))


@bp.route('/simple/bills/<int:bill_id>/photo')
@login_required
@permission_required(MODULE, 'view')
def simple_bill_photo(bill_id):
    b = _bill_or_404(bill_id)
    if not b.get('photo_path'):
        abort(404)
    return serve_uploaded_file(b['photo_path'], download_name=b.get('photo_name') or 'bill',
                               as_attachment=request.args.get('dl') == '1')


@bp.route('/simple/no-bill', methods=['POST'])
@login_required
@permission_required(MODULE, 'edit')
def simple_no_bill():
    p = _period()
    site = _site(request.form.get('site', type=int))
    code = request.form.get('code') or ''
    try:
        X.confirm_no_bill(p['id'], site['id'], code, request.form.get('month'), current_user)
        flash(_('Recorded: no bill this month.'), 'success')
    except S.CarbonError as e:
        flash(_msg(e), 'danger')
    back = request.form.get('back')
    return redirect(url_for('carbon.simple_branches', period=p['id'], site=site['id']) if back == 'branches'
                    else url_for('carbon.simple_my', period=p['id']))


# ------------------------------------------------------------------ consultant: needs your review
@bp.route('/review')
@login_required
@permission_required(MODULE, 'view')
def review_queue():
    p = _period()
    if 'period' not in request.args:
        return redirect(url_for('carbon.review_queue', period=p['id']))
    items = X.queue(p['id'])
    sel = request.args.get('item', type=int)
    cur = next((i for i in items if i.get('bill') and i['bill']['id'] == sel), None) or \
        next((i for i in items if i.get('bill')), None)
    fmap = X.factors_by_code()
    choices = sorted([(c, f) for c, f in fmap.items() if X.kind_of(f) and f.get('effective_to') is None],
                     key=lambda cf: (X.KINDS.index(X.kind_of(cf[1])), cf[0]))
    calc = None
    if cur and cur['bill'].get('entry_ids'):
        calc = [e for e in S.entries(p['id']) if e['id'] in cur['bill']['entry_ids']]
    counts = {t: sum(1 for i in items if i['type'] == t) for t in ('help', 'outlier', 'no_photo')}
    default_code = None
    if cur:
        default_code = cur['bill'].get('factor_code') or next((c for c, f in choices if X.kind_of(f) == cur['bill']['kind']), None)
    from . import onboarding as O
    return render_template('carbon/simple/review.html', p=p, items=items, cur=cur, choices=choices, calc=calc,
                           counts=counts, reasons=X.RETURN_REASONS, default_code=default_code,
                           onboarding_help=O.pending_help())


def _review_back(p_id, bill_id=None):
    return redirect(url_for('carbon.review_queue', period=p_id, item=bill_id) if bill_id
                    else url_for('carbon.review_queue', period=p_id))


@bp.route('/review/<int:bill_id>/resolve', methods=['POST'])
@login_required
@permission_required(MODULE, 'edit')
def review_resolve(bill_id):
    if not _consultant():
        abort(403)
    b = X.bill(bill_id) or abort(404)
    try:
        _ids, t = X.resolve(bill_id, request.form.get('code'), request.form.get('quantity'), current_user,
                         request.form.get('month_from'), request.form.get('month_to'), request.form.get('note'))
        flash(_('Recorded %(t)s tCO2e and added to the total.', t=t), 'success')
        return _review_back(b['reporting_period_id'])
    except S.CarbonError as e:
        flash(_msg(e), 'danger')
        return _review_back(b['reporting_period_id'], bill_id)


@bp.route('/review/<int:bill_id>/accept', methods=['POST'])
@login_required
@permission_required(MODULE, 'edit')
def review_accept(bill_id):
    if not _consultant():
        abort(403)
    b = X.bill(bill_id) or abort(404)
    try:
        X.accept(bill_id, current_user, request.form.get('note'))
        flash(_('Kept as recorded.'), 'success')
    except S.CarbonError as e:
        flash(_msg(e), 'danger')
    return _review_back(b['reporting_period_id'])


@bp.route('/review/<int:bill_id>/return', methods=['POST'])
@login_required
@permission_required(MODULE, 'edit')
def review_return(bill_id):
    if not _consultant():
        abort(403)
    b = X.bill(bill_id) or abort(404)
    try:
        X.return_bill(bill_id, request.form.get('reason'), request.form.get('note'), current_user)
        flash(_('Returned to the branch.'), 'success')
        return _review_back(b['reporting_period_id'])
    except S.CarbonError as e:
        flash(_msg(e), 'danger')
        return _review_back(b['reporting_period_id'], bill_id)


@bp.route('/review/sources', methods=['GET', 'POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_sources():
    """Which emission source a bill of each simple kind is recorded with when the site has none yet."""
    db = get_db()
    fmap = X.factors_by_code(db)
    cfg = S.config(db).get('simple_sources') or {}
    if request.method == 'POST':
        if not (current_user.can_edit(MODULE) and _consultant()):
            abort(403)
        import json
        new = {k: request.form.get(k) for k in X.KINDS if request.form.get(k) in fmap and X.kind_of(fmap[request.form.get(k)]) == k}
        db.execute("UPDATE carbon_scope_config SET simple_sources = %s WHERE company_label = 'default'", (json.dumps(new),))
        db.commit()
        flash(_('Saved.'), 'success')
        return redirect(url_for('carbon.simple_sources'))
    by_kind = {k: sorted([c for c, f in fmap.items() if X.kind_of(f) == k and f.get('effective_to') is None]) for k in X.KINDS}
    return render_template('carbon/simple/sources.html', cfg=cfg, by_kind=by_kind, fmap=fmap, p=S.period())


# ------------------------------------------------------------------ reports: where the report is, stage files, export log
@bp.route('/simple/reports')
@login_required
@permission_required(MODULE, 'view')
def simple_reports():
    if not _see_all():
        abort(403)
    from . import stages as ST
    p = _period()
    if 'period' not in request.args:
        return redirect(url_for('carbon.simple_reports', period=p['id']))
    now = ST.where_now(p['id'])
    tl = ST.timeline(p['id'])
    return render_template('carbon/simple/reports.html', now=now, timeline=tl, exports=ST.exports(p['id']),
                           stage_labels=ST.STAGE_LABEL, fmt_time=ST.fmt_time, show_all=request.args.get('all') == '1',
                           **_ctx(p, 'reports'))


@bp.route('/simple/export', methods=['POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_export():
    """Produce a stage / timeline file (PDF or Excel), store its exact bytes with their SHA-256, send it."""
    if not _see_all():
        abort(403)
    from datetime import datetime
    from flask import Response
    from flask_babel import get_locale
    from . import stage_export as SX
    from . import stages as ST
    p = _period()
    what = request.form.get('what') or ''
    fmt = request.form.get('fmt')
    if fmt not in ('pdf', 'xlsx'):
        abort(400)
    try:
        doc = ST.timeline_doc(p['id']) if what == 'timeline' else ST.stage_doc(p['id'], what)
    except S.CarbonError:
        abort(400)
    ar = str(get_locale() or 'ar')[:2] == 'ar'
    who = ' '.join(x for x in (current_user.first_name, current_user.last_name) if x) or current_user.email
    stamp = ST.fmt_time(datetime.now())
    meta = [(('Company', 'الشركة'), current_app_name()), (('Reporting period', 'فترة التقرير'), p['label']),
            (('Stage', 'المرحلة'), tuple(doc['label'])), (('Status of the file', 'حالة الملف'), doc.get('status_label') or doc['status']),
            (('Regulator status', 'الحالة لدى الجهة الرقابية'), doc.get('fra_label') or doc['fra_status']),
            (('Exported at (Cairo time)', 'وقت التصدير (توقيت القاهرة)'), stamp), (('Exported by', 'صدّره'), who)]
    base = f"carbon_{what}_{p['id']}_{ST.cairo(datetime.now()):%Y%m%d_%H%M}"
    if fmt == 'xlsx':
        data = SX.workbook(doc, meta, rtl=ar)
        kind, mime, fname = f'{"timeline" if what == "timeline" else "stage"}_xlsx', \
            'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', base + '.xlsx'
    else:
        from weasyprint import HTML
        label = (('صدّر في ' if ar else 'Exported ') + stamp + (' (توقيت القاهرة)' if ar else ' (Cairo time)'))
        html = render_template('carbon/simple/stage_pdf.html', doc=doc, meta=meta, ar=ar, exported_label=label,
                               css_str=ST.css_string)
        data = HTML(string=html, base_url=request.url_root).write_pdf()
        kind, mime, fname = f'{"timeline" if what == "timeline" else "stage"}_pdf', 'application/pdf', base + '.pdf'
    xid, sha, ver, _rel = ST.record_export(p['id'], kind, None if what == 'timeline' else what, data, fname, current_user,
                                     doc['status'])
    return Response(data, mimetype=mime, headers={'Content-Disposition': f'attachment; filename={fname}',
                                                  'X-Content-SHA256': sha})


def current_app_name():
    from flask import current_app
    try:
        from models.settings import Settings
        return Settings.get('company_name', None) or current_app.config.get('COMPANY_NAME') or 'ComplyNex'
    except Exception:
        return 'ComplyNex'


@bp.route('/simple/exports/<int:export_id>')
@login_required
@permission_required(MODULE, 'view')
def simple_export_file(export_id):
    """The stored copy of a file that left the system (byte for byte what was sent)."""
    if not _see_all():
        abort(403)
    row = get_db().execute("SELECT * FROM carbon_exports WHERE id = %s", (export_id,)).fetchone()
    if not row:
        abort(404)
    return serve_uploaded_file(row['storage_path'], download_name=row['filename'], as_attachment=True)


# ------------------------------------------------------------------ the company's report, calculations workbook, evidence pack
def _who():
    return ' '.join(x for x in (current_user.first_name, current_user.last_name) if x) or current_user.email


def _file_response(data, mime, fname, sha, inline=False):
    from flask import Response
    disp = 'inline' if inline else 'attachment'
    return Response(data, mimetype=mime, headers={'Content-Disposition': f'{disp}; filename={fname}',
                                                  'X-Content-SHA256': sha or '', 'Cache-Control': 'no-store'})


def _report_pdf(t, d, mark, version):
    """The report as PDF bytes (WeasyPrint): mark = draft | approved | preview."""
    from datetime import datetime
    from weasyprint import HTML
    from . import report as R
    from . import stages as ST
    words = {'ar': ('صفحة ', ' من '), 'en': ('Page ', ' of '), 'both': ('صفحة / Page ', ' / ')}[t['lang']]
    html = render_template('carbon/simple/report_pdf.html', d=d, t=t, mark=mark, version=version,
                           issued=ST.fmt_time(datetime.now()), logo=R.logo_uri(t),
                           clogo=R.consultant_logo_uri() if t['consultant_on'] and t['consultant_logo'] else None,
                           classes=R.CLASSIFICATION, unit=R.UNIT, css_str=ST.css_string, page_word=words,
                           fmt_time=ST.fmt_time)
    return HTML(string=html, base_url=request.url_root, url_fetcher=_data_only_fetcher()).write_pdf()


def _data_only_fetcher():
    """The report embeds everything as data: URIs; nothing (logo SVG included) may make the server fetch a URL."""
    from weasyprint.urls import URLFetcher
    return URLFetcher(allowed_protocols=('data',))


def _template_or_404(tid):
    from . import report as R
    t = R.template(tid, current_app_name())
    if tid and t['id'] != tid:
        abort(404)
    return t


@bp.route('/simple/report', methods=['GET', 'POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_report_builder():
    """Report template: identity (logo, names, colour), footer, consultant mention, language, sections."""
    if not _see_all():
        abort(403)
    from . import report as R
    p = _period()
    if request.method == 'POST':
        if not current_user.can_edit(MODULE):
            abort(403)
        tid = None if request.form.get('as_new') == '1' else request.form.get('template_id', type=int)
        if tid:
            _template_or_404(tid)
        try:
            vals = R.clean_template(request.form)
            f = request.files.get('logo')
            logo = (f.read(R.LOGO_MAX + 1), f.filename or '') if f and f.filename else None
            tid = R.save_template(tid, vals, current_user, logo, request.form.get('remove_logo') == '1')
            X.log(p['id'], 'report_template', current_user.id, note=vals['name'])
            flash(_('Template saved.'), 'success')
        except S.CarbonError as e:
            flash(_msg(e), 'danger')
        return redirect(url_for('carbon.simple_report_builder', period=p['id'], template=tid))
    t = _template_or_404(request.args.get('template', type=int))
    return render_template('carbon/simple/builder.html', t=t, templates=R.templates(), sections=R.SECTIONS,
                           classes=R.CLASSIFICATION, can_edit=current_user.can_edit(MODULE),
                           locked=S.workflow(p['id']).get('status') == 'approved', **_ctx(p, 'reports'))


@bp.route('/simple/report/logo/<int:tid>')
@login_required
@permission_required(MODULE, 'view')
def simple_report_logo(tid):
    if not _see_all():
        abort(403)
    from flask import send_file
    from . import report as R
    t = _template_or_404(tid)
    path = R._file(t.get('logo_path'))
    if not path:
        abort(404)
    resp = send_file(path, mimetype=t.get('logo_mime') or 'image/png', max_age=0)
    resp.headers['Content-Disposition'] = 'inline; filename=logo'
    return resp


@bp.route('/simple/report/preview')
@login_required
@permission_required(MODULE, 'view')
def simple_report_preview():
    """Live preview of the report with the saved template (not recorded, marked as a preview / draft)."""
    if not _see_all():
        abort(403)
    from . import report as R
    p = _period()
    t = _template_or_404(request.args.get('template', type=int))
    d = R.report_doc(p['id'])
    return _file_response(_report_pdf(t, d, 'preview', None), 'application/pdf', 'preview.pdf', '', inline=True)


@bp.route('/simple/report/download', methods=['POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_report_download():
    """The report file of record. Before approval: a draft (watermark, version). After approval: the approved copy,
    immutable: the same template and figures always give back the stored file (same bytes, same hash)."""
    if not _see_all():
        abort(403)
    import hashlib
    from . import report as R
    from . import stages as ST
    p = _period()
    db = get_db()
    t = _template_or_404(request.form.get('template', type=int))
    d = R.report_doc(p['id'], db)
    status = d['workflow'].get('status') or 'preparing'
    kind = 'report_pdf' if d['locked'] else 'report_draft_pdf'
    key = R.content_key(t, d['figures_hash'], p['id'], status, d['shown_key'])

    def stored():
        old = ST.stored_export(p['id'], kind, key, db)
        path = R._file(old['storage_path']) if old else None
        if not path:
            return None
        with open(path, 'rb') as fh:
            data = fh.read()
        if hashlib.sha256(data).hexdigest() != old['sha256'].strip():
            return None
        X.log(p['id'], 'export_again', current_user.id, None, None, f"{old['filename']} · v{old['version']}",
              {'export_id': old['id'], 'sha256': old['sha256']}, db)
        return _file_response(data, 'application/pdf', old['filename'], old['sha256'])
    if d['locked'] and (resp := stored()):
        return resp
    version = ST.next_version(p['id'], kind, None, db)
    if d['locked'] and (resp := stored()):     # made by a click that held the lock just before this one
        return resp
    pdf = _report_pdf(t, d, 'approved' if d['locked'] else 'draft', version)
    fname = f"carbon_report_{p['id']}_v{version}{'' if d['locked'] else '_draft'}.pdf"
    xid, sha, ver, _rel = ST.record_export(p['id'], kind, None, pdf, fname, current_user, status, db, template_id=t['id'],
                                           content_key=key)
    return _file_response(pdf, 'application/pdf', fname, sha)


def _evidence_files(entries, db):
    """{entry id: [(filename, stored path, uploaded at)]} from the attachments and the old evidence field."""
    ids = [e['id'] for e in entries]
    out = {}
    if ids:
        for r in db.execute("""SELECT record_id, filename, file_path, uploaded_at FROM generic_attachments WHERE module = 'carbon'
                               AND record_type = 'carbon_entry' AND record_id = ANY(%s) AND COALESCE(is_deleted, 0) = 0
                               ORDER BY id""", (ids,)).fetchall():
            out.setdefault(r['record_id'], []).append((r['filename'], r['file_path'], r['uploaded_at']))
    import os
    for e in entries:
        if e.get('evidence_path'):
            out.setdefault(e['id'], []).append((os.path.basename(e['evidence_path']), e['evidence_path'], None))
    return out


def _about(p, d, kind_label, version):
    from datetime import datetime
    from . import stages as ST
    return [(('Company', 'الشركة'), current_app_name()), (('Reporting period', 'فترة التقرير'), p['label']),
            (('File', 'الملف'), kind_label), (('Version', 'الإصدار'), version),
            (('Status of the period', 'حالة الفترة'), ST.WF_LABEL.get(d['workflow'].get('status') or 'preparing')),
            (('Data fingerprint (SHA-256)', 'بصمة البيانات (SHA-256)'), d['figures_hash']),
            (('Exported at (Cairo time)', 'وقت التصدير (توقيت القاهرة)'), ST.fmt_time(datetime.now())),
            (('Exported by', 'صدّره'), _who())]


@bp.route('/simple/calc', methods=['POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_calc():
    """Calculations workbook with live formulas (the verifier traces any figure to its bill)."""
    if not _see_all():
        abort(403)
    from flask_babel import get_locale
    from . import calc_export as CX
    from . import report as R
    from . import stages as ST
    p = _period()
    db = get_db()
    d = R.report_doc(p['id'], db)
    inv = d['inv']
    ids = sorted({e['factor_id'] for e in inv['entries'] if e.get('factor_id')})
    factors = [dict(r) for r in db.execute("SELECT * FROM carbon_emission_factors WHERE id = ANY(%s) ORDER BY factor_code, "
                                           "effective_from", (ids,)).fetchall()] if ids else []
    approach = inv['cfg'].get('consolidation_approach') or 'operational_control'
    resp = {s['id']: s.get('responsible_name') for s in X.sites_for(None, True, db)}
    sites = [dict(s, share=S._share_for_site(s['id'], db, approach), responsible_name=resp.get(s['id'])) for s in S.sites(db)]
    files = _evidence_files(inv['entries'], db)
    tl = [(ST.fmt_time(i['at']), i.get('who') or '', tuple(i['label']), i.get('site') or '', i.get('note') or '')
          for i in ST.timeline(p['id'], db)]
    version = ST.next_version(p['id'], 'calc_xlsx', None, db)
    extra = {'about': _about(p, d, ('Calculations workbook', 'Excel الحسابات'), version), 'factors': factors, 'sites': sites,
             'uncertainty': d['uncertainty'], 'obligation': ST.obligation(p['id'], db), 'offset_pct': d['offset_pct'],
             'timeline': tl, 'evidence': {e['id']: ('yes' if files.get(e['id']) else 'no') for e in inv['entries']}}
    data = CX.workbook(inv, extra, R.source_label, rtl=str(get_locale() or 'ar')[:2] == 'ar')
    fname = f"carbon_calculations_{p['id']}_v{version}.xlsx"
    xid, sha, ver, _rel = ST.record_export(p['id'], 'calc_xlsx', None, data, fname, current_user,
                                     d['workflow'].get('status') or 'preparing', db, content_key=d['figures_hash'])
    return _file_response(data, 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet', fname, sha)


@bp.route('/simple/evidence', methods=['POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_evidence():
    """Evidence pack (ZIP): bill photos as branch/month/source, index.xlsx, and the report PDF (approved when there is
    one, else the last draft)."""
    if not _see_all():
        abort(403)
    import hashlib
    import os
    import uuid
    from flask import current_app, send_file
    from . import evidence as EV
    from . import report as R
    from . import stages as ST
    p = _period()
    db = get_db()
    d = R.report_doc(p['id'], db)
    report = None
    # the approved report only while the period is approved, else the last draft
    for kind in (('report_pdf',) if d['locked'] else ('report_draft_pdf',)):
        r = db.execute("SELECT * FROM carbon_exports WHERE reporting_period_id = %s AND kind = %s ORDER BY id DESC LIMIT 1",
                       (p['id'], kind)).fetchone()
        path = R._file(r['storage_path']) if r else None
        if path:
            with open(path, 'rb') as fh:
                data = fh.read()
            if hashlib.sha256(data).hexdigest() == r['sha256'].strip():
                report = (r['filename'], data)
    version = ST.next_version(p['id'], 'evidence_zip', None, db)
    _rel_dir, full_dir = ST.export_dir(p['id'])
    tmp = os.path.join(full_dir, f'.evidence_{uuid.uuid4().hex}.part')
    try:
        EV.build(d['inv']['entries'], _evidence_files(d['inv']['entries'], db), report, current_app.root_path,
                 R.source_label, _about(p, d, ('Evidence pack', 'حزمة الأدلة'), version), tmp)
        fname = f"carbon_evidence_{p['id']}_v{version}.zip"
        xid, sha, ver, rel = ST.record_export(p['id'], 'evidence_zip', None, None, fname, current_user,
                                              d['workflow'].get('status') or 'preparing', db,
                                              content_key=d['figures_hash'], path=tmp)
    finally:
        if os.path.exists(tmp):
            os.remove(tmp)
    resp = send_file(os.path.join(current_app.root_path, rel), mimetype='application/zip', as_attachment=True,
                     download_name=fname, max_age=0)
    resp.headers['X-Content-SHA256'] = sha
    return resp


# ------------------------------------------------------------------ first-time questions, results, board summary
@bp.route('/simple/start', methods=['GET', 'POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_start():
    """Five questions, one per screen; the answers set up the branches and the bills expected from them."""
    if not _see_all():
        abort(403)
    from . import onboarding as O
    p = _period()
    step = request.values.get('step') if request.values.get('step') in O.STEPS else O.STEPS[0]
    if request.method == 'POST':
        if not current_user.can_edit(MODULE):
            abort(403)
        try:
            nxt = O.save(step, request.form, current_user, p['id'])
        except S.CarbonError as e:
            flash(_msg(e), 'danger')
            return redirect(url_for('carbon.simple_start', period=p['id'], step=step))
        if nxt is None:
            flash(_('Done. The system prepared your branches and the bills expected from each one.'), 'success')
            return redirect(url_for('carbon.simple', period=p['id']))
        return redirect(url_for('carbon.simple_start', period=p['id'], step=nxt))
    a = O.answers()
    threshold = S.param('carbon.report_threshold_egp', 100000000)
    return render_template('carbon/simple/start.html', step=step, steps=O.STEPS, a=a, sites=O.sites(),
                           users=X.assignable_users(), kinds=O.USE_KINDS, can_edit=current_user.can_edit(MODULE),
                           threshold=threshold, **_ctx(p, 'home'))


def _results(p, db=None):
    from . import accounting as A
    from . import report as R
    d = R.report_doc(p['id'], db)
    kinds, branches = R.company_breakdown(d['inv']['entries'])
    pr = S.prior_period(p, db)
    compare = None
    if pr and d['locked'] and A.is_locked(S.workflow(pr['id'], db)):
        before = S.inventory(pr['id'], db)['totals']['total_location_based']
        now = d['totals']['total_location_based']
        compare = {'period': pr, 'before': before, 'now': now,
                   'pct': round(100.0 * (now - before) / before, 1) if before else None}
    return d, kinds, branches, compare


@bp.route('/simple/results')
@login_required
@permission_required(MODULE, 'view')
def simple_results():
    """One big figure and what it means, where it comes from, which branch, and the offset the regulator asks."""
    if not _see_all():
        abort(403)
    p = _period()
    if 'period' not in request.args:
        return redirect(url_for('carbon.simple_results', period=p['id']))
    d, kinds, branches, compare = _results(p)
    return render_template('carbon/simple/results.html', d=d, kinds=kinds, branches=branches, compare=compare,
                           offset_days=S.param('carbon.offset_deadline_days', 90), **_ctx(p, 'results'))


@bp.route('/simple/board', methods=['POST'])
@login_required
@permission_required(MODULE, 'view')
def simple_board():
    """One-page summary for the board (PDF, recorded in the export log)."""
    if not _see_all():
        abort(403)
    from datetime import datetime
    from weasyprint import HTML
    from . import report as R
    from . import stages as ST
    p = _period()
    db = get_db()
    d, kinds, branches, compare = _results(p, db)
    t = R.template(None, current_app_name(), db)
    version = ST.next_version(p['id'], 'board_pdf', None, db)
    html = render_template('carbon/simple/board_pdf.html', d=d, kinds=kinds, branches=branches, compare=compare, t=t,
                           logo=R.logo_uri(t), version=version, issued=ST.fmt_time(datetime.now()),
                           offset_days=S.param('carbon.offset_deadline_days', 90), p=p)
    pdf = HTML(string=html, base_url=request.url_root, url_fetcher=_data_only_fetcher()).write_pdf()
    fname = f"carbon_board_summary_{p['id']}_v{version}.pdf"
    xid, sha, ver, _rel = ST.record_export(p['id'], 'board_pdf', None, pdf, fname, current_user,
                                           d['workflow'].get('status') or 'preparing', db, template_id=t['id'],
                                           content_key=d['figures_hash'])
    return _file_response(pdf, 'application/pdf', fname, sha)
