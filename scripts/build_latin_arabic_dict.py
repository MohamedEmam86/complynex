#!/usr/bin/env python3
# Copyright (c) 2026 ComplyNex (complynex.online) — All Rights Reserved.
"""Learn how Arabic name elements are written in Latin script, from records
that carry both forms: official sanctions lists (OFAC, UN, EU, OpenSanctions
— real-world transliterations) and the internal lists (original Arabic name +
its transliterations). Output: screening/data/latin_arabic_dict.json

    {"mohamed": [["محمد", 5120], ["محمود", 3]], ...}

Only single name ELEMENTS are stored (counts per element pair), never full
names. Rebuilt weekly so new list data keeps improving it — but the rebuilt
file is published only when it scores no worse than the live dictionary on
the names Gold Set (--no-gate skips that check).
"""
import collections
import json
import os
import subprocess
import sys
import time

BASE = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, BASE)
os.chdir(BASE)
import psycopg2  # noqa: E402
from config import Config  # noqa: E402
from screening.match_intel import tokens, is_arabic, _as_list, _uncomma, loose_ratio  # noqa: E402


def _plausible(lat, ar):
    """Could these two elements be the same name? Their consonant skeletons, with the sounds languages write
    differently merged (match_intel.loose_ratio), must be at least half alike. Keeps misaligned pairs (a list
    writing 'SURNAME Given' against an Arabic 'Given Surname') out of the dictionary: they taught it that
    SVYATENKO is يننا."""
    return loose_ratio(lat, ar) >= 0.5

OUT = os.path.join(BASE, 'screening', 'data', 'latin_arabic_dict.json')
STATUS = os.path.join(BASE, 'screening', 'data', 'latin_arabic_dict.status.json')


def main():
    pairs = collections.defaultdict(collections.Counter)
    conn = psycopg2.connect(**Config.POSTGRES_CONFIG)
    cur = conn.cursor('pairs')
    cur.itersize = 5000

    def learn(ar_name, lat_name, w=1):
        a, l = tokens(ar_name), tokens(_uncomma(lat_name))
        if not a or len(a) != len(l) or len(a) > 7:
            return
        # the Latin form may put the surname first: take the order in which most elements agree
        orders = [l] + ([l[1:] + l[:1], l[-1:] + l[:-1]] if len(l) > 1 else [])
        best = max(orders, key=lambda o: sum(_plausible(x, y) for x, y in zip(o, a)))
        for x, y in zip(best, a):
            if len(x) >= 2 and len(y) >= 2 and not is_arabic(x) and is_arabic(y) and _plausible(x, y):
                pairs[x][y] += w

    cur.execute("""SELECT full_name_arabic, full_name, aliases FROM screening_watchlist
                   WHERE is_active = 1 AND full_name_arabic ~ '[ء-ي]'
                     AND source NOT IN ('internal_blacklist', 'internal_pep')""")
    n = 0
    for ar, lat, aliases in cur:
        n += 1
        if lat and not is_arabic(lat):
            learn(ar, lat, 3)                       # official transliteration: strongest
        for al in _as_list(aliases)[:20]:
            if al and not is_arabic(al):
                learn(ar, al, 1)
    cur.close()
    cur = conn.cursor('internal')
    cur.itersize = 5000
    cur.execute("SELECT original_name, full_name, aliases FROM internal_blacklist WHERE original_name ~ '[ء-ي]'")
    for ar, lat, aliases in cur:
        n += 1
        if lat and not is_arabic(lat):
            learn(ar, lat, 1)
        for al in _as_list(aliases)[:30]:
            if al and not is_arabic(al):
                learn(ar, al, 1)
    out = {}
    for lat, c in pairs.items():
        total = sum(c.values())
        top = [[a, k] for a, k in c.most_common(6) if k >= 2 and k / total >= 0.03]
        if top:
            out[lat] = top
    os.makedirs(os.path.dirname(OUT), exist_ok=True)
    cand = OUT + '.candidate'
    with open(cand, 'w', encoding='utf-8') as f:
        json.dump(out, f, ensure_ascii=False)
    print(f'records read: {n:,}  latin elements learned: {len(out):,}  -> candidate {cand}')
    publish(cand, gated='--no-gate' not in sys.argv)


