# =============================================================================
# Copyright (c) 2026 ComplyNex (complynex.online) — All Rights Reserved.
#
# This software is the proprietary and confidential intellectual property of
# ComplyNex (complynex.online), owned by Mohamed Emam.
# Unauthorized copying, reproduction, modification,
# distribution, reverse engineering, or use of this software, in whole or in
# part, via any medium, is strictly prohibited without prior written
# permission from the copyright holder.
# =============================================================================
"""Client-site administrators: a user bound to a client site who holds the feature `site.users` manages the
accounts of THAT site only (list, create, give features, activate/deactivate, one-time set-password links).

Rules (all enforced here, on top of the access gate):
- the actor must be bound to a site; every target must be bound to the same site and never be a superadmin;
- features given are a subset of the actor's own granted features (site.users only if the actor holds it);
- nobody changes their own account here; every change is POSTed with CSRF and audited.
"""
import re
import secrets

from flask import Blueprint, abort, flash, redirect, render_template, request, url_for
from flask_babel import get_locale
from flask_login import current_user, login_required

from models.audit import AuditLog
from models.user import User

bp = Blueprint('site_admin', __name__, url_prefix='/my-organisation')

EMAIL_RE = re.compile(r'^[^@\s]+@[^@\s]+\.[^@\s]+$')
LINK_HOURS = 72


def _lang():
    return 'ar' if str(get_locale() or 'en')[:2] == 'ar' else 'en'


def _t(en, ar):
    return ar if _lang() == 'ar' else en


def _db():
    from database.db import get_db
    return get_db()


def _site_id():
    sid = getattr(current_user, 'site_id', None)
    if not sid:
        abort(404)
    return int(sid)


def _target(user_id, sid, db):
    row = db.execute('SELECT id, email, first_name, last_name, role, is_active, site_id FROM users WHERE id = %s',
                     (int(user_id),)).fetchone()
    if not row or row['site_id'] != sid or (row['role'] or '') == 'superadmin':
        abort(404)
    return row


def grantable_for(actor_keys, features):
    """Feature keys an administrator may give: their own, restricted-workspace capable, never platform ones."""
    out = []
    for k in sorted(actor_keys):
        f = features.get(k)
        if f is None or getattr(f, 'platform', False) or not getattr(f, 'workspace', True):
            continue
        mod = getattr(f, 'module', None)
        if mod is not None and not getattr(mod, 'workspace_ok', True):
            continue
        out.append(k)
    return out


def filter_requested(requested, grantable):
    """Only what the administrator may give (requests outside it are dropped, never added)."""
    allowed = set(grantable)
    return {k for k in requested if k in allowed}


def _grantable():
    from access import registry as R, service as AS
    return grantable_for(AS.effective(current_user).granted, R.FEATURES)


def _feature_rows(keys):
    from access import registry as R
    lang = _lang()
    rows = []
    for k in keys:
        f = R.FEATURES.get(k)
        mod = getattr(f, 'module', None)
        rows.append({'key': k, 'label': f.label(lang) if f else k,
                     'module': mod.label(lang) if mod is not None else ''})
    return rows


def _grants_of(user_id, db):
    return {r['feature'] for r in db.execute(
        'SELECT feature FROM user_access_grants WHERE user_id = %s AND granted', (int(user_id),)).fetchall()}


def _save_access(user_id, keys, note):
    from access import service as AS
    target = User.get_by_id(int(user_id))
    keys = AS.expand_requires(keys) & set(_grantable())
    AS.save(target, 'restricted', keys, actor_id=current_user.id, source='site_admin', note=note,
            ip=request.remote_addr)


def _link_for(user_id):
    from auth import set_password as SP
    target = User.get_by_id(int(user_id))
    return SP.set_password_url(target, base_url=request.host_url.rstrip('/'), hours=LINK_HOURS)


def _audit(action, user_id, detail):
    AuditLog.log(current_user.id, action, 'Organisation Users', user_id, detail[:500], request.remote_addr)


