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
Co-branded sign-in for a dedicated (secondary) instance: "ComplyNex for <organisation>" with the organisation's
logo, "powered by ComplyNex", Arabic / English — the same page a client site gets (client_sites/).

    sudo -u cx-<name> /var/www/complynex/venv/bin/python /var/www/complynex-<name>/scripts/instance/set_branding.py \
        --host <name>.complynex.online --name-en "..." --name-ar "..." --logo /path/logo.png \
        [--welcome-en "..."] [--welcome-ar "..."] [--default-mode cms]

Creates or updates (by host) the instance's client-site row: active, OPEN to all users (users bound to no site
sign in there; nobody has to be bound one by one), every access mode allowed, default mode cms. The logo is
checked and stored by client_sites.service.store_logo (PNG / JPEG / sanitised SVG, in the instance's uploads).
Runs with the instance's .env (the folder this script is in, or --root).
"""

import argparse
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def upsert(host, name_en, name_ar=None, welcome_en=None, welcome_ar=None, default_mode='cms', db=None):
    """Create or update the open site for host; returns (site_id, created). Needs an app context."""
    from client_sites import service as CS
    host = CS.normalise_host(host)
    if not CS.HOST_RE.match(host or ''):
        raise SystemExit(f'invalid host: {host!r}')
    if not (name_en or '').strip():
        raise SystemExit('--name-en is required')
    if default_mode not in CS.MODES:
        raise SystemExit(f'--default-mode must be one of {", ".join(CS.MODES)}')
    db = CS._db(db)
    row = db.execute('SELECT * FROM client_sites WHERE host = %s', (host,)).fetchone()
    data = {
        'host': host, 'name_en': name_en.strip()[:200], 'name_ar': (name_ar or '').strip()[:200] or None,
        'welcome_en': (welcome_en or '').strip()[:2000] or (row['welcome_en'] if row else None),
        'welcome_ar': (welcome_ar or '').strip()[:2000] or (row['welcome_ar'] if row else None),
        'allowed_access_modes': list(CS.MODES), 'default_access_mode': default_mode,
        'contact_email': row['contact_email'] if row else None,
        'default_daily_screening_limit': row['default_daily_screening_limit'] if row else None,
        'monthly_org_cap': row['monthly_org_cap'] if row else 0,
        'active': True, 'open_to_all_users': True,
    }
    site_id = CS.save_site(data, site_id=row['id'] if row else None, db=db)
    return site_id, row is None


def main(argv=None):
    ap = argparse.ArgumentParser(description='Co-branded sign-in page of a dedicated instance (open client site).')
    ap.add_argument('--host', required=True)
    ap.add_argument('--name-en', required=True)
    ap.add_argument('--name-ar', default=None)
    ap.add_argument('--logo', default=None, help='PNG, JPEG or SVG file')
    ap.add_argument('--welcome-en', default=None)
    ap.add_argument('--welcome-ar', default=None)
    ap.add_argument('--default-mode', default='cms')
    ap.add_argument('--root', default=ROOT, help='instance folder (default: the one this script is in)')
    a = ap.parse_args(argv)
    raw = None
    if a.logo:
        with open(a.logo, 'rb') as fh:            # read before anything changes
            raw = fh.read()
    root = os.path.abspath(a.root)
    os.chdir(root)
    sys.path.insert(0, root)
    from dotenv import load_dotenv
    load_dotenv(os.path.join(root, '.env'), override=True)
    import logging
    logging.disable(logging.WARNING)
    if not (os.environ.get('CX_INSTANCE_PROFILE') or '').strip():
        raise SystemExit('refused: this is not a secondary instance (CX_INSTANCE_PROFILE is not set in its .env)')
    from app import app           # the instance's application (app.py builds it on import)
    from client_sites import service as CS
    with app.test_request_context('/'):
        if CS.normalise_host(a.host) not in CS.main_hosts(app):
            raise SystemExit('refused: ' + a.host + ' is not one of the own hosts of this instance (MAIN_HOSTS / APP_URL)')
        if raw is not None:
            try:                                  # a bad logo changes nothing
                CS.check_logo(os.path.basename(a.logo), raw)
            except ValueError as e:
                raise SystemExit('logo refused: ' + CS.LOGO_ERRORS.get(str(e), (str(e),))[0])
        site_id, created = upsert(a.host, a.name_en, a.name_ar, a.welcome_en, a.welcome_ar, a.default_mode)
        if raw is not None:
            print('logo stored:', CS.store_logo(site_id, os.path.basename(a.logo), raw))
        CS.invalidate()
    print(('site created: ' if created else 'site updated: ') + f'#{site_id} {CS.normalise_host(a.host)} '
          '(open to all users, all access modes, active)')
    print('restart the instance so every worker picks it up at once (otherwise within a few seconds)')
    return 0


if __name__ == '__main__':
    sys.exit(main())
