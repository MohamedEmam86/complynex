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
"""Secondary instances (platform superadmin only): which modules and tools each one offers.

The page writes the wanted state to <CONFIG_DIR>/<name>.json; a root service (scripts/instance/apply_config.sh,
started by complynex-instance-config.path) validates it, copies it into the instance's .env as
CX_INSTANCE_DISABLED and restarts that instance. The instance's own administrators cannot change it.
"""
import json
import os
import re
import tempfile
from functools import wraps

from flask import abort, flash, redirect, render_template, request, url_for
from flask_babel import get_locale
from flask_login import current_user, login_required

from access.registry import mark
from admin import admin_bp

ROLES = ('superadmin',)
LIST_FILE = '/etc/complynex/instances.list'
CONFIG_DIR = os.environ.get('CX_INSTANCE_CONFIG_DIR') or os.path.join(
    os.path.dirname(os.path.dirname(os.path.abspath(__file__))), 'instance_config')
NAME_RE = re.compile(r'^[a-z][a-z0-9]{1,30}$')
PROFILE = 'governance'


def _superadmin(f):
    @wraps(f)
    @login_required
    def wrapped(*a, **kw):
        from utils.instance_profile import is_full
        if not is_full():
            abort(404)   # a secondary instance never manages instances (its own superadmin included)
        if (getattr(current_user, 'role', '') or '') not in ROLES:
            abort(403)
        return f(*a, **kw)
    return mark(('role', ROLES))(wrapped)


def _lang():
    return 'ar' if str(get_locale() or 'en')[:2] == 'ar' else 'en'


def _t(en, ar):
    return ar if _lang() == 'ar' else en


def list_instances(path=LIST_FILE):
    out = []
    try:
        with open(path, encoding='utf-8') as fh:
            for line in fh:
                p = line.split()
                if p and NAME_RE.match(p[0]):
                    out.append({'name': p[0], 'port': p[1] if len(p) > 1 else '', 'host': p[3] if len(p) > 3 else ''})
    except OSError:
        pass
    return out


def wanted(name, config_dir=None):
    try:
        with open(os.path.join(config_dir or CONFIG_DIR, name + '.json'), encoding='utf-8') as fh:
            d = json.load(fh)
        return [k for k in d.get('disabled', []) if isinstance(k, str)]
    except (OSError, ValueError):
        return []


SUMMARY_DIR = '/etc/complynex/instances.d'


def summary(name, summary_dir=None):
    """What the root summary job (scripts/instance/summary.sh) last saw: health and users. {} when not yet run."""
    if not NAME_RE.match(name or ''):
        return {}
    try:
        with open(os.path.join(summary_dir or SUMMARY_DIR, name + '.summary.json'), encoding='utf-8') as fh:
            d = json.load(fh)
        return d if isinstance(d, dict) else {}
    except (OSError, ValueError):
        return {}


def overview():
    """[{name, host, port, health, users_n, updated}] for the client-sites page."""
    out = []
    for i in list_instances():
        sm = summary(i['name'])
        users = sm.get('users') or []
        out.append(dict(i, health=sm.get('health', ''), users_n=len(users), updated=sm.get('updated', '')))
    return out


def options(lang='en'):
    """Modules (and their tools) a secondary instance of the profile can offer."""
    from utils.instance_profile import ALWAYS_ON, CORE_FEATURES, PROFILES
    from access import registry as R
    prof = PROFILES[PROFILE]
    off = set(prof.get('features_off', ()))
    mods = []
    for key in prof['modules']:
        m = R.MODULES.get(key)
        if m is None:
            continue
        feats = [{'key': f.key, 'label': f.label(lang)} for f in m.features
                 if f.key not in off and not f.platform and f.key not in CORE_FEATURES]
        mods.append({'key': key, 'label': m.label(lang), 'always': key in ALWAYS_ON, 'features': feats})
    return mods


def disabled_from_form(form_on, mods):
    """Everything offered that is NOT ticked (modules that are always on are never disabled)."""
    on = set(form_on)
    off = []
    for m in mods:
        if not m['always'] and m['key'] not in on:
            off.append(m['key'])
            continue
        off += [f['key'] for f in m['features'] if f['key'] not in on]
    return sorted(off)


def write_wanted(name, disabled, config_dir=None):
    d = config_dir or CONFIG_DIR
    os.makedirs(d, mode=0o750, exist_ok=True)
    tmpd = os.path.join(d, '.tmp')   # not watched (inotify is not recursive): only the final rename fires the unit
    os.makedirs(tmpd, mode=0o750, exist_ok=True)
    fd, tmp = tempfile.mkstemp(dir=tmpd, prefix=name, suffix='.tmp')
    with os.fdopen(fd, 'w', encoding='utf-8') as fh:
        json.dump({'disabled': disabled}, fh)
    os.chmod(tmp, 0o640)
    os.replace(tmp, os.path.join(d, name + '.json'))


@admin_bp.app_context_processor
def _cx_instance_ctx():
    from utils.instance_profile import is_full
    return {'cx_full_instance': is_full()}


def _instance_or_404(name):
    for i in list_instances():
        if i['name'] == name:
            return i
    abort(404)


@admin_bp.route('/instances')
@_superadmin
def instances():
    lang = _lang()
    mods = options(lang)
    items = []
    for i in list_instances():
        off = set(wanted(i['name']))
        sm = summary(i['name'])
        items.append(dict(i, off=off, health=sm.get('health', ''), users=sm.get('users') or [],
                          updated=sm.get('updated', '')))
    return render_template('admin/instances.html', items=items, mods=mods, t=_t)


@admin_bp.route('/instances/<name>', methods=['POST'])
@_superadmin
def instance_save(name):
    if not NAME_RE.match(name):
        abort(404)
    inst = _instance_or_404(name)
    off = disabled_from_form(request.form.getlist('on'), options(_lang()))
    write_wanted(inst['name'], off)
    try:
        from models.audit import AuditLog
        AuditLog.log(current_user.id, 'Instance Modules', 'Instances', None,
                     f"{inst['name']}: off = {', '.join(off) or 'none'}"[:500], request.remote_addr)
    except Exception:
        pass
    flash(_t('Saved. The instance restarts with the new choice within a minute.',
             'تم الحفظ. تُعاد تهيئة النسخة بالاختيار الجديد خلال دقيقة.'), 'success')
    return redirect(url_for('admin.instances'))

