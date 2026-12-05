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
Access packages: a named set of features (+ where the user works and the CMS level) that the administrator applies
to a user in one step — e.g. "Custodian: screening + transaction monitoring + freeze log" — and then ticks any
extra service by hand. Packages are DATA (table access_packages), editable on Admin > Access packages.

Applying a package ticks the boxes of the user's access matrix; saving the user stores the access exactly as a
hand-ticked matrix would (access.service.save), with the package named in the audit note. Editing a package later
never changes users it was applied to.

Templates: optional content packs may offer ready-made packages with ``register_preset(...)`` (the core never names
a pack or a sector). A template of an ENABLED pack is copied once into access_packages (preset_code) the first time
the package list is opened; from then on the row is the administrator's and is never overwritten.
Feature keys of a template may be fnmatch patterns ('screening.name.*'); they are resolved against the features this
installation has when the template is copied.
"""

import fnmatch
import json
import logging
from dataclasses import dataclass, field

from database.db import get_db

from . import registry as R

logger = logging.getLogger(__name__)

CMS_LEVELS = ('view', 'edit')


@dataclass
class Preset:
    code: str
    name_en: str
    name_ar: str = ''
    description: str = ''
    features: list = field(default_factory=list)     # feature keys or fnmatch patterns
    mode: str = 'cms'
    cms_level: str = 'view'
    pack_code: str = ''                               # only offered while this pack is enabled ('' = always)


PRESETS = {}


def register_preset(code, name_en, name_ar='', description='', features=(), mode='cms', cms_level='view',
                    pack_code=''):
    """Offer a ready-made package (used by content packs)."""
    PRESETS[code] = Preset(code=code, name_en=name_en, name_ar=name_ar, description=description,
                           features=list(features), mode=mode if mode in R.MODES else 'cms',
                           cms_level=cms_level if cms_level in CMS_LEVELS else 'view', pack_code=pack_code)
    return PRESETS[code]


def resolve(patterns):
    """Feature keys this installation has that the keys / patterns name (requirements added)."""
    keys = set()
    for p in patterns or ():
        if p in R.FEATURES:
            keys.add(p)
        elif any(ch in p for ch in '*?['):
            keys.update(k for k in R.FEATURES if fnmatch.fnmatchcase(k, p))
    from .service import expand_requires
    return expand_requires(keys)


def _features(row):
    f = row.get('features')
    if isinstance(f, str):
        try:
            f = json.loads(f or '[]')
        except ValueError:
            f = []
    return [k for k in (f or []) if k in R.FEATURES]


def _row(r):
    d = dict(r)
    d['features'] = _features(d)
    return d


def _offered_presets(db):
    try:
        from regcontrols.packs import discover, is_enabled
        discover()
    except Exception:
        return [p for p in PRESETS.values() if not p.pack_code]
    out = []
    for p in PRESETS.values():
        try:
            if not p.pack_code or is_enabled(p.pack_code, db):
                out.append(p)
        except Exception:
            db.rollback()
    return out


def install_presets(db=None, actor_id=None, pack_code=None):
    """Copy the templates of enabled packs (or of `pack_code`, while that pack is being enabled) that are not yet
    in the table. Never overwrites. Returns rows added."""
    db = db or get_db()
    added = 0
    offered = [p for p in PRESETS.values() if p.pack_code == pack_code] if pack_code else _offered_presets(db)
    for p in offered:
        try:
            if db.execute("SELECT 1 FROM access_packages WHERE preset_code = %s", (p.code,)).fetchone():
                continue
            feats = sorted(resolve(p.features))
            if not feats:
                continue
            db.execute("""INSERT INTO access_packages (name_en, name_ar, description, mode, cms_level, features,
                                                       preset_code, created_by, updated_by)
                          VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) ON CONFLICT (preset_code) DO NOTHING""",
                       (p.name_en, p.name_ar or None, p.description or None, p.mode, p.cms_level,
                        json.dumps(feats), p.code, actor_id, actor_id))
            added += 1
        except Exception:
            db.rollback()
            logger.warning('access packages: could not install template %s', p.code, exc_info=True)
            return added
    if added:
        db.commit()
    return added


def all_packages(db=None, active_only=False):
    db = db or get_db()
    try:
        sql = "SELECT * FROM access_packages" + (" WHERE is_active" if active_only else "") + " ORDER BY name_en"
        return [_row(r) for r in db.execute(sql).fetchall()]
    except Exception:
        db.rollback()            # table not migrated yet: no packages
        return []


def get(package_id, db=None):
    db = db or get_db()
    try:
        r = db.execute("SELECT * FROM access_packages WHERE id = %s", (package_id,)).fetchone()
    except Exception:
        db.rollback()
        return None
    return _row(r) if r else None


class PackageError(ValueError):
    pass


def save(data, actor_id=None, package_id=None, db=None):
    """Create or update a package from (name_en, name_ar, description, mode, cms_level, features, is_active)."""
    db = db or get_db()
    name = (data.get('name_en') or '').strip()[:120]
    if not name:
        raise PackageError('name')
    mode = data.get('mode') if data.get('mode') in R.MODES else 'cms'
    lvl = data.get('cms_level') if data.get('cms_level') in CMS_LEVELS else 'view'
    from .service import expand_requires
    feats = sorted(expand_requires(set(data.get('features') or ())))
    if mode == 'restricted':
        feats = [k for k in feats if R.FEATURES[k].module.workspace_ok and R.FEATURES[k].workspace]
    if not feats:
        raise PackageError('features')
    args = (name, (data.get('name_ar') or '').strip()[:120] or None, (data.get('description') or '').strip() or None,
            mode, lvl, json.dumps(feats), bool(data.get('is_active', True)), actor_id)
    if package_id:
        db.execute("""UPDATE access_packages SET name_en=%s, name_ar=%s, description=%s, mode=%s, cms_level=%s,
                             features=%s, is_active=%s, updated_by=%s, updated_at=now() WHERE id=%s""",
                   args + (package_id,))
        pid = package_id
    else:
        pid = db.execute("""INSERT INTO access_packages (name_en, name_ar, description, mode, cms_level, features,
                                                         is_active, updated_by, created_by)
                            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s) RETURNING id""", args + (actor_id,)).fetchone()['id']
    db.commit()
    _audit(actor_id, 'Update Access Package' if package_id else 'Create Access Package', pid, name)
    return pid


def delete(package_id, actor_id=None, db=None):
    """Users keep the access they were given; only the package goes."""
    db = db or get_db()
    p = get(package_id, db)
    if not p:
        return False
    db.execute("DELETE FROM access_packages WHERE id = %s", (package_id,))
    db.commit()
    _audit(actor_id, 'Delete Access Package', package_id, p['name_en'])
    return True


def apply_to(user, package, actor_id=None, extra=(), ip=None, db=None):
    """Save a user's access as the package (+ extra features). Returns (added, removed)."""
    from . import service as S
    granted = set(package['features']) | {k for k in extra if k in R.FEATURES}
    return S.save(user, package['mode'], granted, actor_id=actor_id, cms_level=package['cms_level'],
                  note=f"package: {package['name_en']}", ip=ip, db=db)


def label(p, lang='en'):
    return (p.get('name_ar') if str(lang).startswith('ar') and p.get('name_ar') else p.get('name_en')) or ''


def _audit(actor_id, action, pid, name):
    try:
        from models.audit import AuditLog
        AuditLog.log(actor_id, action, 'Admin', pid, name, None)
    except Exception:
        logger.warning('access packages: audit log failed', exc_info=True)