def _same(a, b):
    try:
        with open(a, 'rb') as x, open(b, 'rb') as y:
            return x.read() == y.read()
    except OSError:
        return False


def _status(**kw):
    kw['at'] = time.strftime('%Y-%m-%d %H:%M:%S')
    try:
        with open(STATUS, 'w', encoding='utf-8') as f:
            json.dump(kw, f, ensure_ascii=False, indent=1)
    except OSError:
        pass


def _evaluate(dict_path, out_json):
    """Names Gold Set scores with the given dictionary (fresh process: the dictionary is read once per process)."""
    env = dict(os.environ, CX_LATIN_DICT_PATH=dict_path)
    r = subprocess.run([sys.executable, os.path.join(BASE, 'scripts', 'gold_set_eval.py'), '--no-retrieval', '--no-save',
                        '--json-out', out_json], env=env, cwd=BASE, capture_output=True, text=True, timeout=1800)
    if r.returncode != 0 or not os.path.exists(out_json):
        raise RuntimeError('evaluation failed: ' + ' | '.join(((r.stderr or '') + (r.stdout or '')).strip().splitlines()[-5:]))
    with open(out_json, encoding='utf-8') as f:
        return json.load(f)


def compare(live, cand):
    """Problems where the candidate dictionary scores worse than the live one (category by category, holdout).
    Comparing with the LIVE dictionary — not the stored deploy baseline — means only the dictionary is judged:
    a threshold change or list-data drift cannot block every weekly rebuild."""
    out = []
    for c, lv in live['categories'].items():
        cv = cand['categories'].get(c)
        if cv is None:
            out.append(f'{c}: missing')
        elif cv['errors'] > lv['errors']:
            out.append(f"{c}: {lv['errors']} -> {cv['errors']} {'misses' if lv['type'] == 'positive' else 'false positives'}")
        elif lv.get('over_tier') is not None and (cv.get('over_tier') or 0) > lv['over_tier']:
            out.append(f"{c}: {lv['over_tier']} -> {cv['over_tier']} pairs above the LOW tier")
    for k in ('miss', 'fp', 'over'):
        if cand['holdout'].get(k, 0) > live['holdout'].get(k, 0):
            out.append(f"holdout {k}: {live['holdout'][k]} -> {cand['holdout'][k]}")
    return out


def publish(cand, gated=True):
    """The rebuilt dictionary goes live ONLY if it scores no worse than the live one on the names Gold Set: a weekly
    rebuild once made cross-script matching worse (Arabic query vs Latin listed name) and blocked the next deploy.
    Any failure of the check (crash, timeout) keeps the live dictionary. A rejected candidate is kept as .rejected."""
    if os.path.exists(OUT) and _same(cand, OUT):
        os.remove(cand)
        print('dictionary unchanged')
        _status(result='unchanged')
        return True
    if gated and os.path.exists(OUT):
        tmp_live, tmp_cand = OUT + '.eval_live.json', OUT + '.eval_cand.json'
        try:
            problems = compare(_evaluate(OUT, tmp_live), _evaluate(cand, tmp_cand))
        except Exception as ex:                       # timeout, crash: never publish blind
            problems = [f'check could not run: {type(ex).__name__}: {str(ex)[:300]}']
        finally:
            for t in (tmp_live, tmp_cand):
                if os.path.exists(t):
                    os.remove(t)
        if problems:
            os.replace(cand, OUT + '.rejected')
            print('DICTIONARY NOT PUBLISHED — the rebuilt dictionary scores worse than the live one:')
            print('\n'.join('  - ' + p for p in problems))
            prev = _read_status()
            _status(result='rejected', problems=problems,
                    rejected_in_a_row=(prev.get('rejected_in_a_row', 0) + 1) if prev.get('result') == 'rejected' else 1)
            return False
    os.replace(cand, OUT)
    print(f'dictionary published -> {OUT}')
    _status(result='published')
    return True


def _read_status():
    try:
        with open(STATUS, encoding='utf-8') as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


if __name__ == '__main__':
    main()
