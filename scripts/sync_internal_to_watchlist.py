#!/usr/bin/env python3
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
Sync internal_blacklist and internal_pep to screening_watchlist
Runs hourly (deploy/systemd/complynex-internal-list-sync.timer) and after list edits in the UI.
"""
import os
import psycopg2
import psycopg2.errors
import hashlib
import re
import sys
import logging
from datetime import datetime

BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if BASE_DIR not in sys.path:
    sys.path.insert(0, BASE_DIR)
try:
    from dotenv import load_dotenv
    load_dotenv(os.path.join(BASE_DIR, '.env'))
except ImportError:
    pass
from config import Config

logging.basicConfig(level=logging.INFO, format='%(asctime)s %(levelname)s %(message)s')
logger = logging.getLogger(__name__)

# Single source of truth — this used to be a fully hardcoded literal dict
# (port=6432) that ignored the environment entirely, so it could never
# connect regardless of .env.
DB_CONFIG = dict(Config.POSTGRES_CONFIG)

def normalize_name(name):
    if not name:
        return ''
    n = name.upper().strip()
    n = re.sub(r'[^A-Z0-9\u0600-\u06FF\s]', ' ', n)
    return ' '.join(n.split())

def gen_source_id(prefix, name):
    h = hashlib.md5(name.strip().lower().encode()).hexdigest()
    return f"{prefix}-{h[:12].upper()}"

def normalize_entity_type(v):
    """INDIVIDUAL or ENTITY (legacy ORGANIZATION / case variants); default INDIVIDUAL."""
    from screening.internal_blacklist_service import normalize_entity_type as _n
    return _n(v) or 'INDIVIDUAL'


def _has_tenant_col(cur, table):
    cur.execute("""SELECT 1 FROM information_schema.columns
                   WHERE table_name = %s AND column_name = 'tenant_id'""", (table,))
    return cur.fetchone() is not None


def sync_table(cur, source_table, source_prefix, watchlist_source, now):
    # P6-3: once scripts/tenancy_sql.py has added tenant_id, each private-list copy carries
    # its tenant (and a tenant-specific source_id, so two tenants never share a row)
    tenancy_on = _has_tenant_col(cur, source_table) and _has_tenant_col(cur, 'screening_watchlist')
    cur.execute(f"""
        SELECT id, full_name, original_name, risk_level, category,
               entity_type, is_active, added_date, modified_date,
               date_of_birth, nationality, aliases, source_id,
               {'tenant_id' if tenancy_on else 'NULL'} AS tenant_id
        FROM {source_table}
        WHERE COALESCE(is_active, 1) != 0
    """)
    rows = cur.fetchall()
    from database.tenancy import private_source_id
    count = 0
    live_ids = set()
    for row in rows:
        (rid, full_name, orig_name, risk_level, category, entity_type,
         is_active, added_date, modified_date, dob, nationality,
         aliases, existing_sid, row_tenant) = row

        if not full_name:
            continue

        # Use existing valid source_id if present, else generate
        if existing_sid and existing_sid.startswith(f'{source_prefix}-'):
            sid = existing_sid
        else:
            sid = gen_source_id(source_prefix, full_name)
        sid = private_source_id(sid, row_tenant)

        name_norm = normalize_name(full_name)
        live_ids.add(sid)

        cur.execute(f"""
            INSERT INTO screening_watchlist (
                full_name, original_name, source, source_id, risk_level,
                list_type, entity_type, is_active, created_at, updated_at,
                last_updated, date_of_birth, nationality, aliases, name_normalized
            ) VALUES (%s,%s,%s,%s,%s,%s,%s,1,%s,%s,%s,%s,%s,%s,%s)
            ON CONFLICT (source, source_id) DO UPDATE SET
                full_name       = EXCLUDED.full_name,
                original_name   = EXCLUDED.original_name,
                risk_level      = EXCLUDED.risk_level,
                entity_type     = EXCLUDED.entity_type,
                name_normalized = EXCLUDED.name_normalized,
                aliases         = EXCLUDED.aliases,
                date_of_birth   = EXCLUDED.date_of_birth,
                nationality     = EXCLUDED.nationality,
                is_active       = 1,
                updated_at      = NOW()
            -- only touch rows that really changed, so the hourly run does not re-index everything.
            -- Aliases count: the spelling variants and transliterations added when a name is entered or edited
            -- must reach the screened copy, not only the first version of it.
            WHERE (screening_watchlist.full_name, screening_watchlist.original_name, screening_watchlist.risk_level,
                   screening_watchlist.entity_type, screening_watchlist.name_normalized, screening_watchlist.is_active,
                   screening_watchlist.aliases::text, screening_watchlist.date_of_birth::text,
                   screening_watchlist.nationality::text)
                  IS DISTINCT FROM
                  (EXCLUDED.full_name, EXCLUDED.original_name, EXCLUDED.risk_level,
                   EXCLUDED.entity_type, EXCLUDED.name_normalized, 1,
                   EXCLUDED.aliases::text, EXCLUDED.date_of_birth::text, EXCLUDED.nationality::text)
        """, (full_name, orig_name or full_name, watchlist_source, sid,
              risk_level or 'HIGH', category or source_prefix,
              normalize_entity_type(entity_type),
              str(added_date or now), str(modified_date or now),
              str(modified_date or now), dob, nationality, aliases, name_norm))
        if tenancy_on:
            cur.execute("UPDATE screening_watchlist SET tenant_id = %s WHERE source = %s AND source_id = %s "
                        "AND tenant_id IS DISTINCT FROM %s",
                        (row_tenant, watchlist_source, sid, row_tenant))
        count += 1

    # Mark inactive: watchlist copies that no longer have an active source row at all
    # (entry deleted, deactivated or renamed). Guard: never on an empty source read.
    if live_ids:
        cur.execute("""
            UPDATE screening_watchlist SET is_active = 0, updated_at = NOW()
            WHERE source = %s AND is_active = 1 AND NOT (source_id = ANY(%s))
        """, (watchlist_source, list(live_ids)))
        if cur.rowcount:
            logger.info(f'{watchlist_source}: {cur.rowcount} stale watchlist copies deactivated')

    # Mark inactive: watchlist rows whose source entry is now is_active=0
    cur.execute(f"""
        UPDATE screening_watchlist w SET is_active = 0
        WHERE w.source = %s
        AND EXISTS (
            SELECT 1 FROM {source_table} b
            WHERE b.source_id = w.source_id
            AND COALESCE(b.is_active, 1) = 0
        )
    """, (watchlist_source,))

    return count

def sync_internal_lists():
    try:
        conn = psycopg2.connect(**DB_CONFIG)
        cur = conn.cursor()
        # one sync at a time (hourly timer and UI-triggered runs): the lock is taken before the
        # source tables are read, so a run never deactivates a row another run just wrote
        cur.execute("SET lock_timeout = '30s'")
        try:
            cur.execute("SELECT pg_advisory_xact_lock(hashtext('internal_list_sync'))")
        except psycopg2.errors.LockNotAvailable:
            conn.rollback()
            logger.info('Another internal-list sync is running; skipped (the next run will catch up).')
            return True
        cur.execute("SET lock_timeout = 0")
        now = datetime.now().strftime('%Y-%m-%d %H:%M:%S')

        logger.info('Syncing internal_blacklist...')
        bl_count = sync_table(cur, 'internal_blacklist', 'IBL',
                               'internal_blacklist', now)

        logger.info('Syncing internal_pep...')
        pep_count = sync_table(cur, 'internal_pep', 'IPEP',
                                'internal_pep', now)

        conn.commit()
        cur.close()
        conn.close()
        logger.info(f'Sync complete — Blacklist: {bl_count}, PEP: {pep_count}')
        return True

    except Exception as e:
        logger.error(f'Sync failed: {e}')
        import traceback; traceback.print_exc()
        return False

if __name__ == '__main__':
    success = sync_internal_lists()
    sys.exit(0 if success else 1)
