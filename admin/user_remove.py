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
"""Removing a user who still owns records.

A compliance record keeps its history: who created, decided, approved or logged something stays as it was.
What MOVES to the chosen colleague is current responsibility (owner, assignee, manager, reviewer, approver,
officer, handler...). The account itself is then archived: sign-in disabled, e-mail released, hidden from the
user lists (users.deleted_at), so every historical reference still names the person who acted.
"""
import re
import secrets

from flask import abort, flash, redirect, render_template, request, url_for
from flask_babel import get_locale
from flask_login import current_user

from admin import admin_bp
from utils.decorators import admin_required
from flask_login import login_required

# CURRENT responsibility only. Who approved, reviewed, investigated or escalated something is history and never moves.
OWNERSHIP_RE = re.compile(r'(owner|assign|responsib|manager|lead|custodian|champion|delegate|accountable|contact|'
                          r'supervisor|holder|head_user)', re.I)
# a row in one of these states is finished: its owner is history as well
CLOSED = ('closed', 'completed', 'complete', 'approved', 'rejected', 'cancelled', 'canceled', 'resolved', 'filed',
          'submitted', 'archived', 'done', 'retired', 'superseded', 'withdrawn', 'expired', 'terminated', 'verified')
# tables that record what happened (never rewritten): logs, audit trails, history, events, grants, sign-in data
HISTORY_TABLE_RE = re.compile(r'(^audit_log|_audit$|_log$|_logs$|history|_events?$|anchor|^login|notification|'
                              r'_grants$|permission|mfa|token|^user_|^api_keys$)', re.I)


def _t(en, ar):
    return ar if str(get_locale() or 'en')[:2] == 'ar' else en


def _db():
    from database.db import get_db
    return get_db()


def references(db, user_id):
    """[{table, column, count, move}] for every single-column foreign key to users.id holding this user."""
    fks = db.execute(
        "SELECT c.conrelid::regclass::text AS tbl, a.attname AS col "
        "FROM pg_constraint c JOIN pg_attribute a ON a.attrelid = c.conrelid AND a.attnum = c.conkey[1] "
        "WHERE c.contype = 'f' AND c.confrelid = 'users'::regclass AND array_length(c.conkey, 1) = 1").fetchall()
    out = []
    for fk in fks:
        tbl, col = fk['tbl'], fk['col']
        if not re.fullmatch(r'[a-z_][a-z0-9_.]*', tbl) or not re.fullmatch(r'[a-z_][a-z0-9_]*', col):
            continue
        n = db.execute(f'SELECT COUNT(*) AS n FROM {tbl} WHERE {col} = %s', (int(user_id),)).fetchone()['n']
        if n:
            move = is_ownership(tbl, col)
            open_n = int(n)
            if move and _has_status(db, tbl):
                open_n = db.execute(f"SELECT COUNT(*) AS n FROM {tbl} WHERE {col} = %s AND "
                                    f"lower(COALESCE(status::text, '')) <> ALL(%s)",
                                    (int(user_id), list(CLOSED))).fetchone()['n']
            out.append({'table': tbl, 'column': col, 'count': int(n), 'move': move, 'open': int(open_n),
                        'status': move and _has_status(db, tbl)})
    return sorted(out, key=lambda r: (not r['move'], r['table'], r['column']))


def _has_status(db, table):
    t = table.split('.')[-1]
    return bool(db.execute("SELECT 1 FROM information_schema.columns WHERE table_name = %s AND column_name = 'status' "
                           "LIMIT 1", (t,)).fetchone())


def is_ownership(table, column):
    if HISTORY_TABLE_RE.search(table):
        return False
    return bool(OWNERSHIP_RE.search(column))


def _target(db, user_id):
    u = db.execute('SELECT id, email, first_name, last_name, role, is_active, deleted_at FROM users WHERE id = %s',
                   (int(user_id),)).fetchone()
    if not u or u['deleted_at'] is not None:
        abort(404)
    if (u['role'] or '') == 'superadmin' and (getattr(current_user, 'role', '') or '') != 'superadmin':
        abort(403)
    return u


def _last_of_role(db, u):
    role = u['role'] or ''
    if role not in ('admin', 'superadmin'):
        return False
    n = db.execute('SELECT COUNT(*) AS c FROM users WHERE role = %s AND is_active = 1 AND deleted_at IS NULL',
                   (role,)).fetchone()['c']
    return n <= 1


