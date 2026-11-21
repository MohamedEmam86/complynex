# =============================================================================
# Copyright (c) 2026 ComplyNex (complynex.online) — All Rights Reserved.
# =============================================================================
"""Client-site administrators: scope and "only what you have" rules (client_sites/org_routes.py)."""
import os
from types import SimpleNamespace as NS

import pytest

from client_sites import org_routes as O


@pytest.fixture(scope='module')
def app():
    from config import config
    old = os.environ.get('FLASK_ENV')
    if old not in config:
        os.environ['FLASK_ENV'] = 'development'
    try:
        from app import create_app
        a = create_app('development')
    finally:
        if old is None:
            os.environ.pop('FLASK_ENV', None)
        else:
            os.environ['FLASK_ENV'] = old
    a.config['TESTING'] = True
    return a


def _f(platform=False, workspace=True, ws_ok=True):
    return NS(platform=platform, workspace=workspace, module=NS(workspace_ok=ws_ok))


FEATURES = {
    'vessels.view': _f(), 'vessels.screen': _f(), 'dualuse.view': _f(),
    'vessels.lists': _f(platform=True), 'vessels.team': _f(workspace=False), 'portal.coi': _f(ws_ok=False),
    'site.users': _f(),
}


def test_grantable_is_only_own_workspace_features():
    got = O.grantable_for({'vessels.view', 'vessels.screen', 'vessels.lists', 'vessels.team', 'portal.coi',
                           'unknown.key'}, FEATURES)
    assert got == ['vessels.screen', 'vessels.view']


def test_site_users_is_never_given_by_a_site_admin():
    assert 'site.users' not in O.grantable_for({'vessels.view'}, FEATURES)
    assert 'site.users' not in O.grantable_for({'vessels.view', 'site.users'}, FEATURES)


def test_requests_outside_grantable_are_dropped():
    assert O.filter_requested(['vessels.view', 'aml.view', 'admin.users'], ['vessels.view']) == {'vessels.view'}
    assert O.filter_requested([], ['vessels.view']) == set()


def test_pages_are_registered_and_belong_to_the_feature(app):
    from access import registry as R
    if not R.is_built():
        R.build(app)
    eps = [e for e in app.view_functions if e.startswith('site_admin.')]
    assert set(eps) == {'site_admin.users', 'site_admin.user_new', 'site_admin.user_access', 'site_admin.user_active',
                        'site_admin.user_link'}
    for e in eps:
        assert R.feature_for(e) == 'site.users', e
    for e in eps:
        if e != 'site_admin.users':
            rule = next(r for r in app.url_map.iter_rules() if r.endpoint == e)
            assert rule.methods & {'POST'} and 'GET' not in rule.methods, e