@bp.route('/users')
@login_required
def users():
    sid = _site_id()
    db = _db()
    rows = db.execute("SELECT id, email, first_name, last_name, is_active, role FROM users "
                      "WHERE site_id = %s AND COALESCE(role, '') <> 'superadmin' ORDER BY lower(email)",
                      (sid,)).fetchall()
    grantable = _grantable()
    members = []
    for r in rows:
        members.append({'id': r['id'], 'email': r['email'], 'is_active': r['is_active'],
                        'name': ' '.join(x for x in (r['first_name'], r['last_name']) if x),
                        'grants': _grants_of(r['id'], db), 'me': r['id'] == current_user.id})
    return render_template('client_sites/org_users.html', members=members, features=_feature_rows(grantable),
                           t=_t, hours=LINK_HOURS)


@bp.route('/users/new', methods=['POST'])
@login_required
def user_new():
    sid = _site_id()
    email = (request.form.get('email') or '').strip().lower()
    first = (request.form.get('first_name') or '').strip()[:80]
    last = (request.form.get('last_name') or '').strip()[:80]
    if not EMAIL_RE.match(email) or not first:
        flash(_t('Enter a valid e-mail and a first name.', 'أدخل بريداً إلكترونياً صحيحاً والاسم الأول.'), 'danger')
        return redirect(url_for('site_admin.users'))
    if User.get_by_email(email):
        flash(_t('This e-mail cannot be used. Choose another one.', 'لا يمكن استخدام هذا البريد. اختر بريداً آخر.'),
              'danger')
        return redirect(url_for('site_admin.users'))
    keys = filter_requested(request.form.getlist('features'), _grantable())
    User.create_user(email, secrets.token_urlsafe(32), first, last or '-', role='employee')
    target = User.get_by_email(email)
    from client_sites import service as CS
    CS.assign_user(sid, target.id)
    _save_access(target.id, keys, 'created by the organisation administrator')
    _audit('Create User', target.id, f'{email} created in site {sid} with {len(keys)} features')
    flash(_t('Account created. Send the person the one-time link below to set a password.',
             'تم إنشاء الحساب. أرسل للشخص الرابط أدناه (يُستخدم مرة واحدة) لتعيين كلمة المرور.'), 'success')
    return render_template('client_sites/org_link.html', email=email, link=_link_for(target.id), t=_t,
                           hours=LINK_HOURS)


@bp.route('/users/<int:user_id>/access', methods=['POST'])
@login_required
def user_access(user_id):
    sid = _site_id()
    if user_id == current_user.id:
        abort(403)
    row = _target(user_id, sid, _db())
    keys = filter_requested(request.form.getlist('features'), _grantable())
    _save_access(row['id'], keys, 'changed by the organisation administrator')
    _audit('Update Access Rights', row['id'], f"{row['email']}: {len(keys)} features")
    flash(_t('Access saved.', 'تم حفظ الصلاحيات.'), 'success')
    return redirect(url_for('site_admin.users'))


@bp.route('/users/<int:user_id>/active', methods=['POST'])
@login_required
def user_active(user_id):
    sid = _site_id()
    if user_id == current_user.id:
        abort(403)
    db = _db()
    row = _target(user_id, sid, db)
    new = not bool(row['is_active'])
    db.execute('UPDATE users SET is_active = %s, auth_version = COALESCE(auth_version, 0) + 1 WHERE id = %s',
               (new, row['id']))
    db.commit()
    _audit('Activate User' if new else 'Deactivate User', row['id'], row['email'])
    flash(_t('Account activated.', 'تم تفعيل الحساب.') if new else _t('Account deactivated.', 'تم إيقاف الحساب.'),
          'success')
    return redirect(url_for('site_admin.users'))


@bp.route('/users/<int:user_id>/link', methods=['POST'])
@login_required
def user_link(user_id):
    sid = _site_id()
    if user_id == current_user.id:
        abort(403)
    row = _target(user_id, sid, _db())
    if not row['is_active']:
        flash(_t('Activate the account first.', 'فعّل الحساب أولاً.'), 'warning')
        return redirect(url_for('site_admin.users'))
    _audit('Password Link Issued', row['id'], row['email'])
    return render_template('client_sites/org_link.html', email=row['email'], link=_link_for(row['id']), t=_t,
                           hours=LINK_HOURS)

