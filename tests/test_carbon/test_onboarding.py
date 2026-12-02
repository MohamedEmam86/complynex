"""Carbon first-time questions and the company result page: pure rules (carbon/onboarding.py, carbon/simple.py)
and the promise that the company screens carry no technical word."""
import pathlib
import re

import pytest

from carbon import onboarding as O
from carbon import simple as X
from carbon.service import CarbonError

ROOT = pathlib.Path(__file__).resolve().parents[2]
SIMPLE = ROOT / 'templates' / 'carbon' / 'simple'


def test_parse_branches_one_per_line_without_blanks_or_repeats():
    text = "  Head office \n\nNorth   branch\nnorth branch\nHEAD OFFICE\r\nWarehouse\n"
    assert O.parse_branches(text) == ['Head office', 'North branch', 'Warehouse']
    assert O.parse_branches('') == [] and O.parse_branches(None) == []
    assert len(O.parse_branches('x' * 500)[0]) == 200


def test_parse_branches_caps_the_number_at_a_time():
    assert len(O.parse_branches('\n'.join(f'Branch {i}' for i in range(O.MAX_BRANCHES)))) == O.MAX_BRANCHES
    with pytest.raises(CarbonError):
        O.parse_branches('\n'.join(f'Branch {i}' for i in range(O.MAX_BRANCHES + 1)))


def test_kinds_keep_only_known_kinds_from_json_or_list():
    assert X._kinds('["electricity", "fuel", "rocket"]') == ['electricity', 'fuel']
    assert X._kinds(['gas', 'ac']) == ['gas', 'ac']
    assert X._kinds('not json') == [] and X._kinds(None) == []
    assert set(X.MONTHLY_KINDS) < set(X.KINDS) and 'ac' not in X.MONTHLY_KINDS


def test_steps_and_choices_match_the_page():
    page = (SIMPLE / 'start.html').read_text(encoding='utf-8')
    for s in O.STEPS:
        assert f"step == '{s}'" in page or s == 'name'
    for k in O.SIZES:
        assert f"('{k}'," in page
    assert set(O.USE_KINDS) - {'unknown'} <= set(X.KINDS)


@pytest.mark.parametrize('name', ['start.html', 'results.html', 'board_pdf.html'])
def test_company_screens_carry_no_technical_word(name):
    strings = ' '.join(re.findall(r"_\('([^']*)'", (SIMPLE / name).read_text(encoding='utf-8')))
    for word in ('Scope', 'scope', 'tCO2e', 'CO2', 'factor', 'emission factor', 'GHG'):
        assert word not in strings, (name, word)


def test_new_pages_are_in_the_access_catalog():
    cat = (ROOT / 'access' / 'catalog.py').read_text(encoding='utf-8')
    for ep in ('carbon.simple_start', 'carbon.simple_results', 'carbon.simple_board'):
        assert f"'{ep}'" in cat


def test_pending_help_follows_the_answers(monkeypatch):
    monkeypatch.setattr(O, 'answers', lambda db=None: {'size': 'help', 'uses_unknown': ['North branch']})
    assert O.pending_help() == [('size', None), ('uses', 'North branch')]
    monkeypatch.setattr(O, 'answers', lambda db=None: {'size': 'above', 'uses_unknown': []})
    assert O.pending_help() == []


# ------------------------------------------------------------------ people: add a person from "who is responsible"
def test_person_email_check():
    for ok in ('ahmed@example.com', 'a.b-c+d@mail.example.co'):
        assert X._valid_email(ok), ok
    for bad in ('', 'ahmed', 'ahmed@', '@example.com', 'a b@example.com', 'x@example', 'a"b@example.com', 'x' * 250 + '@e.co'):
        assert not X._valid_email(bad), bad


def test_person_roles_are_carbon_company_features_only():
    # read from the catalogue's source: the registry is filled only once the app starts, so a test run on its own
    # would see it empty
    cat = (ROOT / 'access' / 'catalog.py').read_text(encoding='utf-8')
    declared = set(re.findall(r"F\('([a-z_.]+)'", cat)) | {f'{p}.{w}' for p in re.findall(r"pair\('([a-z_.]+)'", cat)
                                                            for w in ('view', 'manage')}
    for role, keys in X.PERSON_ROLES.items():
        for k in keys:
            assert k in declared, (role, k)
            assert k.startswith('carbon.simple'), (role, k)
    assert X.PERSON_ROLES['branch'] == ('carbon.simple.branch',)


def test_add_person_refuses_bad_input_before_touching_accounts(monkeypatch):
    import models.user as MU
    monkeypatch.setattr(MU.User, 'get_by_email', staticmethod(lambda e: None))
    monkeypatch.setattr(MU.User, 'create_user', staticmethod(lambda *a, **k: (_ for _ in ()).throw(AssertionError('created'))))
    by = type('U', (), {'id': 1})()
    for args in (('', 'X', 'a@example.com', 'branch'), ('Ali', '', 'nope', 'branch'), ('Ali', '', 'a@example.com', 'admin')):
        with pytest.raises(CarbonError):
            X.add_person(*args, by=by, period_id=1, db=object())


def test_people_page_offers_add_and_link_and_the_nav_tab():
    page = (SIMPLE / 'people.html').read_text(encoding='utf-8')
    assert "carbon.simple_people_add" in page and "carbon.simple_people_link" in page and 'data-cs-copy' in page
    assert "active == 'people'" in (SIMPLE / '_base.html').read_text(encoding='utf-8')
    cat = (ROOT / 'access' / 'catalog.py').read_text(encoding='utf-8')
    assert "'carbon.simple_people_add'" in cat and "'carbon.simple_people_link'" in cat
