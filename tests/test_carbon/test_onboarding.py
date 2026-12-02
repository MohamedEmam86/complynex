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
