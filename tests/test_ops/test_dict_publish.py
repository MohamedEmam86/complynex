"""The weekly Latin<->Arabic dictionary rebuild publishes only when the names Gold Set gate passes with it."""
import importlib.util
import json
import os
import types

import pytest

HERE = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


@pytest.fixture
def mod(tmp_path, monkeypatch):
    import sys
    fake = types.ModuleType('psycopg2')
    monkeypatch.setitem(sys.modules, 'psycopg2', sys.modules.get('psycopg2') or fake)
    spec = importlib.util.spec_from_file_location('bld', os.path.join(HERE, 'scripts', 'build_latin_arabic_dict.py'))
    m = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(m)
    os.chdir(HERE)
    monkeypatch.setattr(m, 'OUT', str(tmp_path / 'dict.json'))
    monkeypatch.setattr(m, 'STATUS', str(tmp_path / 'status.json'))
    return m


def _write(p, obj):
    with open(p, 'w', encoding='utf-8') as f:
        json.dump(obj, f)


def _res(misses):
    return {'categories': {'cross_egyptian_latin': {'type': 'positive', 'errors': misses}}, 'holdout': {'miss': 1, 'fp': 0, 'over': 0}}


def _gate(monkeypatch, m, live_misses, cand_misses, seen, fail=None):
    def run(cmd, env=None, **kw):
        path = env.get('CX_LATIN_DICT_PATH')
        seen.append(path)
        if fail:
            raise fail
        out = cmd[cmd.index('--json-out') + 1]
        _write(out, _res(cand_misses if path.endswith('.candidate') else live_misses))
        return types.SimpleNamespace(returncode=0, stdout='', stderr='')
    monkeypatch.setattr(m.subprocess, 'run', run)


def test_worse_candidate_keeps_the_live_dictionary(mod, monkeypatch):
    _write(mod.OUT, {'mohamed': [['محمد', 9]]})
    cand = mod.OUT + '.candidate'
    _write(cand, {'mohamed': [['محمود', 9]]})
    seen = []
    _gate(monkeypatch, mod, 3, 4, seen)
    assert mod.publish(cand) is False
    assert json.load(open(mod.OUT)) == {'mohamed': [['محمد', 9]]}
    assert os.path.exists(mod.OUT + '.rejected') and not os.path.exists(cand)
    assert seen == [mod.OUT, cand]                         # live and candidate both scored, each in its own process
    st = json.load(open(mod.STATUS))
    assert st['result'] == 'rejected' and any('cross_egyptian_latin: 3 -> 4' in p for p in st['problems'])
    _write(cand, {'mohamed': [['محمود', 8]]})
    assert mod.publish(cand) is False and json.load(open(mod.STATUS))['rejected_in_a_row'] == 2


def test_equal_or_better_candidate_is_published(mod, monkeypatch):
    _write(mod.OUT, {'a': [['ا', 2]]})
    cand = mod.OUT + '.candidate'
    _write(cand, {'b': [['ب', 2]]})
    _gate(monkeypatch, mod, 5, 5, [])
    assert mod.publish(cand) is True and json.load(open(mod.OUT)) == {'b': [['ب', 2]]}


def test_check_failure_never_publishes(mod, monkeypatch):
    import subprocess
    _write(mod.OUT, {'a': [['ا', 2]]})
    cand = mod.OUT + '.candidate'
    _write(cand, {'b': [['ب', 2]]})
    _gate(monkeypatch, mod, 0, 0, [], fail=subprocess.TimeoutExpired('gold', 1800))
    assert mod.publish(cand) is False and json.load(open(mod.OUT)) == {'a': [['ا', 2]]}
    assert 'TimeoutExpired' in json.load(open(mod.STATUS))['problems'][0]


def test_identical_and_first_build_need_no_gate(mod, monkeypatch):
    cand = mod.OUT + '.candidate'
    _write(cand, {'x': [['س', 2]]})
    monkeypatch.setattr(mod.subprocess, 'run', lambda *a, **k: pytest.fail('gate must not run'))
    assert mod.publish(cand) is True                       # no live file yet: first build
    _write(cand, {'x': [['س', 2]]})
    assert mod.publish(cand) is True and json.load(open(mod.STATUS))['result'] == 'unchanged'


# ---------------------------------------------------------------- stabilise (26 Nov 2026 regression)
def test_tie_keeps_the_current_first_form(mod):
    import collections
    live = {'gana': [['جانا', 5], ['جني', 4]]}
    new = {'gana': collections.Counter({'جني': 5, 'جانا': 5})}
    assert mod.stabilise(new, live)['gana'][0][0] == 'جانا'


def test_clear_lead_changes_the_first_form(mod):
    import collections
    live = {'gana': [['جانا', 5], ['جني', 4]]}
    assert mod.stabilise({'gana': collections.Counter({'جني': 9, 'جانا': 5})}, live)['gana'][0][0] == 'جني'
    assert mod.stabilise({'gana': collections.Counter({'جني': 7, 'جانا': 5})}, live)['gana'][0][0] == 'جانا'


def test_learned_pairs_are_not_forgotten_and_new_ones_added(mod):
    import collections
    live = {'ishmel': [['اسماعيل', 3]], 'mohamed': [['محمد', 100]]}
    new = {'mohamed': collections.Counter({'محمد': 104}), 'zeyad': collections.Counter({'زياد': 4})}
    out = mod.stabilise(new, live)
    assert out['ishmel'] == [['اسماعيل', 3]] and out['mohamed'] == [['محمد', 104]] and out['zeyad'] == [['زياد', 4]]


def test_filter_still_applies(mod):
    import collections
    out = mod.stabilise({'x': collections.Counter({'س': 200, 'ص': 1, 'ش': 2})}, {})
    assert out['x'] == [['س', 200]]          # 1 observation and below 3 % dropped
