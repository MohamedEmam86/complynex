# =============================================================================
# Copyright (c) 2026 ComplyNex (complynex.online) — All Rights Reserved.
# =============================================================================
"""Platform owner's per-instance module switches and removing a user who still owns records."""
import json
import os

import pytest

from utils import instance_profile as IP


def test_disabled_keys_override_governance_modules(monkeypatch):
    monkeypatch.setenv(IP.ENV, 'governance')
    monkeypatch.setenv(IP.DISABLED_ENV, 'coi,portal.coi, admin ,bad key,;rm,policies.x')
    s = IP.spec()
    assert 'coi' not in s['modules'] and 'admin' in s['modules'] and 'general' in s['modules']
    assert 'policies' in s['modules']
    assert 'portal.coi' in s['features_off'] and 'policies.x' in s['features_off']
    assert all(' ' not in k and ';' not in k for k in s['features_off'])
    assert 'admin.instances' in s['features_off']
    monkeypatch.setenv(IP.DISABLED_ENV, 'admin.users,admin.audit,admin,general')
    s = IP.spec()
    assert 'admin.users' not in s['features_off'] and 'admin' in s['modules'] and 'general' in s['modules']
    monkeypatch.delenv(IP.DISABLED_ENV)
    assert IP.spec() is IP.PROFILES['governance']


def test_full_profile_ignores_disabled(monkeypatch):
    monkeypatch.delenv(IP.ENV, raising=False)
    monkeypatch.setenv(IP.DISABLED_ENV, 'governance')
    assert IP.is_full()


def test_form_to_disabled_and_write(tmp_path):
    from admin import instances as I
    mods = [{'key': 'admin', 'always': True, 'features': [{'key': 'admin.users'}]},
            {'key': 'coi', 'always': False, 'features': [{'key': 'coi.register'}]},
            {'key': 'policies', 'always': False, 'features': [{'key': 'policies.a'}, {'key': 'policies.b'}]}]
    off = I.disabled_from_form(['admin', 'admin.users', 'policies', 'policies.a'], mods)
    assert off == ['coi', 'policies.b']
    assert 'admin' not in I.disabled_from_form([], mods)
    I.write_wanted('msx', off, config_dir=str(tmp_path))
    assert json.load(open(tmp_path / 'msx.json')) == {'disabled': off}
    assert oct(os.stat(tmp_path / 'msx.json').st_mode & 0o777) == '0o640'
    assert I.wanted('msx', config_dir=str(tmp_path)) == off
    assert I.wanted('missing', config_dir=str(tmp_path)) == []


def test_summary_reads_root_file(tmp_path):
    from admin import instances as I
    (tmp_path / 'msx.summary.json').write_text(json.dumps({'health': '200', 'users': [{'email': 'a@b.c'}]}))
    assert I.summary('msx', summary_dir=str(tmp_path))['health'] == '200'
    assert I.summary('../etc', summary_dir=str(tmp_path)) == {}
    assert I.summary('nosuch', summary_dir=str(tmp_path)) == {}
    (tmp_path / 'bad.summary.json').write_text('{')
    assert I.summary('bad', summary_dir=str(tmp_path)) == {}


@pytest.mark.parametrize('table,col,move', [
    ('risks', 'risk_owner_id', True), ('incidents', 'assigned_to', True), ('policies', 'approver_id', False), ('cases', 'investigator_id', False),
    ('users', 'manager_id', True), ('policies', 'created_by', False), ('audit_logs', 'owner_id', False),
    ('risk_history', 'owner_id', False), ('user_access_grants', 'decided_by', False),
    ('login_attempts', 'user_id', False), ('documents', 'uploaded_by', False),
    ('audit_findings', 'responsible_person_id', True), ('ekyc_session', 'assigned_to', True), ('api_keys', 'owner_id', False)])
def test_ownership_columns(table, col, move):
    from admin.user_remove import is_ownership
    assert is_ownership(table, col) is move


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


def test_routes_registered_under_the_right_features(app):
    from access import registry as R
    if not R.is_built():
        R.build(app)
    assert R.feature_for('admin.user_removal_review') == 'admin.users'
    assert R.feature_for('admin.delete_user_transfer') == 'admin.users'
    assert R.feature_for('admin.instances') == 'admin.instances'
    assert R.feature_for('admin.instance_save') == 'admin.instances'
    rules = {r.endpoint: r.methods for r in app.url_map.iter_rules()}
    assert 'POST' in rules['admin.delete_user_transfer'] and 'POST' not in rules['admin.user_removal_review']
    assert rules['admin.instance_save'] >= {'POST'} and 'GET' not in rules['admin.instance_save']
