"""The regulator page and its forms act on the period named in the request, never on another period
that happens to share its start date (a demo quarter inside the financial year)."""
from flask import Flask

from carbon import routes as R

PERIODS = {1: {'id': 1, 'label': 'FY', 'status': 'open'}, 2: {'id': 2, 'label': 'Q1', 'status': 'open'}}


def _fake_query(sql, args=(), one=False):
    if 'WHERE id = %s' in sql:
        row = PERIODS.get(args[0])
        return row if one else [row]
    return PERIODS[1] if one else [PERIODS[1]]          # the default: latest open period


def test_named_period_wins(monkeypatch):
    monkeypatch.setattr(R, 'query_db', _fake_query)
    app = Flask(__name__)
    with app.test_request_context('/carbon/fra?period=2'):
        assert R._current_period()['id'] == 2
    with app.test_request_context('/carbon/fra/status?period=2', method='POST', data={'fra_status': 'Submitted'}):
        assert R._current_period()['id'] == 2 and R._requested_period_id() == 2


def test_default_and_unknown_period(monkeypatch):
    monkeypatch.setattr(R, 'query_db', _fake_query)
    app = Flask(__name__)
    with app.test_request_context('/carbon/fra'):
        assert R._current_period()['id'] == 1
    with app.test_request_context('/carbon/fra?period=99'):
        assert R._current_period()['id'] == 1
    with app.test_request_context('/carbon/fra?period=abc'):
        assert R._current_period()['id'] == 1
