"""The instance superadmin manages users (sees Manage Users, resets passwords) but its own role is never
changed from the users page, and it is shown as Super Admin, not Employee."""
from pathlib import Path

from models.user import User

ROOT = Path(__file__).resolve().parents[2]


def _u(role):
    return User(1, 'a@example.org', 'x', 'A', 'B', role=role)


def test_superadmin_can_manage_users():
    assert _u('superadmin').can_manage_users()
    assert _u('admin').can_manage_users()
    assert not _u('employee').can_manage_users()
    assert not _u('manager').can_manage_users()


def test_users_list_never_offers_a_role_change_for_a_superadmin():
    html = (ROOT / 'templates/users/list.html').read_text(encoding='utf-8')
    assert "user.role != 'superadmin'" in html
    assert "Super Admin" in html


def test_update_role_refuses_a_superadmin_target():
    src = (ROOT / 'users/routes.py').read_text(encoding='utf-8')
    body = src.split("def update_role", 1)[1].split("\n@users_bp.route", 1)[0]
    assert "== 'superadmin'" in body and body.index("== 'superadmin'") < body.index("User.update_user")
