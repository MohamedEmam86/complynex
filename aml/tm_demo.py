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
Demonstration data of a sector profile (aml/tm_profiles.Profile.demo): a handful of fictional customers and their
transactions, each story showing one of the sector's scenarios, so a trainer or a prospect can see how monitoring
works without real data.

* Everything is tagged: customer_reference 'DEMO-<PROFILE>-<ref>', transaction_reference 'DEMO-<PROFILE>-<n>',
  alert descriptions start with '[DEMO]'. Loading again first removes the previous demo of that profile (and only it).
* Dates are relative to today (days_ago); a date attribute given as a negative / zero integer means "that many days
  before the transaction".
* Alerts are raised with the sector's rules as they stand, approved or still pending (a pending rule is shown so the
  officer can see what it would catch before approving it); they are ordinary alerts in the queue, tagged [DEMO].
"""
import json
import logging
from datetime import datetime, timedelta

from aml import tm_engine as E
from aml import tm_profiles as TP

log = logging.getLogger(__name__)
TAG = '[DEMO] '


def _prefix(profile):
    return f'DEMO-{profile.code.upper()}-'


def remove(db, profile):
    """Delete this profile's demo customers, transactions, alerts and their case-register entries."""
    pre = _prefix(profile)
    cust_ids = [r['id'] for r in db.execute("SELECT id FROM customers WHERE customer_reference LIKE %s",
                                            (pre + '%',)).fetchall()]
    n_alerts = 0
    if cust_ids:
        alert_ids = [r['id'] for r in db.execute(
            "SELECT id FROM tm_alerts WHERE customer_id = ANY(%s) AND alert_description LIKE %s",
            (cust_ids, TAG + '%')).fetchall()]
        if alert_ids:
            db.execute("DELETE FROM cases WHERE source_table = 'tm_alerts' AND source_record_id = ANY(%s)", (alert_ids,))
            db.execute("DELETE FROM tm_alerts WHERE id = ANY(%s)", (alert_ids,))
            n_alerts = len(alert_ids)
    n_tx = db.execute("DELETE FROM transactions WHERE transaction_reference LIKE %s", (pre + '%',)).rowcount
    if cust_ids:
        db.execute("DELETE FROM customers WHERE id = ANY(%s)", (cust_ids,))
    db.commit()
    return {'customers': len(cust_ids), 'transactions': n_tx, 'alerts': n_alerts}


def _attrs(attrs, tx_day):
    out = {}
    for k, v in (attrs or {}).items():
        if isinstance(v, int) and not isinstance(v, bool) and v <= 0 and (k.endswith('_date')):
            out[k] = (tx_day + timedelta(days=v)).strftime('%Y-%m-%d')
        else:
            out[k] = v
    return out


def _rules(db, codes):
    """Newest version of each of these rule codes (in force, else pending)."""
    rows = db.execute("""SELECT DISTINCT ON (rule_code) * FROM tm_rules WHERE rule_code = ANY(%s)
                         ORDER BY rule_code, (is_active = 1 AND COALESCE(status, 'ACTIVE') = 'ACTIVE') DESC,
                                  version DESC NULLS LAST, id DESC""",
                      (list(codes),)).fetchall()
    return [dict(r) for r in rows]


def load(db, profile, user_id=None, now=None):
    """(Re)load the demo of a profile. Returns counts."""
    if not profile or not profile.demo:
        raise ValueError('no demo data for this profile')
    removed = remove(db, profile)
    pre = _prefix(profile)
    now = now or datetime.now().replace(second=0, microsecond=0)
    today = now.replace(hour=10, minute=0)
    ids = {}
    for c in profile.demo.get('customers', []):
        ctype = c.get('type') or 'INDIVIDUAL'
        row = db.execute("""INSERT INTO customers (customer_reference, customer_type, company_name, full_name, country,
                                                   status, risk_classification, onboarding_date, created_at, created_by)
                            VALUES (%s,%s,%s,%s,'Egypt','ACTIVE','MEDIUM',%s,%s,%s) RETURNING id""",
                         (pre + c['ref'], ctype, c['name'] if ctype != 'INDIVIDUAL' else '',
                          c['name'] if ctype == 'INDIVIDUAL' else '', (today - timedelta(days=400)).strftime('%Y-%m-%d'),
                          today.strftime('%Y-%m-%d'), user_id)).fetchone()
        ids[c['ref']] = row['id']
    tx_ids = []
    for i, t in enumerate(sorted(profile.demo.get('transactions', []), key=lambda x: -x['days_ago']), 1):
        day = today - timedelta(days=t['days_ago'])
        ts = day.replace(hour=t.get('hour', 10), minute=(i * 7) % 60)
        row = db.execute("""INSERT INTO transactions (transaction_reference, customer_id, transaction_date, transaction_type,
                                                      amount, currency, counterparty_name, counterparty_country,
                                                      created_by, attributes, sector_profile)
                            VALUES (%s,%s,%s,%s,%s,'EGP',%s,'Egypt',%s,%s,%s) RETURNING id""",
                         (f'{pre}{i:03d}', ids[t['customer']], ts.strftime('%Y-%m-%d %H:%M:%S'), t['type'], t['amount'],
                          t.get('counterparty_name'), user_id, json.dumps(_attrs(t.get('attrs'), day)),
                          profile.code)).fetchone()
        tx_ids.append(row['id'])
    db.commit()
    alerts = raise_alerts(db, profile, tx_ids)
    return {'removed': removed, 'customers': len(ids), 'transactions': len(tx_ids), 'alerts': alerts}


def raise_alerts(db, profile, tx_ids):
    """Run the sector's rules (from its pack) over the demo transactions; one alert per rule and customer."""
    from aml.tm_service import _TX_COLS, create_alert, get_customer
    E.ensure_packs_loaded()
    codes = [c for c in profile.rule_codes if c in E.RULE_SPECS]
    rules = _rules(db, codes)
    txs = [dict(r) for r in db.execute(f"SELECT {_TX_COLS} FROM transactions WHERE id = ANY(%s)", (tx_ids,)).fetchall()]
    hist = E.History(txs)
    ctx = E.Context(E.load_high_risk(db))
    seen, raised = set(), 0
    for tx in sorted(hist.txs, key=lambda x: (x['_ts'], x['id'])):
        cust = get_customer(db, tx['customer_id']) or {}
        for rule in rules:
            try:
                hit = E.evaluate(rule, tx, hist, cust, ctx)
            except Exception:
                log.exception('demo: rule %s failed', rule.get('rule_code'))
                continue
            if not hit or (rule['rule_code'], tx['customer_id']) in seen:
                continue
            seen.add((rule['rule_code'], tx['customer_id']))
            linked = [tx['id']] + [i for i in (hit.related_ids or []) if i]
            create_alert(db, rule, tx['customer_id'], tx['id'], TAG + hit.description, linked)
            raised += 1
    db.commit()
    return raised