@admin_bp.route('/users/<int:user_id>/removal')
@login_required
@admin_required
def user_removal_review(user_id):
    if user_id == current_user.id:
        abort(403)
    db = _db()
    u = _target(db, user_id)
    refs = references(db, u['id'])
    people = db.execute("SELECT id, first_name, last_name, email FROM users WHERE is_active = 1 AND deleted_at IS NULL "
                        "AND id <> %s ORDER BY first_name, last_name", (u['id'],)).fetchall()
    return render_template('admin/users/remove.html', u=u, refs=refs, people=people, t=_t)


@admin_bp.route('/users/<int:user_id>/remove', methods=['POST'])
@login_required
@admin_required
def delete_user_transfer(user_id):
    if user_id == current_user.id:
        abort(403)
    db = _db()
    u = _target(db, user_id)
    if _last_of_role(db, u):
        flash(_t('This is the last active account with this role; it cannot be removed.',
                 'هذا آخر حساب نشط بهذا الدور ولا يمكن إزالته.'), 'danger')
        return redirect(url_for('admin.list_users'))
    to = request.form.get('recipient', type=int) or current_user.id
    rec = db.execute('SELECT id, email FROM users WHERE id = %s AND is_active = 1 AND deleted_at IS NULL AND id <> %s',
                     (to, u['id'])).fetchone()
    if not rec:
        flash(_t('Choose an active colleague to receive the records.', 'اختر زميلاً نشطاً لاستلام السجلات.'), 'danger')
        return redirect(url_for('admin.user_removal_review', user_id=u['id']))
    moved, failed = [], []
    for r in references(db, u['id']):
        if not r['move']:
            continue
        # One commit per column: the DB wrapper rolls the whole transaction back on any error, and each move
        # stands on its own (re-running the removal finishes whatever an interruption left).
        cond = f"{r['column']} = %s"
        args = [rec['id'], u['id']]
        if r['status']:   # finished rows keep their owner
            cond += " AND lower(COALESCE(status::text, '')) <> ALL(%s)"
            args.append(list(CLOSED))
        if r['table'] == 'users':
            cond += ' AND id <> %s'   # the recipient never becomes their own manager
            args.append(rec['id'])
        if not r['open']:
            continue
        try:
            db.execute(f"UPDATE {r['table']} SET {r['column']} = %s WHERE {cond}", tuple(args))
            db.commit()
            moved.append(f"{r['table']}.{r['column']} ({r['open']})")
        except Exception:
            db.rollback()
            failed.append(f"{r['table']}.{r['column']}")
    db.execute("UPDATE users SET is_active = 0, deleted_at = now(), email = %s, password_hash = %s, "
               "auth_version = COALESCE(auth_version, 0) + 1, site_id = NULL WHERE id = %s",
               (f"deleted-{u['id']}-{secrets.token_hex(4)}@deleted.invalid",
                'x' + secrets.token_hex(32), u['id']))
    db.execute('DELETE FROM user_access_grants WHERE user_id = %s', (u['id'],))
    db.commit()
    # their API keys stop working now (kept as rows for the record)
    try:
        db.execute('UPDATE api_keys SET is_active = FALSE, revoked_at = COALESCE(revoked_at, now()), '
                   'revoked_by = COALESCE(revoked_by, %s) WHERE owner_id = %s OR created_by = %s',
                   (current_user.id, u['id'], u['id']))
        db.commit()
    except Exception:
        db.rollback()
    try:
        from models.audit import AuditLog
        AuditLog.log(current_user.id, 'Delete User', 'Admin', u['id'],
                     (f"Removed {u['first_name']} {u['last_name']} ({u['email']}); records moved to {rec['email']}: "
                      + (', '.join(moved) or 'none') + ('; not moved: ' + ', '.join(failed) if failed else ''))[:2000],
                     request.remote_addr)
    except Exception:
        pass
    if failed:
        flash(_t('User removed. Some records could not be moved and still show the removed user: ',
                 'تمت إزالة المستخدم. تعذّر نقل بعض السجلات وما زالت باسم المستخدم المُزال: ') + ', '.join(failed),
              'warning')
    else:
        flash(_t('User removed and their records moved to ', 'تمت إزالة المستخدم ونُقلت سجلاته إلى ') + rec['email'],
              'success')
    return redirect(url_for('admin.list_users'))

