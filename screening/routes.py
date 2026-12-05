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

from extensions import csrf, limiter
from flask_babel import gettext
from flask import Blueprint, render_template, request, jsonify, flash, redirect, url_for, current_app, send_file, Response
import requests
from flask_login import login_required, current_user
from utils.decorators import permission_required
import os
import sys
import json
import csv
import io
from datetime import datetime
import threading
import uuid
import time
import socket
import ipaddress
from urllib.parse import urlparse
import concurrent.futures
from screening.multi_source_screener import MultiSourceScreener
from screening.transaction_analyzer import TransactionAnalyzer
from screening.reporting_service import ReportingService
from database.db import get_db, query_db, execute_db
import logging

logger = logging.getLogger(__name__)

# App root, resolved dynamically instead of hardcoded, so subprocess calls
# and sys.path tricks below work regardless of where this deployment lives
# (was hardcoded to /opt/complynex, which was the Hostinger deployment path
# and silently broke several admin actions — sync-to-watchlist, scrape-all,
# adverse media subprocess — after the Contabo migration moved the app to
# /var/www/complynex without anyone touching this file).
BASE_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

screening_bp = Blueprint('screening', __name__, template_folder='templates')


@screening_bp.app_template_filter('scr_label')
def _scr_label_filter(value, kind='status'):
    from screening.labels import label
    return label(value, kind)


from screening.limits import DailyLimitReached as _DailyLimitReached  # noqa: E402


@screening_bp.app_errorhandler(_DailyLimitReached)
def _daily_limit_reached(e):
    """Any screening module: the daily limit is reached -> a clear bilingual message, nothing screened."""
    from flask_babel import get_locale
    lang = str(get_locale() or 'en')[:2]
    msg = e.message(lang)
    try:
        from models.audit import AuditLog
        AuditLog.log(getattr(current_user, 'id', None), 'Screening Limit Reached', 'Screening', None,
                     f'limit {e.limit}, used {e.used}, requested {e.wanted}: {request.path[:120]}', request.remote_addr)
    except Exception:
        pass
    wants_json = (request.is_json or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
                  or request.accept_mimetypes.best == 'application/json' or '/api/' in request.path)
    if wants_json:
        return jsonify({'success': False, 'error': getattr(e, 'code', 'daily_limit_reached'), 'message': msg,
                        'message_en': e.message('en'), 'message_ar': e.message('ar'),
                        'limit': e.limit, 'used': e.used, 'remaining': e.remaining}), 429
    flash(msg, 'danger')
    ref = request.referrer or ''
    return redirect(ref if ref.startswith(request.host_url) else url_for('index'))


@screening_bp.app_template_global('screenings_left')
def _screenings_left():
    """Screenings the signed-in user may still run today (None = unlimited) — shown before a bulk run."""
    try:
        from screening.limits import remaining
        return remaining(current_user) if getattr(current_user, 'is_authenticated', False) else None
    except Exception:
        return None


@screening_bp.app_template_global('list_display_groups')
def _list_display_groups():
    from screening import list_display as LD
    o = LD.overrides(force=True)
    return [{'code': g, 'help': LD.GROUP_HELP.get(g, ''), 'en_default': en, 'ar_default': ar,
             'en_override': (o.get(g) or {}).get('en', ''), 'ar_override': (o.get(g) or {}).get('ar', '')}
            for g, (en, ar) in LD.GROUPS.items()]


@screening_bp.route('/list-display-names', methods=['POST'])
@login_required
def list_display_names():
    """The platform superadmin names the list groups users see (display only, audited)."""
    from flask import abort
    from screening import list_display as LD
    if getattr(current_user, 'role', '') != 'superadmin':
        abort(403)
    values = {g: {'en': request.form.get(f'en__{g}', ''), 'ar': request.form.get(f'ar__{g}', '')} for g in LD.GROUPS}
    clean = LD.save_overrides(values, current_user.id)
    try:
        from models.audit import AuditLog
        AuditLog.log(current_user.id, 'Update List Display Names', 'Screening', None,
                     json.dumps(clean, ensure_ascii=False)[:1000], request.remote_addr)
    except Exception:
        pass
    flash(gettext('The list names users see were saved.'), 'success')
    return redirect(url_for('screening.data_sources'))


@screening_bp.route('/lists/status')
@login_required
@permission_required('screening', level='view')
def lists_status():
    """Lists status for clients: the lists we screen against under our names, their size, last update and
    freshness (the 'Lists searched' panel data) — no provider, publisher, URL or file."""
    from screening import result_view as rv
    rows = []
    now = datetime.utcnow()
    for r in rv.coverage(names=True) or []:
        r = dict(r)
        upd, age = r.get('updated'), None
        try:
            d = upd if isinstance(upd, datetime) else (datetime.fromisoformat(str(upd)[:19]) if upd else None)
            if d is not None:
                age = max(0, (now - d.replace(tzinfo=None)).days)
        except Exception:
            age = None
        r['age_days'] = age
        rows.append(r)
    return render_template('screening/lists_status.html', rows=rows)


@screening_bp.app_template_global('local_category')
def _local_category(raw):
    """A local list's category (often a sheet name): generic for everyone but the platform superadmin."""
    from screening import source_mask as SM
    return raw if SM.can_see_sources() else SM.public_category(raw)


@screening_bp.app_template_global('list_name')
def _list_name(m=None, source=None, dataset=None, list_type=None):
    """{{ list_name(hit) }}: the list a record comes from under our names (screening.list_display); the
    platform superadmin sees the real list."""
    from screening import list_display as LD
    from screening.result_view import source_label
    m = m if isinstance(m, dict) else {'source': m if m is not None else source, 'dataset': dataset,
                                       'list_type': list_type}
    if LD.can_see_sources():
        return source_label(m)
    return LD.display(m.get('source') or m.get('list_source'), m.get('dataset'), m.get('list_type'))


@screening_bp.app_template_global('profile_url')
def _profile_url(rid, source=None, record=None, ref=None):
    """Link to a listed record's profile: an opaque reference, never the internal source code.
    ``ref`` is a 'SOURCE:record' pair (grouped hits)."""
    from screening import list_display as LD
    if ref and not source and ':' in str(ref):
        source, record = str(ref).split(':', 1)
    tok = LD.profile_ref(source, record)
    return url_for('screening.match_profile', rid=rid, p=tok) if tok else ''


def _is_safe_external_url(url):
    """Reject URLs that could be used for SSRF against internal infrastructure —
    only plain http(s) URLs that resolve to a public IP address are allowed.
    Used before the server itself makes an outbound request to an
    admin-configured screening data-source URL (validate/auto-scrape), so a
    source pointed at localhost/RFC1918/link-local/cloud-metadata addresses
    can't be used to probe or reach internal services."""
    try:
        parsed = urlparse(url)
    except Exception:
        return False, "Malformed URL"
    if parsed.scheme not in ('http', 'https'):
        return False, "Only http/https URLs are allowed"
    hostname = parsed.hostname
    if not hostname:
        return False, "URL has no hostname"
    try:
        addrinfo = socket.getaddrinfo(hostname, None)
    except socket.gaierror:
        return False, "Could not resolve hostname"
    for family, _type, _proto, _canon, sockaddr in addrinfo:
        ip = ipaddress.ip_address(sockaddr[0])
        if (ip.is_private or ip.is_loopback or ip.is_link_local
                or ip.is_reserved or ip.is_multicast or ip.is_unspecified):
            return False, f"URL resolves to a non-public address ({ip}) — not allowed"
    return True, None

from config import get_config

# Lazy-load engine on first use to avoid OOM at startup
_env_config = get_config()
_db_config = {'database': getattr(_env_config, 'DATABASE', 'complynex.db')}
_engine_instance = None

def get_engine():
    """Lazy-load the screening engine on first use to save memory at startup."""
    global _engine_instance
    if _engine_instance is None:
        print("[STARTUP] Loading screening engine and ML model...")
        _engine_instance = MultiSourceScreener(db_config=_db_config, cache_config=None, ml_threshold=0.75)
        print("[STARTUP] Engine ready.")
    return _engine_instance


# DB-backed task status (works across multiple gunicorn workers)
TASK_STATUS = {}  # kept for legacy compatibility only

def _get_task_db_conn():
    import psycopg2
    from config import get_config
    cfg = get_config()
    return psycopg2.connect(**cfg.POSTGRES_CONFIG)

def update_task_status(task_id, status, message=None, progress=None, total=None, result=None):
    try:
        import json
        conn = _get_task_db_conn()
        cur = conn.cursor()
        cur.execute("""
            INSERT INTO screening_tasks (task_id, status, message, progress, total, result, updated_at)
            VALUES (%s, %s, %s, %s, %s, %s, NOW())
            ON CONFLICT (task_id) DO UPDATE SET
                status = EXCLUDED.status,
                message = COALESCE(EXCLUDED.message, screening_tasks.message),
                progress = COALESCE(EXCLUDED.progress, screening_tasks.progress),
                total = COALESCE(EXCLUDED.total, screening_tasks.total),
                result = COALESCE(EXCLUDED.result, screening_tasks.result),
                updated_at = NOW()
        """, (task_id, status, message, progress, total,
                json.dumps(result, default=str) if result else None))
        conn.commit()
        cur.close()
        conn.close()
    except Exception as e:
        if task_id not in TASK_STATUS:
            TASK_STATUS[task_id] = {}
        TASK_STATUS[task_id].update({'status': status, 'message': message,
            'progress': progress, 'total': total, 'result': result})


def cleanup_old_tasks():
    # Remove tasks older than 1 hour
    now = time.time()
    to_remove = []
    for tid, info in TASK_STATUS.items():
        if now - info.get('created_at', 0) > 3600:
            to_remove.append(tid)
    for tid in to_remove:
        del TASK_STATUS[tid]

def run_async_import(task_id, file_path, source_key):
    try:
        cleanup_old_tasks()
        update_task_status(task_id, 'processing', 'Initializing import...', 0, 0)
        
        # Add scripts dir to path
        scripts_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'scripts')
        if scripts_dir not in sys.path:
            sys.path.append(scripts_dir)
            
        stats = {}
        result_msg = ""
        
        if source_key == 'internal_pep':
            from screening.internal_pep_service import InternalPEPService
            import csv, openpyxl

            update_task_status(task_id, 'processing', 'Reading PEP file...', 10, 100)
            service = InternalPEPService()
            rows = []
            if file_path.endswith('.csv'):
                with open(file_path, newline='', encoding='utf-8-sig') as f:
                    rows = list(csv.DictReader(f))
            else:
                wb = openpyxl.load_workbook(file_path, data_only=True)
                ws = wb.active
                headers = [str(c.value).strip().lower().replace(' ', '_') for c in next(ws.iter_rows(min_row=1, max_row=1))]
                for row in ws.iter_rows(min_row=2, values_only=True):
                    rows.append(dict(zip(headers, row)))

            added = skipped = 0
            update_task_status(task_id, 'processing', 'Importing PEP records...', 30, 100)
            for row in rows:
                name = str(row.get('full_name') or row.get('name') or '').strip()
                if not name or len(name) < 2:
                    skipped += 1
                    continue
                try:
                    service.add_entry({
                        'full_name': name,
                        'original_name': row.get('original_name') or row.get('arabic_name') or name,
                        'entity_type': row.get('entity_type', 'INDIVIDUAL'),
                        'national_id': row.get('national_id') or row.get('id_number'),
                        'nationality': row.get('nationality') or row.get('country'),
                        'reason': row.get('reason') or 'PEP - Bulk Import',
                        'risk_level': row.get('risk_level', 'HIGH'),
                        'category': row.get('category'),
                        'position': row.get('position'),
                        'notes': row.get('notes'),
                    }, user_id=1)
                    added += 1
                except Exception as e:
                    skipped += 1
            stats = {'added': added, 'skipped': skipped, 'source': 'internal_pep'}
            result_msg = f"Internal PEP Import complete: {added} added, {skipped} skipped"

            # Without this, InternalPEPService.add_entry() rows land in
            # internal_pep but never reach screening_watchlist — nothing
            # else copies them over, so they'd never be screenable.
            update_task_status(task_id, 'processing', 'Syncing to watchlist...', 80, 100)
            import subprocess
            sync_result = subprocess.run([
                sys.executable,
                os.path.join(BASE_DIR, 'scripts', 'sync_internal_to_watchlist.py')
            ], capture_output=True, text=True, timeout=120)
            if sync_result.returncode != 0:
                logger.error(f"sync_internal_to_watchlist failed: {sync_result.stderr[-500:]}")

        elif source_key == 'internal_blacklist':
            from screening.internal_upload_handler import handle_internal_upload
            
            update_task_status(task_id, 'processing', 'Reading blacklist file...', 10, 100)
            stats = handle_internal_upload(file_path, source_key)
            update_task_status(task_id, 'processing', 'Syncing to watchlist...', 80, 100)
            
            # Auto-sync to screening_watchlist
            import subprocess
            subprocess.run([
                sys.executable,
                os.path.join(BASE_DIR, 'scripts', 'sync_internal_to_watchlist.py')
            ], capture_output=True, timeout=120)

            result_msg = f"Custom Import complete: {stats.get('added', 0)} added, {stats.get('updated', 0)} updated"
            
        else:
            # Use Standard Sanctions Importer
            from import_sanctions_file import import_sanctions_file
            
            def progress_callback(stage, data):
                if stage == 'parsing':
                    update_task_status(task_id, 'processing', data.get('message', 'Parsing file...'))
                elif stage == 'starting_import':
                    update_task_status(task_id, 'processing', 'Starting validation...', 0, data.get('total', 0))
                elif stage == 'importing':
                    update_task_status(task_id, 'processing', f"Imported {data.get('processed')} of {data.get('total')}", 
                                      data.get('processed'), data.get('total'))

            # Run the import with callback
            stats = import_sanctions_file(file_path, source_key, progress_callback=progress_callback)
            result_msg = f"Import successful: {stats.get('added', 0)} added, {stats.get('updated', 0)} updated"
        

        # --- AUDIT LOGGING (INJECTED) ---
        try:
            # Removed web-only get_db
            from datetime import datetime
            db_conn = _get_task_db_conn()
            now_str = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
            
            # Identify if it was a file upload or an automated web scrape
            u_type = 'AUTO_SCRAPE' if 'source_url' in locals() else 'FILE_IMPORT'
            
            db_conn.cursor().execute('''
                INSERT INTO data_update_audit_log 
                (update_type, initiated_by, total_sources, records_added, records_updated, 
                 records_unchanged, errors_count, status, started_at, completed_at, duration_seconds, notes)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ''', (
                u_type, 1, 1, 
                stats.get('added', 0), stats.get('updated', 0), 0, 0, 
                'COMPLETED', now_str, now_str, 0, source_key
            ))
            if hasattr(db_conn, 'commit'):
                db_conn.commit()
        except Exception as e:
            current_app.logger.error(f"Audit log receipt error: {e}")
        # --- END AUDIT LOGGING ---

        trigger_es_incremental_sync()

        update_task_status(task_id, 'completed', result_msg, result={
            'success': True,
            'source': stats.get('source', source_key),
            'added': stats.get('added', 0),
            'updated': stats.get('updated', 0),
            'total': stats.get('total_processed', 0),
            'message': result_msg
        })
        
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        print(f"\n🚨 FATAL SCRAPER ERROR ({source_key}):\n{error_details}\n")
        logger.error(f"Scraper failed for {source_key}: {e}")
        traceback.print_exc()
        update_task_status(task_id, 'failed', str(e))
    finally:
        # Clean up temp file
        try:
            if os.path.exists(file_path):
                os.remove(file_path)
        except: pass

def run_async_auto_scrape(task_id, source_name, source_url, source_key):
    import fcntl as _fcntl_guard
    _lock_fh_guard = open(f"/tmp/bpay_scrape_{source_key}.lock", "w")
    try:
        _fcntl_guard.flock(_lock_fh_guard, _fcntl_guard.LOCK_EX | _fcntl_guard.LOCK_NB)
    except OSError:
        _lock_fh_guard.close()
        logger.warning(f"Scrape already running for {source_key}, task {task_id} skipped")
        update_task_status(task_id, 'SKIPPED', f'Another scrape is already running for {source_key}')
        return
    """Background task to download and import a source file."""
    try:
        cleanup_old_tasks()

        safe, err = _is_safe_external_url(source_url)
        if not safe:
            logger.warning(f"Blocked SSRF-unsafe source_url for {source_key}: {err}")
            update_task_status(task_id, 'FAILED', f'Refusing to fetch source URL: {err}')
            return

        update_task_status(task_id, 'processing', f'Connecting to {source_name}...', 10, 100)

        # Download the file with increased timeout and realistic headers
        headers = {
            'User-Agent': 'Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36',
            'Accept': 'text/html,application/xhtml+xml,application/xml;q=0.9,image/avif,image/webp,image/apng,*/*;q=0.8,application/signed-exchange;v=b3;q=0.7',
            'Accept-Language': 'en-US,en;q=0.9',
            'Cache-Control': 'no-cache',
            'Pragma': 'no-cache'
        }
        
        max_retries = 3
        response = None
        last_error = None
        
        for attempt in range(max_retries):
            try:
                update_task_status(task_id, 'processing', f'Attempt {attempt+1} to connect to {source_name}...', 10 + attempt*5, 100)
                response = requests.get(source_url, stream=True, timeout=120, headers=headers)
                response.raise_for_status()
                break
            except Exception as e:
                last_error = e
                if attempt < max_retries - 1:
                    time.sleep(2)
                    continue
                raise e
        
        update_task_status(task_id, 'processing', f'Downloading data from {source_name}...', 30, 100)
        
        # Determine extension from content-type or URL
        content_type = response.headers.get('content-type', '').lower()
        ext = '.xml'
        if 'json' in content_type or source_url.lower().endswith('.json'): 
            ext = '.json'
        elif 'excel' in content_type or 'spreadsheet' in content_type or source_url.lower().endswith('.xlsx'): 
            ext = '.xlsx'
        
        upload_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'uploads')
        os.makedirs(upload_dir, exist_ok=True)
        timestamp = __import__('datetime').datetime.now().strftime('%Y%m%d_%H%M%S')
        file_path = os.path.join(upload_dir, f"{source_key}_auto_{timestamp}{ext}")
        
        with open(file_path, 'wb') as f:
            for chunk in response.iter_content(chunk_size=8192):
                f.write(chunk)
        
        update_task_status(task_id, 'processing', f'Saving file...', 50, 100)
        
        # Validate isn't HTML
        try:
            with open(file_path, 'r', encoding='utf-8', errors='replace') as check:
                first_line = check.readline(200).strip()
            if first_line.lower().startswith('<!doctype') or first_line.lower().startswith('<html'):
                os.remove(file_path)
                raise ValueError("Source URL returned an HTML page instead of data. Please verify the URL.")
        except UnicodeDecodeError:
            # If it's binary (like Excel), it's not HTML, so we proceed
            pass
            
        update_task_status(task_id, 'processing', f'Parsing and importing...', 70, 100)
        
        # Import using the file importer
        scripts_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'scripts')
        if scripts_dir not in sys.path: 
            sys.path.append(scripts_dir)
        
        from import_sanctions_file import import_sanctions_file
        
        def progress_callback(stage, data):
            if stage == 'importing':
                # Map 0-100% of import to 70-95% of task progress
                processed = data.get('processed', 0)
                total = data.get('total', 1)
                pct = 70 + (processed / total * 25)
                update_task_status(task_id, 'processing', f"Importing: {processed} records", int(pct), 100)
            elif stage == 'parsing':
                update_task_status(task_id, 'processing', data.get('message', 'Parsing...'), 60, 100)
        
        stats = import_sanctions_file(file_path, source_key, progress_callback=progress_callback)
        result_msg = f"Import complete: {stats.get('added', 0)} added, {stats.get('updated', 0)} updated"
        

        # --- AUDIT LOGGING (INJECTED) ---
        try:
            # Removed web-only get_db
            from datetime import datetime
            db_conn = _get_task_db_conn()
            now_str = datetime.utcnow().strftime('%Y-%m-%d %H:%M:%S')
            
            # Identify if it was a file upload or an automated web scrape
            u_type = 'AUTO_SCRAPE' if 'source_url' in locals() else 'FILE_IMPORT'
            
            db_conn.cursor().execute('''
                INSERT INTO data_update_audit_log 
                (update_type, initiated_by, total_sources, records_added, records_updated, 
                 records_unchanged, errors_count, status, started_at, completed_at, duration_seconds, notes)
                VALUES (%s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s, %s)
            ''', (
                u_type, 1, 1, 
                stats.get('added', 0), stats.get('updated', 0), 0, 0, 
                'COMPLETED', now_str, now_str, 0, source_key
            ))
            if hasattr(db_conn, 'commit'):
                db_conn.commit()
        except Exception as e:
            current_app.logger.error(f"Audit log receipt error: {e}")
        # --- END AUDIT LOGGING ---

        trigger_es_incremental_sync()

        update_task_status(task_id, 'completed', result_msg, result={
            'success': True,
            'added': stats.get('added', 0),
            'updated': stats.get('updated', 0),
            'total': stats.get('total_processed', 0),
            'message': result_msg
        })
        
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        print(f"\n🚨 FATAL SCRAPER ERROR ({source_key}):\n{error_details}\n")
        logger.error(f"Scraper failed for {source_key}: {e}")
        traceback.print_exc()
        update_task_status(task_id, 'failed', str(e))
    finally:
        # File cleanup is optional here as it's in uploads, but we could remove it 
        # if we want to save space. For now keep it for auditing.
        pass

def get_param_style():
    """Return SQL parameter style based on DB type."""
    return "%s" if current_app.config.get('DB_TYPE', 'sqlite') == 'postgresql' else "%s"

def trigger_es_incremental_sync():
    """
    Run after a successful Postgres sync so new/updated watchlist rows are
    actually searchable — previously nothing ever called this (no cron, no
    systemd timer, no in-app trigger existed), so synced rows could sit in
    Postgres indefinitely without reaching Elasticsearch. Runs as a
    subprocess (not an in-process import) so an ES/network hiccup here can
    never break the sync that already committed to Postgres; failures are
    logged, not swallowed.
    """
    from utils.demo import is_demo
    if is_demo():
        return
    from screening.es_client import es_write_allowed
    ok, why = es_write_allowed()
    if not ok:
        logger.error(f"ES incremental sync not started: {why}")
        return
    try:
        import subprocess
        base_dir = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        result = subprocess.run(
            [sys.executable, os.path.join(base_dir, 'scripts', 'es_incremental_sync.py')],
            capture_output=True, text=True, timeout=300
        )
        if result.returncode != 0:
            logger.error(f"ES incremental sync failed (rc={result.returncode}): {result.stderr[-500:]}")
        else:
            logger.info("ES incremental sync completed after source update.")
    except Exception as e:
        logger.error(f"Could not trigger ES incremental sync: {e}")

def run_async_scrape(task_id, script_path, arg_source, no_limit=False):
    try:
        cleanup_old_tasks()
        update_task_status(task_id, 'processing', 'Starting scraper...', 0, 100)
        
        # Build arguments
        cmd = [sys.executable, '-u', script_path, '--source', arg_source]
        if no_limit:
            cmd.append('--no-limit')
        
        # Run script with unbuffered output
        import subprocess
        process = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            bufsize=1,
            universal_newlines=True
        )
        
        # Monitor output
        while True:
            output = process.stdout.readline()
            if output == '' and process.poll() is not None:
                break
            if output:
                line = output.strip()
                if line.startswith('PROGRESS:'):
                    try:
                        p = int(line.split(':')[1].strip())
                        update_task_status(task_id, 'processing', progress=p)
                    except: pass
                elif line.startswith('STATUS:'):
                    msg = line.split(':', 1)[1].strip()
                    update_task_status(task_id, 'processing', message=msg)
                    
        rc = process.poll()
        if rc != 0:
            err = process.stderr.read()
            raise Exception(f"Script failed (exit {rc}): {err}")
            
        update_task_status(task_id, 'completed', 'Scraping completed successfully.', 100, 100, result={'success': True})
        
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        print(f"\n🚨 FATAL SCRAPER ERROR ({arg_source}):\n{error_details}\n")
        logger.error(f"Scraper failed for {arg_source}: {e}")
        traceback.print_exc()
        update_task_status(task_id, 'failed', str(e))

@screening_bp.route('/')
@login_required
def screening_index():
    return redirect(url_for('screening.dashboard'))
    return redirect(url_for('screening.dashboard'))

@screening_bp.route('/dashboard')
@login_required
@permission_required('screening')
def dashboard():
    # Statistics
    stats = query_db("""
        SELECT 
            COUNT(*) as total_screenings,
            SUM(CASE WHEN screening_result = 'CONFIRMED_HIT' THEN 1 ELSE 0 END) as confirmed_hits,
            SUM(CASE WHEN screening_result = 'POTENTIAL_MATCH' THEN 1 ELSE 0 END) as potential_matches,
            SUM(CASE WHEN screening_result = 'CLEAR' THEN 1 ELSE 0 END) as clear_results,
            SUM(CASE WHEN screening_result = 'INCOMPLETE' THEN 1 ELSE 0 END) as incomplete_results
        FROM screening_results
    """, one=True)
    
    # Recent screenings
    recent_screenings = query_db("SELECT * FROM screening_results ORDER BY created_at DESC LIMIT 10")
    
    # Watchlist stats
    # Was a COUNT over 2.77M rows on every page load (2.2s). Indexed and now
    # cached for an hour — the watchlist syncs monthly.
    from screening.cache import watchlist_stats as _wl_stats
    _wls = _wl_stats()
    watchlist_count_res = {'count': _wls['count']}
    watchlist_count = watchlist_count_res['count'] if watchlist_count_res else 0
    
    # MAX(last_updated) was a 5.5s scan; indexed and served from the same
    
    # cached payload as the count above.
    
    last_update_res = {'last': _wls['last_updated']}
    last_update = last_update_res['last'] if last_update_res else None

    # Per-source list freshness (2026-07-21, screening Rec #1/#4): surfaces
    # how old each sanctions source is, with staleness badges, so nobody has
    # to query the database to know whether screening data is current.
    source_freshness = []
    try:
        # one source of truth for list freshness (P2-7): version in force, last good
        # update, allowed age per list, failed / blocked updates shown red
        from screening import list_versions as _LV
        _rows = _LV.cached_freshness()
        for _r in _rows:
            source_freshness.append({
                'name': _r['name'], 'source': _r['source'],
                'last': str(_r['last_ok'])[:16] if _r['last_ok'] else 'Never',
                'age_h': round(_r['age_hours']) if _r['age_hours'] is not None else None,
                'max_h': _r['max_age_hours'], 'version': _r['version_no'],
                'status': {'green': 'fresh', 'amber': 'stale'}.get(_r['state'], _r['problem'] or 'critical'),
                'badge': {'green': 'success', 'amber': 'warning'}.get(_r['state'], 'danger'),
                'failures': _r.get('failures') or 0, 'records': _r['records'] or 0,
            })
    except Exception as _e:
        logger.warning(f"source freshness panel failed: {_e}")
    from screening import list_display as _LD
    if source_freshness and not _LD.can_see_sources():
        # one row per list under our names (the worst state of its sources), no versions or providers
        _rank = {'danger': 0, 'warning': 1, 'success': 2}
        _grp = {}
        for _s in source_freshness:
            _n = _LD.display(_s['source'])
            _o = _grp.get(_n)
            if _o is None:
                _grp[_n] = dict(_s, name=_n, source=None, version=None)
                continue
            _o['failures'] += _s['failures']
            _o['records'] += _s['records']
            if _rank.get(_s['badge'], 2) < _rank.get(_o['badge'], 2):
                _o.update(status=_s['status'], badge=_s['badge'], last=_s['last'], age_h=_s['age_h'], max_h=_s['max_h'])
        source_freshness = list(_grp.values())

    return render_template('screening/dashboard.html',
                          stats=stats,
                          recent_screenings=recent_screenings,
                          watchlist_count=watchlist_count,
                          last_update=last_update,
                          source_freshness=source_freshness,
                          open_alerts=(query_db("SELECT COUNT(*) AS c FROM aml_alerts WHERE alert_status='OPEN'", one=True) or {'c': 0})['c'])

@screening_bp.route('/screen', methods=['GET', 'POST'])
@limiter.limit('60 per minute')
@login_required
@permission_required('screening', level='view')
def manual_screen():
    if request.method == 'POST':
        name = request.form.get('name')
        dob = request.form.get('dob')
        country = request.form.get('country')
        gender = request.form.get('gender')
        entity_type = request.form.get('entity_type', 'INDIVIDUAL')
        national_id = request.form.get('national_id')
        employer = request.form.get('employer')
        
        if not name or not name.strip():
            flash(gettext('Name is required'), 'error')
            return redirect(url_for('screening.manual_screen'))

        # Server-side validation: entity type, threshold range, DOB, national ID.
        from screening.input_validation import validate_screen_inputs
        errors, cleaned = validate_screen_inputs(entity_type, request.form.get('threshold'),
                                                 dob, national_id, country, _=gettext)
        if errors:
            for err in errors:
                flash(err, 'error')
            return redirect(url_for('screening.manual_screen'))
        entity_type = cleaned['entity_type']
        slider_val = cleaned['threshold']
        formatted_dob = cleaned['dob']
        dob = formatted_dob.isoformat() if formatted_dob else None
        national_id = cleaned['national_id']

        from screening.limits import consume as _consume_limit
        _consume_limit(1, 'name')            # daily screening limit (refused with a message when reached)
        engine = get_engine()
        engine.active_threshold = slider_val
        
        # Also persist the slider val to DB as the last used generic threshold
        try:
            param = get_param_style()
            execute_db(f"UPDATE screening_config SET config_value = {param}, updated_at = CURRENT_TIMESTAMP WHERE config_key = 'screening_threshold'", (str(slider_val),))
        except Exception:
            pass
            
        result = engine.screen_person(
            name=name,
            date_of_birth=formatted_dob,
            nationality=country,
            entity_type=entity_type,
            national_id=national_id,
            employer=employer
        )
        # engine.close()  # REMOVED: singleton must not be closed per-request
        pass
        
        # Save result
        # HARDENED + UNIFIED (2026-07-20, Task #69): route through
        # _save_screening_result() instead of a standalone screening_results
        # -only INSERT. See module-level note above for why: this is what
        # makes a manual screening actually show up in the real History page
        # (/screening/history-full reads screening_history, not
        # screening_results) and what generates a compliance queue entry for
        # high-risk manual matches. Retried once and logged loudly on
        # failure - never silently drop a completed screening decision.
        import time
        t_db = time.time()

        write_ok = False
        history_id = result_id = None
        for attempt in (1, 2):
            try:
                history_id, result_id = _save_screening_result(
                    return_ids=True,
                    name=name,
                    entity_type=entity_type,
                    dob=dob,
                    nationality=country,
                    source_module='Manual Ad-Hoc',
                    source_record_id=None,
                    result=result,
                    user_id=current_user.id,
                    screening_type='MANUAL',
                    inputs={'national_id': national_id, 'employer': employer, 'gender': gender,
                            'threshold': slider_val}
                )
                write_ok = True
                break
            except Exception as e:
                logger.error(
                    f"[SCREENING WRITE FAILURE] attempt {attempt}/2 for name={name!r} "
                    f"user_id={current_user.id}: {e}", exc_info=True
                )
                if attempt == 1:
                    time.sleep(0.3)

        if not write_ok:
            logger.error(
                f"[SCREENING WRITE FAILURE] GIVING UP after 2 attempts for name={name!r} "
                f"user_id={current_user.id}. Screening result was computed "
                f"(screening_result={result.get('screening_result')}, "
                f"total_matches={result.get('total_matches')}) but NOT persisted."
            )
            flash(
                'Your screening completed but could not be saved due to a temporary '
                'database issue. Please try again - if this keeps happening, contact support.',
                'error'
            )
            return redirect(url_for('screening.manual_screen'))

        # view_result() keys off the screening_results id (not
        # screening_history's - independent sequences). Use the id returned by
        # the INSERT itself: re-reading "the latest row" could pick up the
        # previous subject's result (e.g. two rows with the same created_at).
        if not result_id:
            logger.error(
                f"[SCREENING WRITE FAILURE] _save_screening_result() reported success "
                f"(history_id={history_id}) but no screening_results row found on "
                f"readback for name={name!r} user_id={current_user.id}"
            )
            flash(gettext('Your screening was saved but could not be located. Please check History.'), 'error')
            return redirect(url_for('screening.screening_history_full'))

        logger.info(f"[TIMER] DB write: {round((time.time()-t_db)*1000)}ms (history_id={history_id})")

        return redirect(url_for('screening.view_result', id=result_id))

    # Fetch current threshold for UI slider
    try:
        threshold_res = query_db("SELECT config_value FROM screening_config WHERE config_key = 'screening_threshold'", one=True)
        current_threshold = int(threshold_res['config_value']) if threshold_res else 55
    except Exception:
        current_threshold = 55
        
    from screening.input_quality import MESSAGES as _IQ_MESSAGES
    return render_template('screening/manual_screen.html', current_threshold=current_threshold,
                           iq_messages={k: {'level': v[0], 'en': v[1], 'ar': v[2]}
                                        for k, v in _IQ_MESSAGES.items()})

@screening_bp.route('/result/<int:id>')
@login_required
@permission_required('screening')
def view_result(id):
    param = get_param_style()
    # Resolve the two accountability roles to real people: who ran the
    # screening (created_by) and who adjudicated it (resolved_by). Both were
    # already stored but never surfaced anywhere in the UI.
    result = query_db(f"""
        SELECT r.*,
               TRIM(COALESCE(cu.first_name,'') || ' ' || COALESCE(cu.last_name,'')) AS screened_by_name,
               cu.email AS screened_by_email,
               TRIM(COALESCE(rv.first_name,'') || ' ' || COALESCE(rv.last_name,'')) AS resolved_by_name,
               rv.email AS resolved_by_email
          FROM screening_results r
          LEFT JOIN users cu ON r.created_by = cu.id
          LEFT JOIN users rv ON r.resolved_by = rv.id
         WHERE r.id = {param}
    """, (id,), one=True)
    
    if not result:
        flash(gettext('Screening result not found'), 'error')
        return redirect(url_for('screening.dashboard'))
        
    matches = json.loads(result['matches']) if isinstance(result['matches'], str) else result['matches']
    # local / internal lists: a generic category instead of the sheet / file / dataset (superadmin: real)
    from screening.source_mask import mask_matches as _mask_matches
    matches = _mask_matches(matches)

    # Ensure matches are always strictly sorted by match_score descending
    if matches:
        matches = sorted(matches, key=lambda x: x.get('match_score', 0) if isinstance(x, dict) else 0, reverse=True)
        # Safely parse nested json strings for properties and details
        for m in matches:
            if isinstance(m, dict):
                for field in ['properties', 'details']:
                    val = m.get(field)
                    if isinstance(val, str):
                        try:
                            m[field] = json.loads(val)
                        except json.JSONDecodeError:
                            m[field] = {}
    
    # Classify matches here, not in the template. A PEP requires enhanced due
    # diligence; a sanctions hit requires blocking. Presenting one as the other
    # misstates the obligation, so this must be testable code, not substring
    # tests inside Jinja.
    from screening.match_classifier import split_matches
    sanction_matches, pep_matches, other_matches = split_matches(matches)

    # Parse adverse_media in Python instead of template
    adverse_hits = []
    if result['adverse_media']:
        if isinstance(result['adverse_media'], str):
            try:
                adverse_hits = json.loads(result['adverse_media'])
            except json.JSONDecodeError:
                adverse_hits = []
        else:
            adverse_hits = result['adverse_media']
            
    # Explicitly sort adverse hits by risk score (if available) or date
    if adverse_hits:
        adverse_hits = sorted(
            adverse_hits, 
            key=lambda x: (x.get('risk_score', 0), x.get('published', '') or ''), 
            reverse=True
        )
            
    adverse_media_count = len(adverse_hits)
    
    # Degraded-search warning (2026-07-21, Rec #2): if this screening ran
    # while Elasticsearch was failing, recall used the weaker trigram-only
    # fallback. Say so explicitly so the analyst knows to re-screen.
    try:
        if ('search_degraded' in result.keys()) and result['search_degraded']:
            flash(gettext('Warning: this screening ran in DEGRADED search mode (primary search engine was unavailable). Recall quality was reduced - re-screen this name to be safe.'), 'warning')
    except Exception:
        pass

    if result:
        from models.audit import AuditLog
        from flask import request
        from flask_login import current_user
        AuditLog.log(current_user.id, 'Screening', 'Screening', None,
            f"Screened: {result.get('entity_name', 'Unknown')} — Result: {result.get('screening_result','UNKNOWN')}", request.remote_addr)
    # Analyst view: verdict, per-hit evidence, list coverage, news coverage
    from screening import result_view as rv
    inputs = {}
    try:
        md = result.get('match_details')
        md = json.loads(md) if isinstance(md, str) and md else (md or {})
        inputs = md.get('inputs') or {}
    except Exception:
        inputs = {}
    inputs.setdefault('dob', result.get('screened_dob'))
    am_summary = {}
    try:
        input_warnings = [w for w in (md.get('input_warnings') or []) if isinstance(w, dict)]
    except Exception:
        input_warnings = []
    # P4-1: sources that were unavailable during this screening (stored with the result)
    try:
        incomplete_reasons = [w for w in (md.get('incomplete_reasons') or []) if isinstance(w, dict)]
        coverage_warnings = [w for w in (md.get('coverage_warnings') or []) if isinstance(w, dict)]
    except Exception:
        incomplete_reasons, coverage_warnings = [], []
    if not incomplete_reasons and result.get('screening_result') == 'INCOMPLETE':
        incomplete_reasons = [{'code': 'unknown', 'en': 'A source was unavailable during this screening.',
                               'ar': 'مصدر ماكانش متاح وقت الفحص.'}]
    try:
        am_summary = json.loads(result['adverse_media_summary']) if isinstance(result['adverse_media_summary'], str) \
            else (result['adverse_media_summary'] or {})
    except Exception:
        am_summary = {}
    s_views = [rv.match_view(m, 'SANCTIONS', inputs) for m in sanction_matches if isinstance(m, dict)]
    p_views = [rv.match_view(m, 'PEP', inputs) for m in pep_matches if isinstance(m, dict)]
    o_views = [rv.match_view(m, 'OTHER', inputs) for m in other_matches if isinstance(m, dict)]
    verdict = rv.overall(s_views, p_views, o_views, am_summary, adverse_hits, incomplete=incomplete_reasons)
    # P2-6, display only: a hit grouped under a better hit of the same person and kind is shown
    # inside that card (the stored matches, queue rows and counts keep every hit)
    from screening.entity_links import fold_views
    _tot = (len(s_views), len(p_views), len(o_views))
    s_views, p_views, o_views = fold_views(s_views), fold_views(p_views), fold_views(o_views)
    fold_counts = {'S': (_tot[0], _tot[0] - len(s_views)), 'P': (_tot[1], _tot[1] - len(p_views)),
                   'O': (_tot[2], _tot[2] - len(o_views))}
    return render_template('screening/screening_result.html', result=result, matches=matches,
                           adverse_hits=adverse_hits, adverse_media_count=adverse_media_count,
                           sanction_matches=sanction_matches, pep_matches=pep_matches,
                           other_matches=other_matches,
                           s_views=s_views, p_views=p_views, o_views=o_views, verdict=verdict,
                           fold_counts=fold_counts,
                           inputs=inputs, input_warnings=input_warnings,
                           incomplete_reasons=incomplete_reasons, coverage_warnings=coverage_warnings,
                           am=rv.adverse_view(am_summary, adverse_hits),
                           coverage=rv.coverage(at=result.get('created_at')),
                           decisions=CL.decision_history('result', id),
                           pending=CL.pending_request('result', id),
                           can_approve=CL.can_approve(current_user),
                           g10_parties=_g10_parties(id),
                           **_p4_result_extras(md if isinstance(md, dict) else {}, matches))


def _p4_result_extras(md, matches):
    """P4-5 (p4-evidence): hits not raised because cleared earlier, and why others came back."""
    cleared = [c for c in (md.get('cleared_matches') or []) if isinstance(c, dict)]
    returned = []
    for m in (matches or []):
        c = m.get('clearance') if isinstance(m, dict) else None
        if isinstance(c, dict) and c.get('state') and c.get('state') != 'cleared':
            returned.append({'name': m.get('full_name') or m.get('watchlist_name_ar'), 'state': c.get('state'),
                             'by': c.get('by'), 'at': c.get('at')})
    return {'cleared_hits': cleared, 'returned_hits': returned}

@screening_bp.route('/result/<int:rid>/profile')
@login_required
@permission_required('screening', level='view')
def match_profile(rid):
    from flask import abort
    """Match profile (BIO) of one hit: the listed record read live, compared with the customer."""
    import psycopg2
    import psycopg2.extras
    from screening import profile_view as pv
    from screening import result_view as rv
    from screening import entity_links as EL
    from config import Config
    from screening import list_display as _LD
    if request.args.get('p'):
        src, rec = _LD.resolve_profile_ref(request.args.get('p'))
        if not src:
            abort(404)
    else:
        src, rec = request.args.get('src', ''), request.args.get('rec', '')
        if src and not _LD.can_see_sources():
            # old links: the same record under an opaque reference (no internal source code in the URL)
            return redirect(url_for('screening.match_profile', rid=rid, p=_LD.profile_ref(src, rec)))
    result = query_db(f"SELECT * FROM screening_results WHERE id = {get_param_style()}", (rid,), one=True)
    if not result:
        flash(gettext('Screening result not found'), 'error')
        return redirect(url_for('screening.dashboard'))
    matches_all = result['matches']
    matches_all = json.loads(matches_all) if isinstance(matches_all, str) else (matches_all or [])

    def _key(x):
        s = str(x.get('source') or '')
        return (s.upper(), str(x.get('entity_id') if s.upper().startswith('INTERNAL') else x.get('id')))
    hit_keys = {_key(x) for x in matches_all if isinstance(x, dict)}
    conn = psycopg2.connect(**Config.POSTGRES_CONFIG, cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur = conn.cursor()
        if (src.upper(), str(rec)) not in hit_keys and not current_user.is_admin():
            # a related record (same name on another list) of one of this result's hits is allowed
            allowed = False
            for hs, hr in list(hit_keys)[:20]:
                t0, r0 = pv.load_record(cur, hs, hr)
                if r0 and any((('INTERNAL_BLACKLIST' if x['table'] == 'internal_blacklist' else str(x.get('source') or '').upper()),
                               str(x['id'])) == (src.upper(), str(rec)) for x in pv.related(cur, t0, r0)):
                    allowed = True
                    break
                # P2-6: another record of the same linked person
                if r0 and any((str(x.get('source') or '').upper(), str(x['watchlist_id'])) == (src.upper(), str(rec))
                              for x in EL.members(cur, t0, r0)[0]
                              if not str(x.get('source') or '').lower().startswith('internal')):
                    allowed = True
                    break
                # G13: a relative / close associate (or the PEP) linked to one of the hits
                if r0:
                    from screening import pep_relations as _PR
                    if any((str(x.get('other_source') or '').upper(), str(x.get('other_watchlist_id'))) == (src.upper(), str(rec))
                           for x in _PR.for_record(cur, r0)):
                        allowed = True
                        break
            if not allowed:
                abort(404)
        table, row = pv.load_record(cur, src, rec)
        if not row:
            flash(gettext('The listed record is no longer available.'), 'warning')
            return redirect(url_for('screening.view_result', id=rid))
        rel = pv.related(cur, table, row)
        group, group_diffs = EL.members(cur, table, row)
        from screening import pep_relations as _PR
        pep_rel = _PR.for_record(cur, row) if table == 'screening_watchlist' else []
    finally:
        conn.close()
    from screening import source_mask as _SM
    if table != 'screening_watchlist' or _SM.is_local(row):      # local list: no sheet / file / dataset for clients
        row = _SM.mask_match(dict(row, source=row.get('source') or table))
        group = _SM.mask_matches(group) if isinstance(group, list) else group
    rel = _SM.mask_tree(rel) if isinstance(rel, (list, dict)) else rel
    p = pv.build(table, row, rel, labels={k.lower(): v for k, v in rv.SOURCE_LABEL.items()})
    matches = result['matches']
    matches = json.loads(matches) if isinstance(matches, str) else (matches or [])

    def _ref(x):
        return str(x.get('entity_id') if str(x.get('source') or '').upper().startswith('INTERNAL') else x.get('id'))
    m = next((x for x in matches if isinstance(x, dict) and _ref(x) == str(rec)
              and str(x.get('source') or '').upper() == src.upper()), None)
    inputs = {}
    try:
        md = result.get('match_details')
        md = json.loads(md) if isinstance(md, str) and md else (md or {})
        inputs = md.get('inputs') or {}
    except Exception:
        inputs = {}
    inputs.setdefault('dob', result.get('screened_dob'))
    v, extra_rows = None, []
    if m:
        kind = 'PEP' if 'PEP' in str(m.get('list_type') or m.get('source') or '').upper() else 'SANCTIONS'
        v = rv.match_view(m, kind, inputs)

        def _row(label, mine, theirs):
            if not mine and not theirs:
                return None
            if mine and theirs:
                st = 'match' if str(mine).strip().lower() in str(theirs).strip().lower() else 'conflict'
            else:
                st = 'missing'
            return {'label': label, 'screened': mine or '—', 'listed': theirs or '—', 'state': st}
        extra_rows = [r for r in (
            _row('Gender', inputs.get('gender'), p['identity']['gender']),
            _row('Place of birth', inputs.get('place_of_birth'), p['identity']['place_of_birth']),
        ) if r]
    try:
        from models.audit import AuditLog
        AuditLog.log(current_user.id, 'Screening', 'Match profile', rid,
                     f'Viewed the profile of {table}#{row.get("id")}', request.remote_addr)
    except Exception:
        pass
    for g in group:
        g['label'] = rv.SOURCE_LABEL.get(str(g.get('source') or '').lower(), g.get('label'))
    # our list names for everyone but the platform superadmin (screening.list_display): no provider,
    # publisher, dataset code or official-profile link
    from screening import list_display as _LD
    if not _LD.can_see_sources():
        lst = dict(p.get('listing') or {})
        src_ = row.get('source') or table
        lst['source_label'] = _LD.display(src_, row.get('dataset'), row.get('list_type'))
        lst['dataset'] = _LD.category(dict(row, source=src_))
        lst['source_url'] = None
        if isinstance(lst.get('nature'), dict):
            from screening import list_category as _lc
            lst['nature'] = _lc.nature(row, with_source=False) or lst['nature']
        p = dict(p, listing=lst, related=[dict(r, label=_LD.display(r.get('source'), r.get('dataset')), dataset=None)
                                          for r in (p.get('related') or []) if isinstance(r, dict)])
        for g in group:
            g['label'] = _LD.display(g.get('source'), g.get('dataset'), g.get('list_type'))
            g['dataset'] = None
    return render_template('screening/match_profile.html', result=result, p=p, v=v, extra_rows=extra_rows,
                           group=group, group_diffs=group_diffs, pep_rel=pep_rel,
                           pep_rel_record=row if table == 'screening_watchlist' else None,
                           pep_rel_hits=[{'id': x.get('id'), 'name': x.get('matched_name') or x.get('full_name') or x.get('name'),
                                          'source': x.get('source')} for x in matches
                                         if isinstance(x, dict) and x.get('id')
                                         and not str(x.get('source') or '').upper().startswith('INTERNAL')
                                         and str(x.get('id')) != str(row.get('id'))][:30],
                           can_unlink=current_user.is_admin() or CL.can_approve(current_user))


@screening_bp.route('/entity-links/<int:wid>/unlink', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def entity_unlink(wid):
    """P2-6: MLRO takes one record out of its linked group (audited; the next rebuild respects it)."""
    import psycopg2
    from config import Config
    from screening import entity_links as EL
    from flask import abort
    rid = request.form.get('rid', type=int)
    if not (current_user.is_admin() or CL.can_approve(current_user)):
        abort(403)
    result = query_db(f"SELECT matches FROM screening_results WHERE id = {get_param_style()}", (rid,), one=True) if rid else None
    if not result:
        abort(403)
    matches = result['matches']
    matches = json.loads(matches) if isinstance(matches, str) else (matches or [])
    reason = (request.form.get('reason') or '').strip()
    conn = psycopg2.connect(**Config.POSTGRES_CONFIG)
    try:
        # only a record linked to a hit of THIS result can be unlinked from its page
        allowed = EL.cluster_ids_of_hits(conn.cursor(), matches)
        conn.rollback()
        EL.unlink(conn, wid, current_user.id, reason, allowed_clusters=allowed, ip_address=request.remote_addr)
        flash(gettext('The record was taken out of the group. The next rebuild will not link it again.'), 'success')
    except PermissionError:
        conn.close()
        abort(403)
    except ValueError as e:
        flash(gettext(str(e)), 'error')
    except Exception as e:
        current_app.logger.error(f'entity unlink failed: {e}')
        flash(gettext('The record could not be unlinked.'), 'error')
    finally:
        if not conn.closed:
            conn.close()
    return redirect(url_for('screening.view_result', id=rid))


@screening_bp.route('/history')
@login_required
@permission_required('screening', level='view')
def history():
    page = request.args.get('page', 1, type=int)
    per_page = 20
    offset = (page - 1) * per_page
    
    param = get_param_style()
    if current_app.config.get('DB_TYPE') == 'postgresql':
        screenings = query_db("SELECT * FROM screening_results ORDER BY created_at DESC LIMIT %s OFFSET %s", (per_page, offset))
    else:
        screenings = query_db("SELECT * FROM screening_results ORDER BY created_at DESC LIMIT %s OFFSET %s", (per_page, offset))
    
    return render_template('screening/history.html', screenings=screenings, page=page)

THRESHOLD_FORM = {'low': 'low_match_threshold', 'potential': 'potential_match_threshold',
                  'confirmed': 'confirmed_hit_threshold'}
ENGINE_FIXED_KEYS = {'confirmed_hit_threshold', 'potential_match_threshold', 'low_match_threshold',
                     'threshold_change_reason', 'action',
                     'fuzzy_ratio_weight', 'jaro_winkler_weight', 'phonetic_weight', 'partial_ratio_weight',
                     'exact_match_favoritism', 'dob_exact_match_bonus', 'nationality_bonus', 'dob_mismatch_penalty'}


@screening_bp.route('/config', methods=['GET', 'POST'])
@login_required
@permission_required('screening', level='view')
def config():
    if not current_user.is_admin() and not current_user.can_edit('screening'):
         flash(gettext('Access denied. Edit permission required for screening config.'), 'error')
         return redirect(url_for('screening.dashboard'))
         
    param = get_param_style()
    if request.method == 'POST':
        try:
            # Tier-threshold sanity validation (2026-07-21, Rec #6): the
            # decision chain tests confirmed >= potential >= low in that
            # order, so inverted values silently make a tier unreachable
            # (which is exactly what had happened in production: low=70 >
            # potential=60 meant LOW_MATCH could never occur). Reject any
            # save that would produce an inverted ladder.
            def _effective(k):
                v = request.form.get(k)
                if v is None:
                    row = query_db(f"SELECT config_value FROM screening_config WHERE config_key = {param}", (k,), one=True)
                    v = row['config_value'] if row else None
                try:
                    return float(v)
                except (TypeError, ValueError):
                    return None
            _conf = _effective('confirmed_hit_threshold')
            _pot = _effective('potential_match_threshold')
            _low = _effective('low_match_threshold')
            if _conf is not None and _pot is not None and _low is not None:
                if not (_low < _pot < _conf):
                    flash(f'Invalid thresholds: they must satisfy low ({_low:g}) < potential ({_pot:g}) < confirmed ({_conf:g}). Nothing was saved.', 'error')
                    return redirect(url_for('screening.config'))
            # The four-eyes threshold decides which clearances need the MLRO:
            # only someone with approval authority may change it, within
            # 50-100, and the change is audited.
            if 'clearance_approval_threshold' in request.form:
                raw = request.form.get('clearance_approval_threshold')
                try:
                    thr = float(raw)
                except (TypeError, ValueError):
                    thr = None
                if not CL.can_approve(current_user):
                    flash(gettext('Only the MLRO (approval authority) can change the four-eyes threshold.'), 'error')
                    return redirect(url_for('screening.config'))
                if thr is None or not (50 <= thr <= 100):
                    flash(gettext('The four-eyes threshold must be a score between 50 and 100.'), 'error')
                    return redirect(url_for('screening.config'))
                if thr != CL.approval_threshold():
                    _audit('Four-eyes threshold changed', None,
                           f"clearance_approval_threshold {CL.approval_threshold():g} -> {thr:g}")
            # Matching thresholds / weights / bonuses are fixed in the engine (match_intel) and
            # protected by the Gold Set quality gate; the old database values were never read by
            # the engine, so editing them here only gave a false impression. They are shown read-only.
            # Tier thresholds: MLRO only, written reason, validated, audited; the engine picks them
            # up within a minute (screening/thresholds.py).
            from screening import thresholds as _thr
            if any(k in request.form for k in THRESHOLD_FORM.values()):
                cur_t = _thr.current(force=True)
                try:
                    new_t = {k: float(request.form.get(v, cur_t[k])) for k, v in THRESHOLD_FORM.items()}
                except (TypeError, ValueError):
                    flash(gettext('Thresholds must be numbers. Nothing was saved.'), 'error')
                    return redirect(url_for('screening.config'))
                if request.form.get('action') == 'preview':
                    if not CL.can_approve(current_user):
                        flash(gettext('Only the MLRO (approval authority) can preview threshold changes.'), 'error')
                        return redirect(url_for('screening.config'))
                    _p = _thr.preview(new_t['low'])
                    if _p:
                        flash(gettext('Impact on the Gold Set (core, %(n)s pairs) at alert threshold %(low)s: '
                                      'missed names %(miss)s%%, false alerts %(fp)s%%. Nothing was saved.',
                                      n=_p['pairs'], low=('%g' % new_t['low']), miss=_p['miss_rate'], fp=_p['fp_rate']),
                              'info')
                    return redirect(url_for('screening.config'))
                if new_t != cur_t:
                    if not CL.can_approve(current_user):
                        flash(gettext('Only the MLRO (approval authority) can change the screening thresholds.'), 'error')
                        return redirect(url_for('screening.config'))
                    probs = _thr.validate(new_t)
                    if probs:
                        flash(gettext('Invalid thresholds: %(p)s. Nothing was saved.', p='; '.join(probs)), 'error')
                        return redirect(url_for('screening.config'))
                    why = (request.form.get('threshold_change_reason') or '').strip()
                    if len(why) < 15:
                        flash(gettext('Please give the reason for the threshold change (at least 15 characters). Nothing was saved.'), 'error')
                        return redirect(url_for('screening.config'))
                    for k, v in THRESHOLD_FORM.items():
                        execute_db(f"UPDATE screening_config SET config_value = {param}, updated_at = CURRENT_TIMESTAMP "
                                   f"WHERE config_key = {param}", (('%g' % new_t[k]), v))
                    _audit('Screening thresholds changed', None,
                           f"low {cur_t['low']:g}->{new_t['low']:g}, potential {cur_t['potential']:g}->{new_t['potential']:g}, "
                           f"confirmed {cur_t['confirmed']:g}->{new_t['confirmed']:g}; reason: {why}")
                    _thr.current(force=True)
                    # the Gold Set reference must follow the new threshold, measured on the code in production
                    try:
                        import subprocess
                        subprocess.Popen([sys.executable, os.path.join(BASE_DIR, 'scripts', 'gold_set_eval.py'),
                                          '--write-baseline'],
                                         cwd=BASE_DIR, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                                         start_new_session=True)
                    except Exception as _e:
                        logger.warning(f'baseline re-measure not started: {_e}')
            # Regulatory-measures lists scope: MLRO only, audited
            from screening import regulatory as _reg
            if 'regulatory_lists_scope' in request.form:
                new_sc = (request.form.get('regulatory_lists_scope') or '').strip().lower()
                old_sc = _reg.scope(force=True)
                if new_sc not in _reg.SCOPES:
                    flash(gettext('Invalid scope for the regulatory-measures lists; that setting was not changed.'), 'error')
                elif new_sc != old_sc and not CL.can_approve(current_user):
                    flash(gettext('Only the MLRO (approval authority) can change where the regulatory-measures lists are searched; that setting was not changed.'), 'error')
                elif new_sc != old_sc:
                    row = query_db(f"SELECT 1 AS x FROM screening_config WHERE config_key = {param}",
                                   (_reg.CONFIG_KEY,), one=True)
                    if row:
                        execute_db(f"UPDATE screening_config SET config_value = {param}, updated_at = CURRENT_TIMESTAMP "
                                   f"WHERE config_key = {param}", (new_sc, _reg.CONFIG_KEY))
                    else:
                        execute_db(f"INSERT INTO screening_config (config_key, config_value, category, description, updated_at) "
                                   f"VALUES ({param}, {param}, 'lists', {param}, CURRENT_TIMESTAMP)",
                                   (_reg.CONFIG_KEY, new_sc, 'Where regulatory-measures lists are searched: kyb / all / off'))
                    _audit('Regulatory lists scope changed', None, f'regulatory_lists_scope {old_sc} -> {new_sc}')
                    _reg.scope(force=True)
            for key in request.form:
                if key in ENGINE_FIXED_KEYS or key in ('csrf_token', 'regulatory_lists_scope'):
                    continue
                val = request.form.get(key)
                execute_db(f"UPDATE screening_config SET config_value = {param}, updated_at = CURRENT_TIMESTAMP WHERE config_key = {param}", (val, key))
            flash(gettext('Configuration updated and saved to database'), 'success')
            return redirect(url_for('screening.config'))
        except Exception as e:
            flash(f'Update failed: {str(e)}', 'error')
            
    settings = query_db("SELECT * FROM screening_config ORDER BY category, config_key")
    from screening import match_intel as _mi
    return render_template('screening/config_edit.html', settings=settings,
                           engine_thresholds={THRESHOLD_FORM[k]: v for k, v in
                                              __import__('screening.thresholds', fromlist=['x']).current(force=True).items()},
                           clearance_threshold=CL.approval_threshold(),
                           regulatory_scope=__import__('screening.regulatory', fromlist=['x']).scope(force=True),
                           gold_review=(__import__('screening.gold_review', fromlist=['x']).status()
                                        if current_user.is_admin() else None),
                           can_approve=CL.can_approve(current_user))

@screening_bp.route('/sources', methods=['GET', 'POST'])
@login_required
@permission_required('screening', level='view')
def data_sources():
    if not current_user.is_admin() and not current_user.is_compliance_officer() and \
            getattr(current_user, 'role', '') != 'superadmin':
         flash(gettext('Access denied'), 'error')
         return redirect(url_for('screening.dashboard'))
         
    param = get_param_style()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add':
            name = request.form.get('name')
            url = request.form.get('url')
            stype = request.form.get('type', 'FTJSON')
            slug = request.form.get('id')
            display_name = request.form.get('name') 
            
            execute_db(f"INSERT INTO screening_data_sources (source_name, source_display_name, source_type, source_url, is_active) VALUES ({param}, {param}, {param}, {param}, TRUE)", 
                      (slug, display_name, stype, url))
        elif action == 'toggle':
            sid = request.form.get('sid')
            execute_db(f"UPDATE screening_data_sources SET is_active = NOT is_active WHERE id = {param}", (sid,))
        elif action == 'delete':
            sid = request.form.get('sid')
            execute_db(f"DELETE FROM screening_data_sources WHERE id = {param}", (sid,))
        
        return redirect(url_for('screening.data_sources'))
        
    sources = query_db("SELECT * FROM screening_data_sources ORDER BY priority, is_official DESC, source_name")
    
    # Get recent audit log entries
    try:
        recent_audits = query_db("""
            SELECT dal.*, u.email as initiated_by_user
            FROM data_update_audit_log dal
            LEFT JOIN users u ON dal.initiated_by = u.id
            ORDER BY dal.started_at DESC
            LIMIT 10
        """)
    except Exception:
        recent_audits = []
    
    # Get watchlist count
    try:
        wl_count = query_db("SELECT COUNT(*) as cnt FROM screening_watchlist", one=True)
        watchlist_count = wl_count['cnt'] if wl_count else 0
    except Exception:
        watchlist_count = 0
    
    # the vessel lists (vessel screening): their own tab, same look; actions for the platform superadmin only
    vessel_panel = None
    try:
        from database.db import get_db
        from screening.vessel_routes import vessel_sources_panel
        vessel_panel = vessel_sources_panel(get_db())
    except Exception as e:
        logger.warning(f'vessel lists panel unavailable: {e}')
    return render_template('screening/sources.html',
                         data_sources=sources,
                         recent_audits=recent_audits,
                         watchlist_count=watchlist_count,
                         vessel_panel=vessel_panel,
                         tab=request.args.get('tab') or 'lists',
                         is_superadmin=getattr(current_user, 'role', '') == 'superadmin')

@screening_bp.route('/whitelist', methods=['GET', 'POST'])
@login_required
@permission_required('screening', level='view')
def manage_whitelist():
    if not current_user.is_admin() and not current_user.is_compliance_officer():
         flash(gettext('Access denied'), 'error')
         return redirect(url_for('screening.dashboard'))
         
    param = get_param_style()
    if request.method == 'POST':
        action = request.form.get('action')
        if action == 'add':
            name = (request.form.get('name') or '').strip()
            reason = (request.form.get('reason') or '').strip()
            review, err = CL.parse_review_date(request.form.get('review_date'))
            if not name or len(reason) < 10:
                flash(gettext('A name and a specific reason (at least 10 characters) are required.'), 'error')
                return redirect(url_for('screening.manage_whitelist'))
            if err:
                flash(gettext(err), 'error')
                return redirect(url_for('screening.manage_whitelist'))
            norm_name = _norm_wl_name(name)
            # Every entry waits for MLRO approval before it suppresses
            # anything (four-eyes). A name already on the list is not
            # overwritten silently.
            row = query_db("""
                INSERT INTO screening_whitelist
                    (name, normalized_name, reason, added_by, added_at, status, review_date,
                     requested_by, requested_at, request_reason, entity_type)
                VALUES (%s, %s, %s, %s, %s, 'Pending Approval', %s, %s, NOW(), %s, %s)
                ON CONFLICT (normalized_name) WHERE normalized_name IS NOT NULL DO NOTHING
                RETURNING id""",
                (name, norm_name, reason, current_user.id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
                 review.isoformat(), current_user.id, reason,
                 (request.form.get('entity_type') or 'Individual').strip()), one=True)
            get_db().commit()
            if not row:
                flash(gettext('"%(name)s" is already on the whitelist. Open its case to review or renew it.', name=name), 'warning')
                return redirect(url_for('screening.manage_whitelist'))
            execute_db("""INSERT INTO screening_whitelist_audit
                            (whitelist_id, entry_name, action, previous_status, new_status, reason, performed_by)
                          VALUES (%s,%s,'requested',NULL,'Pending Approval',%s,%s)""",
                       (row['id'], name, f"{reason} (review date {review.isoformat()})", current_user.id))
            _audit('Whitelist entry requested', row['id'], f"{name!r}: {reason} (review {review.isoformat()})")
            CL.notify_approvers(gettext('Whitelist entry awaiting your approval'),
                                gettext('%(name)s was proposed for the whitelist and does not suppress alerts until you approve it.', name=name),
                                link=url_for('screening.approvals'), exclude=current_user.id)
            flash(gettext('"%(name)s" submitted for MLRO approval. It does not suppress alerts until approved.', name=name), 'success')
        elif action == 'delete':
            # Whitelist entries are never hard-deleted: an approved entry is part of
            # the screening record. It is revoked (MLRO, with a reason) instead.
            flash(gettext('Whitelist entries cannot be deleted. Ask the MLRO to revoke the entry with a reason; '
                          'the history is kept.'), 'error')
            
        return redirect(url_for('screening.manage_whitelist'))
        
    # Quarantined entries first — they are the ones needing a decision — then
    # revoked, then active, newest first within each group.
    #
    # ?filter= lets the ongoing-screening dashboard link straight to a subset,
    # so a count on a card is reachable rather than something to go hunting for.
    filt = request.args.get('filter', '')
    where, params = '', ()
    if filt == 'review':
        where = "WHERE status = 'Requires Review'"
    elif filt == 'legacy':
        where = "WHERE scope = 'name' AND status = 'Active'"
    elif filt == 'monitored':
        where = "WHERE scope = 'match_set'"
    elif filt == 'due':
        where = ("WHERE scope = 'match_set' AND status = 'Active' "
                 "AND next_screening_at <= NOW()")
    elif filt == 'revoked':
        where = "WHERE status = 'Revoked'"
    elif filt == 'pending':
        where = "WHERE status = 'Pending Approval'"
    elif filt == 'rejected':
        where = "WHERE status = 'Rejected'"
    elif filt == 'active':
        where = "WHERE status = 'Active' AND COALESCE(review_date, '') >= to_char(CURRENT_DATE, 'YYYY-MM-DD')"
    elif filt == 'expired':
        where = "WHERE status = 'Active' AND COALESCE(review_date, '') < to_char(CURRENT_DATE, 'YYYY-MM-DD')"

    # added_by / approved_by are user ids. Rendering the raw number tells nobody
    # anything — the whole point of an audit trail is that a person is named.
    whitelist = query_db(f"""
        SELECT w.*,
               TRIM(COALESCE(a.first_name,'') || ' ' || COALESCE(a.last_name,'')) AS added_by_name,
               a.email  AS added_by_email,
               TRIM(COALESCE(s.first_name,'') || ' ' || COALESCE(s.last_name,'')) AS screened_by_name,
               s.email  AS screened_by_email,
               TRIM(COALESCE(rq.first_name,'') || ' ' || COALESCE(rq.last_name,'')) AS requested_by_name,
               (SELECT count(*) FROM screening_whitelist_audit x WHERE x.whitelist_id = w.id) AS history_count,
               (SELECT count(*) FROM ongoing_screening_findings f
                 WHERE f.whitelist_id = w.id AND f.status = 'open')                AS open_findings
        FROM screening_whitelist w
        LEFT JOIN users a ON a.id = w.added_by
        LEFT JOIN users s ON s.id = w.approved_by
        LEFT JOIN users rq ON rq.id = COALESCE(w.requested_by, w.added_by)
        {where.replace('WHERE ', 'WHERE ').replace('status', 'w.status').replace('scope', 'w.scope').replace('next_screening_at', 'w.next_screening_at').replace('review_date', 'w.review_date')}
        ORDER BY CASE w.status WHEN 'Pending Approval' THEN 0 WHEN 'Requires Review' THEN 1 WHEN 'Revoked' THEN 2 ELSE 3 END,
                 w.added_at DESC""", params)
    whitelist = [dict(w) for w in whitelist]
    for w in whitelist:
        w['effective_status'] = CL.effective_wl_status(w['status'], w['review_date'])
    needs_review = sum(1 for w in whitelist if (w['status'] or '') == 'Requires Review')
    review_due = sum(1 for w in whitelist if w['effective_status'] == CL.WL_EXPIRED)
    # The page is reachable by compliance officers who may only hold 'view' on
    # screening. Showing them buttons that the route will reject is how "the
    # revoke doesn't work" reports get created.
    return render_template('screening/whitelist.html',
                           whitelist=whitelist,
                           needs_review=needs_review,
                           review_due=review_due,
                           active_filter=filt,
                           can_approve=CL.can_approve(current_user),
                           default_review=CL.default_review_date().isoformat(),
                           max_review=CL.add_months(datetime.now().date(), CL.REVIEW_MONTHS_MAX).isoformat(),
                           filter_labels={
                               'review':    'Needs review — quarantined, not suppressing',
                               'legacy':    'Legacy entries — cleared before match sets were recorded',
                               'monitored': 'Monitored — cleared against a match set',
                               'due':       'Due for re-screening now',
                               'revoked':   'Revoked',
                               'pending':   'Pending MLRO approval',
                               'active':    'Active',
                               'rejected':  'Rejected',
                               'expired':   'Review due — no longer suppressing',
                           },
                           can_edit_wl=current_user.can_edit('screening'))


@screening_bp.route('/whitelist/bulk_upload', methods=['GET', 'POST'])
@login_required
@permission_required('screening', level='edit')
def bulk_upload_whitelist():
    """
    Bulk-add approved customers to the screening whitelist from a CSV/Excel
    file. Added 2026-07-24: the whitelist page only had a one-name-at-a-time
    'Add Entry' modal, so onboarding a batch of already-approved customers
    meant opening the modal dozens of times — and any name that normalized to
    one already on the list would 500 the single-add path (see the ON
    CONFLICT fix in manage_whitelist above). This mirrors the existing
    blacklist bulk-upload pattern (blacklist/routes.py's bulk_upload) for
    consistency, but never fails the whole batch on one bad/duplicate row —
    each row is inserted independently and failures are reported per-row.
    """
    if not current_user.is_admin() and not current_user.is_compliance_officer():
        flash(gettext('Access denied'), 'error')
        return redirect(url_for('screening.dashboard'))

    if request.method == 'POST':
        if 'file' not in request.files or request.files['file'].filename == '':
            flash(gettext('No file selected.'), 'danger')
            return redirect(request.url)

        file = request.files['file']
        filename = file.filename.lower()
        if not (filename.endswith('.csv') or filename.endswith('.xlsx')):
            flash(gettext('Invalid file format. Please upload a CSV or Excel (.xlsx) file.'), 'danger')
            return redirect(request.url)

        try:
            rows = _parse_whitelist_csv(file) if filename.endswith('.csv') else _parse_whitelist_excel(file)
        except Exception as e:
            flash(gettext('Could not read file: %(e)s', e=e), 'danger')
            return redirect(request.url)

        from .complynex_engine import normalize_arabic_text, ComplyNexScreeningEngine
        param = get_param_style()
        total = len(rows)
        successful = 0
        errors = []
        now_str = datetime.now().strftime("%Y-%m-%d %H:%M:%S")

        for idx, row in enumerate(rows, start=2):  # data starts at row 2 (row 1 is the header)
            name = (row.get('name') or '').strip()
            reason = (row.get('reason') or '').strip()
            if not name or not reason:
                errors.append({'row': idx, 'name': name or '(blank)', 'error': 'name and reason are both required'})
                continue
            try:
                is_ar = ComplyNexScreeningEngine._is_arabic(None, name)
                norm_name = normalize_arabic_text(name) if is_ar else name.upper().strip()
                review, rerr = CL.parse_review_date(row.get('review_date'))
                if rerr:
                    errors.append({'row': idx, 'name': name, 'error': rerr})
                    continue
                # every entry waits for MLRO approval (four-eyes)
                ins = query_db(f"""
                    INSERT INTO screening_whitelist
                        (name, normalized_name, reason, added_by, added_at, status,
                         review_date, requested_by, requested_at, request_reason,
                         entity_type, national_id,
                         commercial_registry, date_of_birth, nationality)
                    VALUES ({param}, {param}, {param}, {param}, {param}, 'Pending Approval',
                            {param}, {param}, NOW(), {param}, {param}, {param}, {param}, {param}, {param})
                    ON CONFLICT (normalized_name) WHERE normalized_name IS NOT NULL DO NOTHING
                    RETURNING id
                """, (
                    name, norm_name, reason, current_user.id, now_str,
                    review.isoformat(), current_user.id, reason,
                    (row.get('entity_type') or 'Individual').strip(),
                    (row.get('national_id') or '').strip() or None,
                    (row.get('commercial_registry') or '').strip() or None,
                    (row.get('date_of_birth') or '').strip() or None,
                    (row.get('nationality') or '').strip() or None,
                ), one=True)
                get_db().commit()
                if not ins:
                    errors.append({'row': idx, 'name': name, 'error': 'already on the whitelist'})
                    continue
                execute_db("""INSERT INTO screening_whitelist_audit
                                (whitelist_id, entry_name, action, previous_status, new_status, reason, performed_by)
                              VALUES (%s,%s,'requested',NULL,'Pending Approval',%s,%s)""",
                           (ins['id'], name, f"Bulk upload: {reason}", current_user.id))
                successful += 1
            except Exception as e:
                errors.append({'row': idx, 'name': name, 'error': str(e)})

        if successful:
            _audit('Whitelist bulk upload', None, f"{successful} entries submitted for MLRO approval")
            CL.notify_approvers(gettext('Whitelist entries awaiting your approval'),
                                gettext('%(n)s whitelist entries were uploaded and wait for your approval.', n=successful),
                                link=url_for('screening.approvals'), exclude=current_user.id)
        if errors:
            flash(f'Import completed: {successful}/{total} added. {len(errors)} row(s) failed — see details below.', 'warning')
        else:
            flash(gettext('Import completed: %(successful)s/%(total)s customers added to the whitelist.', successful=successful, total=total), 'success')

        return render_template('screening/whitelist_bulk_upload.html',
                                import_errors=errors, import_total=total, import_successful=successful)

    return render_template('screening/whitelist_bulk_upload.html')


@screening_bp.route('/whitelist/bulk_upload/template')
@login_required
@permission_required('screening', level='view')
def download_whitelist_template():
    """Download a blank CSV template for the whitelist bulk-upload form."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(['name', 'reason', 'entity_type', 'national_id', 'commercial_registry', 'date_of_birth', 'nationality'])
    writer.writerow(['Ahmed Mohamed Ali', 'Approved customer - KYC completed, false positive on a common name', 'Individual', '29001011234567', '', '1990-01-01', 'Egyptian'])
    writer.writerow(['ABC Trading LLC', 'Approved merchant - onboarding completed 2026', 'Legal Entity', '', '12345', '', ''])
    output.seek(0)
    return Response(
        output.getvalue(),
        mimetype='text/csv',
        headers={"Content-disposition": "attachment; filename=whitelist_bulk_upload_template.csv"}
    )


def _normalize_wl_header(h):
    return str(h).strip().lower().replace(' ', '_').replace('-', '_')


def _parse_whitelist_csv(file):
    """Parse an uploaded whitelist CSV into a list of row dicts keyed by normalized header."""
    content = file.stream.read().decode('utf-8-sig')  # utf-8-sig handles a BOM from Excel-saved CSVs
    reader = csv.DictReader(io.StringIO(content))
    rows = []
    for row in reader:
        clean = {}
        for k, v in row.items():
            if not k:
                continue
            clean[_normalize_wl_header(k)] = v.strip() if isinstance(v, str) else v
        if clean.get('name'):
            rows.append(clean)
    return rows


def _parse_whitelist_excel(file):
    """Parse an uploaded whitelist .xlsx into a list of row dicts keyed by normalized header."""
    import openpyxl
    workbook = openpyxl.load_workbook(file, data_only=True)
    sheet = workbook.active
    header = []
    for cell in sheet[1]:
        header.append(_normalize_wl_header(cell.value) if cell.value else None)
    rows = []
    for row in sheet.iter_rows(min_row=2, values_only=True):
        if not any(v is not None and str(v).strip() != '' for v in row):
            continue
        clean = {}
        for idx, value in enumerate(row):
            if idx < len(header) and header[idx]:
                clean[header[idx]] = str(value).strip() if value is not None else None
        if clean.get('name'):
            rows.append(clean)
    return rows


# Allowed decisions. Anything else is rejected with an error instead of being
# stored as-is (an empty or unknown value used to be accepted silently).
RESULT_RESOLUTIONS = ('TRUE_HIT', 'FALSE_POSITIVE')

# ---------------------------------------------------------------------------
# Four-eyes on clearance (screening/clearance.py holds the rules)
# ---------------------------------------------------------------------------
from screening import clearance as CL


def _audit(action, item_id, details):
    try:
        from models.audit import AuditLog
        AuditLog.log(current_user.id, action, 'Screening', item_id, details, request.remote_addr)
    except Exception as e:
        logger.error(f"audit log failed: {e}")


def _norm_wl_name(name):
    from .complynex_engine import normalize_arabic_text, ComplyNexScreeningEngine
    is_ar = ComplyNexScreeningEngine._is_arabic(None, name)
    return normalize_arabic_text(name) if is_ar else (name or '').upper().strip()


def _wl_from_clearance(name, norm_name, reason, decider_id, entity_type=None, match_name=None,
                       match_score=None, list_source=None, approved_by=None, approval_comment=None):
    """Whitelist entry created by clearing a hit.

    When the clearance itself went through four-eyes (approved_by set) the
    entry is approved by that MLRO and takes effect; otherwise it waits for
    MLRO approval like any other whitelist entry."""
    now_s = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    review = CL.default_review_date().isoformat()
    if approved_by:
        execute_db("""
            INSERT INTO screening_whitelist
                (name, normalized_name, reason, added_by, added_at, entity_type,
                 original_match_name, original_match_score, original_list_source, status,
                 review_date, requested_by, requested_at, request_reason,
                 approved_by, approval_date, approval_basis, approval_comment)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'Active',%s,%s,NOW(),%s,%s,%s,'four_eyes_clearance',%s)
            ON CONFLICT (normalized_name) WHERE normalized_name IS NOT NULL
            DO UPDATE SET reason = EXCLUDED.reason, status = 'Active', review_date = EXCLUDED.review_date,
                          approved_by = EXCLUDED.approved_by, approval_date = EXCLUDED.approval_date,
                          approval_basis = EXCLUDED.approval_basis, approval_comment = EXCLUDED.approval_comment
        """, (name, norm_name, reason, decider_id, now_s, entity_type or 'Individual', match_name,
              match_score, list_source, review, decider_id, reason, approved_by, now_s, approval_comment))
    else:
        execute_db("""
            INSERT INTO screening_whitelist
                (name, normalized_name, reason, added_by, added_at, entity_type,
                 original_match_name, original_match_score, original_list_source, status,
                 review_date, requested_by, requested_at, request_reason)
            VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,'Pending Approval',%s,%s,NOW(),%s)
            ON CONFLICT (normalized_name) WHERE normalized_name IS NOT NULL
            DO UPDATE SET reason = EXCLUDED.reason,
                          status = CASE WHEN screening_whitelist.status = 'Active'
                                         AND COALESCE(screening_whitelist.review_date, '') >= to_char(CURRENT_DATE, 'YYYY-MM-DD')
                                        THEN 'Active' ELSE 'Pending Approval' END,
                          requested_by = EXCLUDED.requested_by, requested_at = NOW(),
                          request_reason = EXCLUDED.request_reason
        """, (name, norm_name, reason, decider_id, now_s, entity_type or 'Individual', match_name,
              match_score, list_source, review, decider_id, reason))
    row = query_db("SELECT id, status FROM screening_whitelist WHERE normalized_name = %s", (norm_name,), one=True)
    if row:
        execute_db("""INSERT INTO screening_whitelist_audit
                        (whitelist_id, entry_name, action, previous_status, new_status, reason, performed_by)
                      VALUES (%s,%s,%s,NULL,%s,%s,%s)""",
                   (row['id'], name, 'approved' if approved_by else 'requested', row['status'], reason,
                    approved_by or decider_id))
        if row['status'] == CL.WL_PENDING:
            CL.notify_approvers(gettext('Whitelist entry awaiting your approval'),
                                gettext('%(name)s was proposed for the whitelist and does not suppress alerts until you approve it.', name=name),
                                link=url_for('screening.approvals'), exclude=decider_id)
    return row


# ==== P4-5 / P4-6 helpers (p4-evidence) ====================================================
def _p4_record_clearance(wl_row, matches, cleared_by, inputs=None, screened_at=None, approved_now=False):
    """Remember the listed records a clearance covers (screening/clearance_scope.py) and the
    identifiers it was made with. Never raises: a failure leaves a name-only entry.

    Records are linked only when THIS clearance made the entry effective (four-eyes approved
    now) or the entry still waits for MLRO approval; an unapproved clearance never adds
    records to an entry that is already Active. Records changed since the screening are not
    linked (they stay hits) and the fact is written to the whitelist audit."""
    if not wl_row or not wl_row.get('id'):
        return 0
    if wl_row.get('status') == 'Active' and not approved_now:
        try:
            execute_db("""INSERT INTO screening_whitelist_audit
                            (whitelist_id, entry_name, action, previous_status, new_status, reason, performed_by)
                          VALUES (%s, NULL, 'records_not_added', 'Active', 'Active', %s, %s)""",
                       (wl_row['id'], 'clearance not approved: records stay outside the active entry', cleared_by))
        except Exception as e:
            logger.error(f"whitelist audit (records_not_added) failed: {e}")
        return 0
    try:
        from screening import clearance_scope as CS
        db = get_db()
        skipped = []
        n = CS.record_links(db, wl_row['id'], matches, cleared_by=cleared_by,
                            screened_at=screened_at, skipped=skipped)
        CS.remember_identity(db, wl_row['id'], inputs or {})
        db.commit()
        if skipped:
            execute_db("""INSERT INTO screening_whitelist_audit
                            (whitelist_id, entry_name, action, previous_status, new_status, reason, performed_by)
                          VALUES (%s, NULL, 'record_changed_since_screening', %s, %s, %s, %s)""",
                       (wl_row['id'], wl_row.get('status'), wl_row.get('status'),
                        'changed since screening, not covered (stays a hit): ' +
                        ', '.join(f"{s['kind']}#{s['id']}" for s in skipped)[:900], cleared_by))
        return n
    except Exception as e:
        logger.error(f"clearance records not stored: {e}")
        try:
            get_db().rollback()
        except Exception:
            pass
        return 0


def _p4_queue_screened_at(item):
    """When the queued hit was screened (the queue row is written with the screening)."""
    try:
        return item['created_at']
    except (KeyError, IndexError, TypeError):
        return None


def _p4_inputs_of_history(history_id):
    if not history_id:
        return None
    try:
        r = query_db("""SELECT r.match_details FROM screening_results r
                          JOIN screening_history h ON h.screening_result_id = r.id WHERE h.id = %s""",
                     (history_id,), one=True)
        md = json.loads(r['match_details']) if r and isinstance(r['match_details'], str) else ((r or {}).get('match_details') or {})
        return md.get('inputs') if isinstance(md, dict) else None
    except Exception:
        return None


def _p4_fp_codes(notes):
    """(codes, error) for a false-positive clearance from the posted form (P4-6)."""
    from screening import fp_reasons as FPR
    codes = FPR.parse(request.form.getlist('fp_reasons'))
    return codes, FPR.validate(codes, notes)


def _p4_store_fp_codes(target_type, target_id, codes):
    """Keep the reason codes on the pending request and on the latest decision of the target."""
    if not codes:
        return
    from screening import fp_reasons as FPR
    js = FPR.as_json(codes)
    try:
        execute_db("""UPDATE screening_clearance_requests SET reason_codes = %s
                       WHERE target_type = %s AND target_id = %s AND status = 'pending'""", (js, target_type, target_id))
        execute_db("""UPDATE screening_hit_decisions SET reason_codes = %s
                       WHERE id = (SELECT max(id) FROM screening_hit_decisions WHERE target_type = %s AND target_id = %s)""",
                   (js, target_type, target_id))
    except Exception as e:
        logger.error(f"fp reason codes not stored: {e}")
# ==== end P4-5 / P4-6 helpers ================================================================


def _apply_queue_clearance(item, notes, decider_id, bulk=False, approved_by=None, approval_comment=None):
    """The effect of clearing a queue hit as a false positive."""
    resolution = 'False Positive (Bulk)' if bulk else 'False Positive'
    execute_db("""
        UPDATE screening_queue
        SET status = 'Resolved', resolution = %s, resolution_notes = %s,
            resolved_by = %s, resolved_date = CURRENT_TIMESTAMP
        WHERE id = %s
    """, (resolution, notes, decider_id, item['id']))
    try:
        wl_row = _wl_from_clearance(item['entity_name'], _norm_wl_name(item['entity_name']),
                           (f"Whitelisted via Bulk Action: {notes}" if bulk else f"Whitelisted from queue review: {notes}"),
                           decider_id, item['entity_type'], item['match_name'], item['match_score'],
                           item['list_source'], approved_by=approved_by, approval_comment=approval_comment)
        # ==== P4-5 (p4-evidence): the clearance covers this listed record as it is now ====
        try:
            md = json.loads(item['match_details']) if item['match_details'] else {}
        except (TypeError, ValueError):
            md = {}
        _p4_record_clearance(wl_row, [md] if isinstance(md, dict) and md else [], decider_id,
                             _p4_inputs_of_history(item['screening_history_id']),
                             screened_at=_p4_queue_screened_at(item), approved_now=bool(approved_by))
    except Exception as e:
        logger.error(f"Whitelist insert on clearance failed: {e}")
    if bulk and item['source_module']:
        _update_source_screening_status(item, 'Whitelisted')
    if item['screening_history_id']:
        execute_db("""
            UPDATE screening_history
            SET status = 'Completed', resolution_date = CURRENT_TIMESTAMP, resolved_by = %s
            WHERE id = %s
        """, (decider_id, item['screening_history_id']))
    _close_linked_alerts(item['entity_name'], 'false_positive', notes, decider_id)


def _apply_result_clearance(result_id, notes, decider_id, approved_by=None, approval_comment=None):
    """The effect of clearing a screening result as a false positive."""
    execute_db("""
        UPDATE screening_results
        SET status = 'FALSE_POSITIVE', resolution_notes = %s, resolved_by = %s, resolved_at = CURRENT_TIMESTAMP
        WHERE id = %s
    """, (notes, decider_id, result_id))
    res = query_db("SELECT screened_name, matches, match_details, created_at FROM screening_results WHERE id = %s",
                   (result_id,), one=True)
    if res:
        try:
            wl_row = _wl_from_clearance(res['screened_name'], _norm_wl_name(res['screened_name']),
                               f"Whitelisted via screening resolution: {notes}", decider_id,
                               approved_by=approved_by, approval_comment=approval_comment)
            # ==== P4-5 (p4-evidence): the clearance covers every listed record of this result ====
            try:
                ms = json.loads(res['matches']) if isinstance(res['matches'], str) else (res['matches'] or [])
                md = json.loads(res['match_details']) if isinstance(res['match_details'], str) else (res['match_details'] or {})
            except (TypeError, ValueError):
                ms, md = [], {}
            _p4_record_clearance(wl_row, [m for m in ms if isinstance(m, dict)], decider_id,
                                 (md or {}).get('inputs') if isinstance(md, dict) else None,
                                 screened_at=res.get('created_at'), approved_now=bool(approved_by))
        except Exception as e:
            logger.error(f"Whitelist insert failed: {e}")
    try:
        execute_db("""
            UPDATE screening_history
               SET status = 'FALSE_POSITIVE', resolved_by = %s, resolution_date = CURRENT_TIMESTAMP, notes = %s
             WHERE screening_result_id = %s
        """, (decider_id, notes, result_id))
    except Exception as e:
        logger.error(f"Could not mirror adjudication onto history: {e}")


def _result_is_sanctions(result_row):
    try:
        ms = result_row['matches']
        ms = json.loads(ms) if isinstance(ms, str) else (ms or [])
        from screening.match_classifier import split_matches
        return bool(split_matches([m for m in ms if isinstance(m, dict)])[0])
    except Exception:
        return True


def _request_clearance(target_type, target_id, entity_name, match_name, score, list_source,
                       sanctions, decision, notes, previous_status):
    """Hold a clearance for MLRO approval instead of applying it."""
    rid = CL.create_request(target_type, target_id, entity_name, match_name, score, list_source,
                            sanctions, decision, notes, previous_status, current_user.id)
    if target_type == 'queue':
        execute_db("UPDATE screening_queue SET status = %s WHERE id = %s", (CL.QUEUE_PENDING_APPROVAL, target_id))
    else:
        execute_db("UPDATE screening_results SET status = %s WHERE id = %s", (CL.RESULT_PENDING_APPROVAL, target_id))
    CL.log_decision(target_type, target_id, 'proposed', decision, notes, current_user.id, rid)
    _audit('Clearance submitted for MLRO approval', target_id,
           f"{target_type} #{target_id} {entity_name!r} vs {match_name!r} score {score} "
           f"({'sanctions list' if sanctions else 'score threshold'}): {notes}")
    CL.notify_approvers(gettext('Sanctions clearance awaiting your approval'),
                        gettext('%(user)s proposes to clear %(name)s (score %(score)s). It does not take effect until you approve it.',
                                user=current_user.get_full_name(), name=entity_name, score=round(float(score or 0), 1)),
                        link=url_for('screening.approvals'), exclude=current_user.id)
    return rid


def _notify_confirmed_match(entity_name, target_link, notes):
    CL.notify_approvers(gettext('Confirmed sanctions match recorded'),
                        gettext('%(user)s confirmed %(name)s as a true match: %(notes)s',
                                user=current_user.get_full_name(), name=entity_name, notes=notes),
                        link=target_link, exclude=current_user.id, category='danger')
QUEUE_RESOLUTIONS = ('false_positive', 'true_match', 'pep', 'escalate')
QUEUE_BULK_RESOLUTIONS = ('false_positive', 'true_match')


@screening_bp.route('/resolve_hit', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def resolve_hit():
    if not current_user.is_admin() and not current_user.is_compliance_officer():
         return jsonify({'success': False, 'error': 'Access denied'}), 403
         
    result_id = request.form.get('result_id', type=int)
    status = (request.form.get('status') or '').strip().upper()  # TRUE_HIT, FALSE_POSITIVE
    notes = (request.form.get('notes') or '').strip()
    whitelist_too = request.form.get('whitelist') == 'true'

    param = get_param_style()
    current = query_db(f"SELECT id, status FROM screening_results WHERE id = {param}",
                       (result_id,), one=True) if result_id else None
    if not current:
        flash(gettext('Screening result not found'), 'error')
        return redirect(url_for('screening.dashboard'))
    if status not in RESULT_RESOLUTIONS:
        flash(gettext('Select a valid decision (true match or false positive).'), 'error')
        return redirect(url_for('screening.view_result', id=result_id))
    if not notes:
        flash(gettext('Reviewer rationale is required to record a decision.'), 'error')
        return redirect(url_for('screening.view_result', id=result_id))
    if current['status'] and current['status'] != 'PENDING':
        flash(gettext('This result has already been decided and cannot be decided again.'), 'error')
        return redirect(url_for('screening.view_result', id=result_id))
    fp_codes = []
    if status == 'FALSE_POSITIVE':
        # P4-6: standard reasons (p4-evidence)
        fp_codes, fp_err = _p4_fp_codes(notes)
        if fp_err:
            flash(gettext(fp_err), 'error')
            return redirect(url_for('screening.view_result', id=result_id))
        from screening import fp_reasons as FPR
        notes = f"{FPR.as_text(fp_codes)} {notes}".strip()
    if status == 'FALSE_POSITIVE':
        row = query_db("SELECT id, screened_name, highest_match_score, matches FROM screening_results WHERE id = %s",
                       (result_id,), one=True)
        sanctions = _result_is_sanctions(row)
        if CL.needs_approval(row['highest_match_score'], sanctions, CL.approval_threshold()):
            _request_clearance('result', result_id, row['screened_name'], None, row['highest_match_score'],
                               None, sanctions, 'FALSE_POSITIVE', notes, current['status'] or 'PENDING')
            _p4_store_fp_codes('result', result_id, fp_codes)
            flash(gettext('Clearance submitted. It takes effect only after MLRO approval (four-eyes).'), 'warning')
            return redirect(url_for('screening.view_result', id=result_id))
        _apply_result_clearance(result_id, notes, current_user.id)
        CL.log_decision('result', result_id, 'decided', 'FALSE_POSITIVE', notes, current_user.id)
        _p4_store_fp_codes('result', result_id, fp_codes)
        _audit('Screening result cleared', result_id, f"Result #{result_id} cleared as false positive: {notes}")
        flash(gettext('Result resolved successfully.'), 'success')
        return redirect(url_for('screening.view_result', id=result_id))

    execute_db(f"""
        UPDATE screening_results 
        SET status = {param}, resolution_notes = {param}, resolved_by = {param}, resolved_at = CURRENT_TIMESTAMP
        WHERE id = {param}
    """, (status, notes, current_user.id, result_id))

    # Confirming a true match here must have the same effect as confirming
    # it from the review queue: the entity is added to the internal
    # blacklist so it is blocked on any future screening.
    res = query_db(
        f"SELECT screened_name, screening_type, highest_match_score "
        f"FROM screening_results WHERE id = {param}", (result_id,), one=True)
    if res:
        try:
            execute_db(f"""
                INSERT INTO internal_blacklist
                    (full_name, entity_type, reason, risk_level, category,
                     source, added_by, added_date, is_active, confirmation_type)
                VALUES ({param}, 'Individual', {param}, 'HIGH', 'Sanctions Match',
                        'Screening Adjudication', {param}, CURRENT_TIMESTAMP, 1,
                        'TEAM_CONFIRMED')
            """, (
                res['screened_name'],
                f"True match confirmed on screening result #{result_id} "
                f"(score: {res['highest_match_score']}): {notes}",
                current_user.id,
            ))
        except Exception as e:
            logger.error(f"Blacklist insert on adjudication failed: {e}")

    # Mirror the decision onto the history row so Screening History and any
    # report built from it show the verdict and the reviewer.
    try:
        execute_db(f"""
            UPDATE screening_history
               SET status = {param},
                   resolved_by = {param},
                   resolution_date = CURRENT_TIMESTAMP,
                   notes = {param}
             WHERE screening_result_id = {param}
        """, (status, current_user.id, notes, result_id))
    except Exception as e:
        logger.error(f"Could not mirror adjudication onto history: {e}")

    CL.log_decision('result', result_id, 'confirmed_match', 'TRUE_HIT', notes, current_user.id)
    _audit('Screening result confirmed as true match', result_id, f"Result #{result_id}: {notes}")
    _notify_confirmed_match(res['screened_name'] if res else '', url_for('screening.view_result', id=result_id), notes)

    flash(gettext('Result resolved successfully.'), 'success')
    return redirect(url_for('screening.view_result', id=result_id))

@screening_bp.route('/api/screen/person', methods=['POST'])
@limiter.limit('30 per minute')
@login_required
@permission_required('screening', level='edit')
def api_screen_person():
    data = request.json
    name = data.get('name')
    dob = data.get('date_of_birth')
    country = data.get('country')
    gender = data.get('gender')
    
    if not name:
        return jsonify({'error': 'Name is required'}), 400
        
    # Parse DOB
    formatted_dob = None
    if dob:
        try:
            formatted_dob = datetime.strptime(dob, '%Y-%m-%d').date()
        except ValueError:
             pass

    from screening.limits import consume as _consume_limit
    _consume_limit(1, 'name')                # daily screening limit
    engine = get_engine()
    result = engine.screen_person(
        name=name,
        date_of_birth=formatted_dob,
        nationality=country,
        entity_type=data.get('entity_type', 'INDIVIDUAL'),
        user_id=current_user.id
    )
    # engine.close()  # REMOVED: singleton must not be closed per-request
    pass
    
    # Save log
    # HARDENED + UNIFIED (2026-07-20, Task #69) - see matching comment in
    # manual_screen() for why: route through _save_screening_result() so
    # this also lands in screening_history (what the real History page
    # reads) and generates a queue entry for high-risk matches. Retried
    # once; never claim success to the caller if not actually persisted.
    write_ok = False
    history_id = None
    for attempt in (1, 2):
        try:
            history_id = _save_screening_result(
                name=name,
                entity_type=data.get('entity_type', 'INDIVIDUAL'),
                dob=dob,
                nationality=country,
                source_module='API',
                source_record_id=None,
                result=result,
                user_id=current_user.id,
                screening_type='API'
            )
            write_ok = True
            break
        except Exception as e:
            logger.error(
                f"[SCREENING WRITE FAILURE] (API) attempt {attempt}/2 for name={name!r} "
                f"user_id={current_user.id}: {e}", exc_info=True
            )
            if attempt == 1:
                import time as _t
                _t.sleep(0.3)

    if not write_ok:
        logger.error(
            f"[SCREENING WRITE FAILURE] (API) GIVING UP after 2 attempts for "
            f"name={name!r} user_id={current_user.id}. Screening result was computed "
            f"(screening_result={result.get('screening_result')}, "
            f"total_matches={result.get('total_matches')}) but NOT persisted."
        )
        result['success'] = False
        result['warning'] = 'Screening completed but could not be saved to History due to a database issue.'
        return jsonify(result), 207  # Multi-Status: computed OK, persistence failed

    result['success'] = True
    result['history_id'] = history_id
    from screening import list_display as _LD
    if not _LD.can_see_sources():               # our list names, no provider / dataset / sheet
        from screening.source_mask import mask_tree as _mt
        result = _LD.public_tree(_mt(result))
    return jsonify(result)

@screening_bp.route('/api/adverse_media/<int:result_id>', methods=['GET'])
@login_required
@permission_required('screening', level='view')
def api_adverse_media(result_id):
    param = get_param_style()
    result = query_db(f"SELECT screened_name, adverse_media, adverse_media_summary FROM screening_results WHERE id = {param}", (result_id,), one=True)
    if not result:
        return jsonify({'error': 'Result not found'}), 404
        
    name = result['screened_name']
    
    # Check if already completed
    existing_summary = None
    if result['adverse_media_summary']:
        try:
            existing_summary = json.loads(result['adverse_media_summary']) if isinstance(result['adverse_media_summary'], str) else result['adverse_media_summary']
        except: pass
        
    # ERROR must be retryable: a transient scraper failure would otherwise
    # be cached forever and replayed as a final verdict on every view.
    force = request.args.get('refresh') == '1'
    if existing_summary and not force and existing_summary.get('risk_level') not in ['PENDING', 'TIMEOUT', 'ERROR']:
        # Already processed - but don't trust a cache entry whose hits blob
        # fails to parse; treat it as not-yet-processed instead of silently
        # reporting a false "completed, 0 hits" (see Task #71).
        try:
            hits = json.loads(result['adverse_media']) if isinstance(result['adverse_media'], str) else result['adverse_media']
            return jsonify({'status': 'completed', 'summary': existing_summary, 'hits': hits})
        except Exception as e:
            logger.error(
                f"[ADVERSE MEDIA] Corrupted cached hits JSON for result_id={result_id} "
                f"(name={name!r}): {e}. Falling through to re-scrape instead of "
                f"reporting a false 'completed, 0 hits'.", exc_info=True
            )
            # fall through to the re-scrape path below

    # Execute Scraper in isolated SUBPROCESS to avoid gevent monkey-patch conflicts
    import subprocess, sys, json as _json
    
    try:
        script = f"""
import sys
sys.path.insert(0, {BASE_DIR!r})
import os
os.environ['DB_TYPE'] = 'postgresql'
from screening.adverse_media_config import ADVERSE_MEDIA_CONFIG
from screening.waterfall_scraper import WaterfallAdverseMediaScraper
import json
scraper = WaterfallAdverseMediaScraper(config=ADVERSE_MEDIA_CONFIG)
result = scraper.screen_person({repr(name)}, save_to_db=False)
print(json.dumps(result))
"""
        proc = subprocess.run(
            [sys.executable, '-c', script],
            capture_output=True, text=True, timeout=75
        )
        if proc.returncode != 0 or not proc.stdout.strip():
            raise Exception(f"Scraper subprocess failed: {proc.stderr[-300:]}")
        
        # Get last non-empty line (ignore RSS warning lines)
        output_lines = [l for l in proc.stdout.strip().splitlines() if l.startswith('{')]
        if not output_lines:
            raise Exception("No JSON output from scraper subprocess")
        media_info = _json.loads(output_lines[-1])
        
        adverse_hits = media_info.get('all_hits', [])
        summary = {
            'risk_level': media_info.get('risk_level', 'CLEAR'),
            'risk_score': media_info.get('risk_score', 0),
            'total_hits': media_info.get('total_hits', 0),
            'recommendation': media_info.get('recommendation', ''),
            # what was searched and how the articles were judged — the analyst
            # needs this to rely on a CLEAR
            'mentions': media_info.get('mentions', []),
            'mentions_count': media_info.get('mentions_count', 0),
            'unrelated_filtered': media_info.get('unrelated_filtered', 0),
            'articles_reviewed': media_info.get('articles_reviewed', 0),
            'queries': media_info.get('queries', [name]),
            'sources_used': media_info.get('sources_used', []),
            'sources_failed': media_info.get('sources_failed', []),
            'searched_at': datetime.utcnow().strftime('%Y-%m-%d %H:%M UTC'),
        }
        
        # User Requirement: update DB with result
        execute_db(f"UPDATE screening_results SET adverse_media = {param}, adverse_media_summary = {param} WHERE id = {param}", 
                  (json.dumps(adverse_hits), json.dumps(summary), result_id))
    except Exception as e:
        logger.error(f"Adverse media scraper crashed: {e}")
        adverse_hits = []
        summary = {
            'risk_level': 'TIMEOUT',
            'risk_score': 0,
            'total_hits': 0,
            'recommendation': 'Media search temporarily unavailable. Please try again later.'
        }
        # update DB with TIMEOUT status — never leave it PENDING
        try:
            execute_db(f"UPDATE screening_results SET adverse_media = {param}, adverse_media_summary = {param} WHERE id = {param}", 
                      (json.dumps(adverse_hits), json.dumps(summary), result_id))
        except Exception as db_err:
            logger.error(f"Failed to update db with TIMEOUT status: {db_err}")
    finally:
        # Always return a valid response — never return 500
        return jsonify({
            'status': 'completed',
            'summary': summary,
            'hits': adverse_hits
        })

@screening_bp.route('/api/stats')
@login_required
@permission_required('screening', level='edit')
def api_screening_stats():
    res = query_db("SELECT COUNT(*) as count FROM screening_watchlist WHERE is_active = 1", one=True)
    return jsonify({'watchlist_count': res['count'] if res else 0})

@screening_bp.route('/download_report/<int:id>')
@login_required
@permission_required('screening', level='view')
def download_report(id):
    param = get_param_style()
    result = query_db(f"SELECT * FROM screening_results WHERE id = {param}", (id,), one=True)
    
    if not result:
        flash(gettext('Screening result not found'), 'error')
        return redirect(url_for('screening.dashboard'))
        
    matches = json.loads(result['matches']) if isinstance(result['matches'], str) else result['matches']
    from screening.source_mask import mask_matches as _mask_matches
    matches = _mask_matches(matches)
    if matches:
        matches = sorted(matches, key=lambda x: x.get('match_score', 0) if isinstance(x, dict) else 0, reverse=True)

    adverse_hits = []
    if result['adverse_media']:
        try:
            adverse_hits = json.loads(result['adverse_media']) if isinstance(result['adverse_media'], str) else result['adverse_media']
            if adverse_hits:
                adverse_hits = sorted(adverse_hits, key=lambda x: x.get('risk_score', 0), reverse=True)
        except Exception:
            adverse_hits = []

    input_warnings = []
    try:
        md = result.get('match_details')
        md = json.loads(md) if isinstance(md, str) and md else (md or {})
        input_warnings = [w for w in (md.get('input_warnings') or []) if isinstance(w, dict)]
    except Exception:
        input_warnings = []
    try:      # P4-1
        incomplete_reasons = [w for w in (md.get('incomplete_reasons') or []) if isinstance(w, dict)]
    except Exception:
        incomplete_reasons = []
    if not incomplete_reasons and result.get('screening_result') == 'INCOMPLETE':
        incomplete_reasons = [{'en': 'A source was unavailable during this screening.', 'ar': 'مصدر ماكانش متاح وقت الفحص.'}]
    # P4-2 / P4-3 / G9: workflow block for hits saved before Phase 4
    try:
        from screening import workflow as _wf
        _inp = (md.get('inputs') or {}) if isinstance(md, dict) else {}
        for _m in matches or []:
            if isinstance(_m, dict) and not _m.get('workflow'):
                _m['workflow'] = _wf.view(_m, _inp)
    except Exception:
        pass
    return render_template('screening/report.html', result=result, matches=matches, adverse_hits=adverse_hits,
                           input_warnings=input_warnings, incomplete_reasons=incomplete_reasons)

# ==== P4-7 (p4-evidence): evidence pack ========================================================
@screening_bp.route('/result/<int:id>/evidence-pack')
@login_required
@permission_required('screening', level='view')
def evidence_pack(id):
    """One PDF with everything an examiner needs about this screening; its SHA-256 is printed on
    every page and recorded."""
    from screening import evidence_pack as EP
    content, digest = EP.build(id)
    if not content:
        flash(gettext('Screening result not found'), 'error')
        return redirect(url_for('screening.dashboard'))
    try:
        pdf = EP.render_pdf(content, digest, current_user.get_full_name(), current_app.root_path + '/')
    except Exception as e:
        logger.error(f"evidence pack PDF failed for result {id}: {e}")
        flash(gettext('The evidence pack could not be generated.'), 'error')
        return redirect(url_for('screening.view_result', id=id))
    import hashlib as _hl
    EP.record(id, digest, current_user.id, len(pdf), pdf_sha256=_hl.sha256(pdf).hexdigest())
    _audit('Evidence pack generated', id, f"Result #{id} evidence pack sha256={digest}")
    return send_file(io.BytesIO(pdf), mimetype='application/pdf', as_attachment=True,
                     download_name=f"evidence_pack_{id}_{datetime.now():%Y%m%d_%H%M}.pdf")
# ==== end P4-7 ================================================================================


@screening_bp.route('/update_watchlist', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def update_watchlist():
    if not current_user.is_admin() and not current_user.is_compliance_officer():
         return jsonify({'error': 'Access denied'}), 403

    source_id = request.form.get('source_id')
    user_id = current_user.id

    from config import get_config
    cfg = get_config()
    db_config = dict(cfg.POSTGRES_CONFIG)

    def _run_sync(source_id, user_id, db_config):
        try:
            from screening.data_updater_enhanced import EnhancedDataUpdater
            updater = EnhancedDataUpdater(db_config)
            count = updater.update_watchlist(
                source_id=int(source_id) if source_id else None,
                user_id=user_id
            )
            updater.close_db()  # was .close() - method does not exist; broke ES-sync trigger after every manual sync
            trigger_es_incremental_sync()
            import logging
            logging.getLogger(__name__).info(
                f'[SYNC COMPLETE] source_id={source_id} records={count}'
            )
        except Exception as e:
            import traceback, logging
            logging.getLogger(__name__).error(
                f'[SYNC FAILED] source_id={source_id} error={traceback.format_exc()}'
            )

    t = threading.Thread(target=_run_sync, args=(source_id, user_id, db_config), daemon=True)
    t.start()

    source_label = f'source #{source_id}' if source_id else 'all sources'
    flash(gettext('Sync started for %(source_label)s. This runs in the background — check logs or refresh in a minute.', source_label=source_label), 'success')
    return redirect(url_for('screening.data_sources'))


# ============================================================================
# DATA SOURCES MANAGEMENT (PostgreSQL Dev Environment)
# ============================================================================

@screening_bp.route('/data-sources')
@login_required
@permission_required('screening', level='view')
def data_sources_dev():
    """Orphaned duplicate of /screening/sources — its template
    (screening/data_sources.html) was never added and nothing in the UI
    links here, so it 500'd with TemplateNotFound for anyone who hit the
    URL directly. /screening/sources (sources.html) already covers the
    same data."""
    return redirect(url_for('screening.data_sources'))


@screening_bp.route('/source-logs/<source>')
@login_required
@permission_required('screening', level='view')
def view_source_logs(source):
    """View update logs for a specific data source"""
    param = get_param_style()
    
    try:
        logs = query_db(
            f"SELECT * FROM screening_update_logs WHERE source_name = {param} ORDER BY update_started_at DESC LIMIT 50",
            (source,)
        )
    except Exception:
        logs = []
    
    return render_template('screening/history.html', screenings=logs, page=1)


import threading
import uuid
import pandas as pd
from flask import jsonify

# ---- P4-9 bulk screening (p4-bulk) ------------------------------------------------------
# Jobs and rows live in screening_bulk_jobs / screening_bulk_rows (any web worker shows the
# progress, a restart loses nothing); the run is a separate process
# (scripts/bulk_screening_worker.py); every row ends DONE / FAILED / SKIPPED with its reason.
from flask import current_app
from database.db import get_db, query_db


def _bulk_store():
    from screening import bulk_jobs as BJ
    from screening import list_versions as LV
    return BJ.SqlStore(LV.connect())


def _bulk_close(store):
    try:
        store.conn.close()
    except Exception:
        pass


def _bulk_job_or_abort(store, job_id):
    from flask import abort
    j = store.job(job_id)
    if not j:
        abort(404)
    if not (current_user.is_admin() or CL.can_approve(current_user)
            or int(j.get('created_by') or 0) == int(current_user.id)):
        abort(403)
    return j


def _bulk_launch(job_id):
    """Start the background worker for a job (detached: a web restart does not stop it)."""
    import subprocess
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    logdir = os.path.join(base, 'logs')
    os.makedirs(logdir, exist_ok=True)
    out = open(os.path.join(logdir, f'bulk_{job_id[:8]}.log'), 'ab')
    subprocess.Popen([sys.executable, os.path.join(base, 'scripts', 'bulk_screening_worker.py'), '--job', job_id],
                     cwd=base, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                     start_new_session=True, close_fds=True)


@screening_bp.route('/bulk-upload', methods=['GET', 'POST'])
@limiter.limit('10 per minute')
@login_required
@permission_required('screening')
@permission_required('screening', level='edit')
def bulk_screening_upload():
    """Bulk screening step 1: upload a CSV / Excel file (the rows are stored, nothing runs yet)."""
    from screening import bulk_jobs as BJ
    if request.method == 'POST':
        f = request.files.get('file')
        if not f or not f.filename:
            flash(gettext('No selected file'), 'error')
            return redirect(request.url)
        try:
            f.stream.seek(0, 2)
            _size = f.stream.tell()
            f.stream.seek(0)
        except Exception:
            _size = request.content_length or 0
        if _size > BJ.MAX_UPLOAD_BYTES:
            flash(gettext('The file is larger than 10 MB; split it into smaller files.'), 'error')
            return redirect(request.url)
        try:
            headers, rows = BJ.read_file(f.stream, f.filename)
        except ValueError as e:
            flash(gettext('The file could not be used: %(why)s', why=str(e)), 'error')
            return redirect(request.url)
        if not rows:
            flash(gettext('The file has no rows.'), 'error')
            return redirect(request.url)
        store = _bulk_store()
        try:
            jid = store.create_job(current_user.id, f.filename, headers, rows)
        finally:
            _bulk_close(store)
        _audit('BULK_UPLOAD', None, f'job {jid}: {f.filename} ({len(rows)} rows)')
        return redirect(url_for('screening.bulk_map', job_id=jid))
    store = _bulk_store()
    try:
        c = store._c()
        if current_user.is_admin() or CL.can_approve(current_user):
            c.execute("""SELECT j.*, NULLIF(trim(coalesce(u.first_name,'') || ' ' || coalesce(u.last_name,'')), '') AS created_by_name FROM screening_bulk_jobs j
                         LEFT JOIN users u ON u.id = j.created_by ORDER BY j.created_at DESC LIMIT 30""")
        else:
            c.execute("""SELECT j.*, NULLIF(trim(coalesce(u.first_name,'') || ' ' || coalesce(u.last_name,'')), '') AS created_by_name FROM screening_bulk_jobs j
                         LEFT JOIN users u ON u.id = j.created_by WHERE j.created_by = %s
                         ORDER BY j.created_at DESC LIMIT 30""", (current_user.id,))
        jobs = [dict(r) for r in c.fetchall()]
        store.conn.commit()
    except Exception as e:
        logger.warning(f'[BULK] job list unavailable: {e}')
        jobs = []
    finally:
        _bulk_close(store)
    return render_template('screening/bulk_upload.html', jobs=jobs, max_rows=BJ.MAX_ROWS)


@screening_bp.route('/bulk/<job_id>/map', methods=['GET', 'POST'])
@login_required
@permission_required('screening', level='edit')
def bulk_map(job_id):
    """Bulk screening step 2: which column holds what, then the input check (no screening yet)."""
    from screening import bulk_jobs as BJ
    store = _bulk_store()
    try:
        j = _bulk_job_or_abort(store, job_id)
        headers = j.get('headers') or []
        if j['status'] not in ('MAPPING', 'READY'):
            return redirect(url_for('screening.bulk_job', job_id=job_id))
        if request.method == 'POST':
            mapping = {}
            for fld in BJ.FIELDS:
                h = request.form.get(f'map_{fld}') or ''
                if h and h in headers:
                    mapping[fld] = h
            default_type = 'ENTITY' if request.form.get('default_type') == 'ENTITY' else 'INDIVIDUAL'
            try:
                summary = BJ.prepare(store, job_id, mapping, default_type)
            except ValueError as e:
                flash(gettext('%(why)s', why=str(e)), 'error')
                return redirect(request.url)
            _audit('BULK_MAPPED', None, f'job {job_id}: {summary}')
            return redirect(url_for('screening.bulk_job', job_id=job_id))
        mapping = j.get('column_map') or BJ.guess_mapping(headers)
        sample = [r for _n, r in store.raw_rows(job_id)[:5]]
        return render_template('screening/bulk_map.html', job=j, headers=headers, mapping=mapping,
                               fields=BJ.FIELDS, sample=sample)
    finally:
        _bulk_close(store)


@screening_bp.route('/bulk/<job_id>')
@login_required
@permission_required('screening', level='view')
def bulk_job(job_id):
    """Bulk screening: summary before the run, progress while it runs, report after."""
    from screening import bulk_jobs as BJ
    store = _bulk_store()
    try:
        j = _bulk_job_or_abort(store, job_id)
        prog = BJ.progress_of(store, job_id)
        rows = store.rows_for_report(job_id, flagged_only=True) if prog['finished'] else []
        return render_template('screening/bulk_job.html', job=j, prog=prog, rows=rows,
                               summary=j.get('summary') or {})
    finally:
        _bulk_close(store)


@screening_bp.route('/bulk/<job_id>/start', methods=['POST'])
@limiter.limit('6 per minute')
@login_required
@permission_required('screening', level='edit')
def bulk_start(job_id):
    """Start (or resume) the background run of a job."""
    from screening import bulk_jobs as BJ
    store = _bulk_store()
    try:
        j = _bulk_job_or_abort(store, job_id)
        st = j['status']
        _busy = [x for x in store.running_jobs(exclude=job_id) if not BJ.is_stale(x)]
        if st == 'RUNNING' and not BJ.is_stale(j):
            flash(gettext('This file is already being screened.'), 'info')
        elif st in ('READY', 'PAUSED', 'RUNNING', 'DONE_WITH_GAP') and len(_busy) >= BJ.MAX_CONCURRENT:
            flash(gettext('%(n)s bulk files are being screened now (the limit is %(max)s). Start this one when one of them has finished.',
                          n=len(_busy), max=BJ.MAX_CONCURRENT), 'warning')
        elif st in ('READY', 'PAUSED', 'RUNNING', 'DONE_WITH_GAP'):
            # daily screening limit: the whole file or nothing (rows already counted are not counted again)
            from screening.limits import consume_job as _consume_job
            _p = BJ.progress_of(store, job_id)
            _consume_job(f'name:{job_id}', int(_p.get('done') or 0) + int(_p.get('failed') or 0)
                         + int(_p.get('pending') or 0), 'name')
            if st == 'DONE_WITH_GAP':
                _n = store.retry_failed(job_id)       # resume = screen the failed rows again
                st = 'PAUSED'
                if _n:
                    flash(gettext('%(n)s failed rows will be screened again.', n=_n), 'info')
            store.set_status(job_id, st, started_by=current_user.id)
            _bulk_launch(job_id)
            _audit('BULK_START', None, f'job {job_id} ({st})')
            flash(gettext('Screening started in the background. You can leave this page.'), 'success')
        else:
            flash(gettext('This file cannot be started in its current state.'), 'warning')
    finally:
        _bulk_close(store)
    return redirect(url_for('screening.bulk_job', job_id=job_id))


@screening_bp.route('/bulk/<job_id>/cancel', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def bulk_cancel(job_id):
    store = _bulk_store()
    try:
        j = _bulk_job_or_abort(store, job_id)
        if j['status'] in ('MAPPING', 'READY', 'RUNNING', 'PAUSED'):
            store.set_status(job_id, 'CANCELLED')
            _audit('BULK_CANCEL', None, f'job {job_id}')
            flash(gettext('Cancelled. Rows already screened keep their results.'), 'info')
    finally:
        _bulk_close(store)
    return redirect(url_for('screening.bulk_job', job_id=job_id))


@screening_bp.route('/bulk-upload-status/<job_id>', methods=['GET'])
@login_required
@permission_required('screening', level='view')
def bulk_upload_status(job_id):
    """Progress of a job (polled by the job page)."""
    from screening import bulk_jobs as BJ
    store = _bulk_store()
    try:
        _bulk_job_or_abort(store, job_id)
        return jsonify(BJ.progress_of(store, job_id))
    finally:
        _bulk_close(store)


@screening_bp.route('/bulk/<job_id>/live', methods=['GET'])
@login_required
@permission_required('screening', level='view')
def bulk_live(job_id):
    """Hits, incomplete screenings and failed rows found so far (after row `after`), while the job runs: the
    analyst starts reviewing them before the whole file is done."""
    store = _bulk_store()
    try:
        _bulk_job_or_abort(store, job_id)
        after = request.args.get('after', default=0, type=int) or 0
        rows = store.rows_for_report(job_id, flagged_only=True, after=after)[:200]
        out = [{'row_no': r['row_no'], 'name': r.get('name'), 'customer_ref': r.get('customer_ref') or '',
                'status': r.get('status'), 'result': r.get('result_status') or '',
                'label': gettext(r.get('result_status') or 'FAILED'),
                'score': round(float(r.get('highest_score') or 0)), 'matches': r.get('match_count') or 0,
                'error': (r.get('error') or '')[:200],
                'url': (url_for('screening.view_result', id=r['screening_result_id'])
                        if r.get('screening_result_id') else None)}
               for r in rows]
        return jsonify({'rows': out, 'last': max([after] + [r['row_no'] for r in rows])})
    finally:
        _bulk_close(store)


@screening_bp.route('/bulk-results/<job_id>', methods=['GET'])
@login_required
@permission_required('screening')
def bulk_results_view(job_id):
    """Old link: the report is on the job page."""
    return redirect(url_for('screening.bulk_job', job_id=job_id))


@screening_bp.route('/bulk/<job_id>/export')
@login_required
@permission_required('screening', level='view')
def bulk_export(job_id):
    """Excel: summary, hits / incomplete / failed rows, every row."""
    from screening import bulk_jobs as BJ
    store = _bulk_store()
    try:
        j = _bulk_job_or_abort(store, job_id)
        out = BJ.export_xlsx(store, job_id)
    finally:
        _bulk_close(store)
    _audit('BULK_EXPORT', None, f'job {job_id}')
    base = re.sub(r'[^A-Za-z0-9_.-]+', '_', (j.get('filename') or 'bulk').rsplit('.', 1)[0])[:60]
    return send_file(out, download_name=f'bulk_screening_{base}_{job_id[:8]}.xlsx', as_attachment=True,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


@screening_bp.route('/bulk-template')
@login_required
@permission_required('screening', level='view')
def bulk_template():
    """Sample bulk screening file (invented names)."""
    import pandas as pd
    from io import BytesIO
    df = pd.DataFrame({
        'Name': ['Ahmed Mohamed Ali', 'Example Trading Company'],
        'Type': ['Individual', 'Entity'],
        'DOB': ['1980-01-01', ''],
        'Nationality': ['Egypt', 'Egypt'],
        'ID': ['', ''],
        'Customer ref': ['C-0001', 'M-0001'],
    })
    output = BytesIO()
    with pd.ExcelWriter(output, engine='openpyxl') as writer:
        df.to_excel(writer, index=False, sheet_name='Sheet1')
    output.seek(0)
    return send_file(output, download_name='bulk_screening_template.xlsx', as_attachment=True,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
# ---- end P4-9 bulk screening ---------------------------------------------------------------


@screening_bp.route('/api/scrape-all', methods=['POST'])
@limiter.limit('5 per hour')
@login_required
@permission_required('screening', level='edit')
def api_scrape_all():
    """
    API endpoint to manually trigger scraping of all sources
    """
    if not current_user.is_admin() and not current_user.is_compliance_officer():
        return jsonify({'success': False, 'error': 'Access denied'}), 403
    
    try:
        import subprocess
        result = subprocess.run(
            [sys.executable, os.path.join(BASE_DIR, 'scripts', 'scrape_all_sources.py')],
            capture_output=True,
            text=True,
            timeout=1800  # 30 minute timeout
        )
        
        if result.returncode == 0:
            return jsonify({
                'success': True,
                'message': 'All sources scraped successfully',
                'total_added': 0,
                'total_updated': 0
            })
        else:
            return jsonify({
                'success': False,
                'error': result.stderr
            }), 500
        
    except Exception as e:
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


@screening_bp.route('/api/scrape-source', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def api_scrape_source():
    """
    API endpoint to auto-scrape data from a source URL.
    For OpenSanctions: uses GlobalPEPImporter (CSV) to import PEP data.
    For others: downloads the file from source_url and imports it.
    """
    if not current_user.is_admin() and not current_user.is_compliance_officer():
        return jsonify({'success': False, 'error': 'Access denied'}), 403
    
    try:
        data = request.get_json()
        source_name = data.get('source')
        
        if not source_name:
            return jsonify({'success': False, 'error': 'Source name required'}), 400
        
        # Get the source info from DB using abstraction
        param = get_param_style()
        source_row = query_db(f'SELECT * FROM screening_data_sources WHERE source_name = {param}', (source_name,), one=True)
        
        if not source_row:
             # Fallback for legacy source names or if DB is empty
             if source_name in ['opensanctions', 'opensanctions_pep', 'sanctions', 'pep', 'un']:
                 pass # Allow these known sources even if DB record is missing (auto-heal)
             else:
                return jsonify({'success': False, 'error': f'Source not found: {source_name}'}), 404

        if source_name in ('internal_blacklist', 'internal_pep') or (source_row and source_row.get('source_type') == 'CUSTOM'):
            return jsonify({
                'success': False,
                'error': f'{source_name} has no external URL to scrape — it is populated via the Bulk Upload feature instead.'
            }), 400

        if source_name in ['opensanctions', 'opensanctions_pep', 'sanctions', 'pep', 'un']:
            # Use EnhancedDataUpdater like all other sources.
            # NOTE: Config has no flat POSTGRES_HOST/POSTGRES_PORT/... attributes
            # (only the nested POSTGRES_CONFIG dict) — getattr(cfg, 'POSTGRES_PORT', 6432)
            # used to silently return the hardcoded fallback every time, including the
            # wrong port 6432. Use the same dict the app itself connects with instead.
            from config import get_config
            cfg = get_config()
            db_config = dict(cfg.POSTGRES_CONFIG)
            # Get source_id from DB row
            sid = source_row['id'] if source_row else None

            task_id = str(uuid.uuid4())

            def run_opensanctions_sync(tid, source_id, dbc):
                try:
                    update_task_status(tid, 'processing', f'Connecting to {source_name}...', 2, 100)
                    from screening.data_updater_enhanced import EnhancedDataUpdater
                    updater = EnhancedDataUpdater(dbc, task_id=tid)
                    update_task_status(tid, 'processing', f'Downloading {source_name} data... (0 records)', 5, 100)
                    result = updater.update_watchlist(source_id=source_id, user_id=1)
                    msg = f"Done: {result.get('added',0)} added, {result.get('updated',0)} updated"
                    trigger_es_incremental_sync()
                    update_task_status(tid, 'completed', msg, 100, 100, result=result)
                except Exception as e:
                    update_task_status(tid, 'failed', str(e))

            thread = threading.Thread(target=run_opensanctions_sync, args=(task_id, sid, db_config))
            thread.daemon = True
            thread.start()

            return jsonify({'success': True, 'task_id': task_id, 'message': f"Syncing {source_name} started..."})

        elif source_name == 'emlcu':
            # Use the specialized EMLCU scraper which handles website parsing
            # We must import it locally to avoid circular imports if any
            
            task_id = str(uuid.uuid4())
            
            def run_emlcu_scrape_task(tid):
                try:
                    cleanup_old_tasks()
                    update_task_status(tid, 'processing', 'Initializing EMLCU scraper...', 0, 100)
                    
                    # Import here
                    sys.path.append(os.path.join(os.path.dirname(os.path.dirname(__file__)), 'screening'))
                    from emlcu_scraper_production import EMLCUScraperFixed
                    
                    scraper = EMLCUScraperFixed()
                    update_task_status(tid, 'processing', 'Searching for latest EMLCU list...', 20, 100)
                    
                    # Download file without parsing first
                    file_path = scraper.download_only()
                    
                    if not file_path:
                        raise Exception("Failed to download EMLCU file")
                        
                    update_task_status(tid, 'processing', 'File downloaded. Starting import...', 50, 100)
                    
                    # Import
                    scripts_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'scripts')
                    if scripts_dir not in sys.path: sys.path.append(scripts_dir)
                    from import_sanctions_file import import_sanctions_file
                    
                    def progress_callback(stage, data):
                        if stage == 'importing':
                            processed = data.get('processed', 0)
                            total = data.get('total', 1)
                            pct = 50 + (processed / total * 40)
                            update_task_status(tid, 'processing', f"Importing: {processed} records", int(pct), 100)
                    
                    stats = import_sanctions_file(file_path, 'emlcu', progress_callback=progress_callback)
                    
                    result_msg = f"Import complete: {stats.get('added', 0)} added, {stats.get('updated', 0)} updated"
                    update_task_status(tid, 'completed', result_msg, result=stats)
                    
                except Exception as e:
                    import traceback
                    traceback.print_exc()
                    update_task_status(tid, 'failed', str(e))
            
            thread = threading.Thread(target=run_emlcu_scrape_task, args=(task_id,))
            thread.daemon = True
            thread.start()
            
            return jsonify({'success': True, 'task_id': task_id, 'message': "Syncing EMLCU (Advanced Scraper)..."})

        else:
            # For UN, OFAC, EU, HMT: background auto-scrape
            source_url = source_row['source_url'] if source_row else None
            
            if not source_url:
                urls = {
                    'un': 'https://scsanctions.un.org/resources/xml/en/consolidated.xml',
                    'ofac': 'https://sanctionslistservice.ofac.treas.gov/api/publicationpreview/exports/sdn.xml',
                    'eu': 'https://webgate.ec.europa.eu/fsd/fsf/public/files/xmlFullSanctionsList_1_1/content%stoken=dG9rZW4tMjAxNw',
                    # UK: the FCDO UK Sanctions List is the only UK source (the OFSI consolidated
                    # list was retired in favour of it)
                    'hmt': 'https://sanctionslist.fcdo.gov.uk/docs/UK-Sanctions-List.xml'
                    # EMLCU handled above
                }
                for k, v in urls.items():
                    if k in source_name.lower():
                        source_url = v
                        break
            
            if not source_url:
                return jsonify({'success': False, 'error': f'Source URL not found for {source_name}'}), 400

            # Mapping is now standardized to slugs (un, ofac, eu, hmt, emlcu)
            source_key = source_name
            
            task_id = str(uuid.uuid4())
            thread = threading.Thread(target=run_async_auto_scrape, args=(task_id, source_name, source_url, source_key))
            thread.daemon = True
            thread.start()
            
            return jsonify({'success': True, 'task_id': task_id, 'message': f"Syncing {source_name}..."})
        
    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        print(f"\n🚨 FATAL SCRAPER ERROR ({source_key}):\n{error_details}\n")
        logger.error(f"Scraper failed for {source_key}: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


# ============================================================================
# EMLCU FILE UPLOAD
# ============================================================================

@screening_bp.route('/api/upload-sanctions', methods=['POST'])
@login_required
@permission_required('screening', level='admin')
def upload_sanctions():
    """
    Generic API endpoint to upload sanctions files (XML/XLSX).
    Requires 'source' form field (un, ofac, eu, hmt, emlcu).
    """
    try:
        if 'file' not in request.files:
            return jsonify({'success': False, 'error': 'No file uploaded'}), 400
        
        file = request.files['file']
        source = request.form.get('source')
        
        if file.filename == '':
            return jsonify({'success': False, 'error': 'No file selected'}), 400
            
        if not source:
            return jsonify({'success': False, 'error': 'No source specified'}), 400

        # Validate file extension based on source
        valid_exts = {
            'un': '.xml',
            'ofac': '.xml',
            'eu': '.xml',
            'hmt': '.xml',
            'emlcu': '.xlsx',
            'internal_blacklist': '.csv',
            'internal_pep': '.csv'
        }
        
        if source not in valid_exts:
             return jsonify({'success': False, 'error': f'Invalid source: {source}'}), 400
             
        ext = valid_exts[source]
        if not file.filename.lower().endswith(ext):
            return jsonify({'success': False, 'error': f'Invalid file type. Expected {ext} for {source}'}), 400
        
        # Save to temp location
        import tempfile
        upload_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'uploads')
        os.makedirs(upload_dir, exist_ok=True)
        
        timestamp = __import__('datetime').datetime.now().strftime('%Y%m%d_%H%M%S')
        # Determine extension for saving. source_key doesn't exist in this
        # function (that was the bug — only upload_source_file() defines
        # that name; this function's variable is source) and crashed every
        # upload with NameError before it ever reached the import step.
        if source in ('internal_blacklist', 'internal_pep'):
            if file.filename.lower().endswith('.xlsx') or file.filename.lower().endswith('.xls'):
                _ext = '.xlsx'
            else:
                _ext = '.csv'
        else:
            _ext = valid_exts.get(source, '.xml')
        safe_filename = f"{source}_upload_{timestamp}{_ext}"
        file_path = os.path.join(upload_dir, safe_filename)
        file.save(file_path)

        # Run import
        from scripts.import_sanctions_file import import_sanctions_file, DB_CONFIG
        
        # Use existing DB config matching the app app context if possible, 
        # or fall back to script's default. 
        # For now we rely on the script's own DB connection logic which is robust.
        
        # Handle internal lists differently
        if source in ['internal_blacklist', 'internal_pep']:
            # Import to internal table first
            from screening.internal_upload_handler import handle_internal_upload
            stats = handle_internal_upload(file_path, source)
            
            # Auto-sync to screening_watchlist
            import subprocess
            sync_result = subprocess.run([
                sys.executable,
                os.path.join(BASE_DIR, 'scripts', 'sync_internal_to_watchlist.py')
            ], capture_output=True, text=True)
            if sync_result.returncode != 0:
                logger.error(f"sync_internal_to_watchlist failed: {sync_result.stderr[-500:]}")
            trigger_es_incremental_sync()
        else:
            # External sources use existing import
            stats = import_sanctions_file(file_path, source)
        
        return jsonify({
            'success': True,
            'source': stats.get('source', source),
            'added': stats.get('added', 0),
            'updated': stats.get('updated', 0),
            'total': stats.get('total_processed', 0),
            'message': f"Import successful: {stats.get('added', 0)} added, {stats.get('updated', 0)} updated"
        })

    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        failed_source = locals().get('source', 'unknown')
        print(f"\n🚨 FATAL SCRAPER ERROR ({failed_source}):\n{error_details}\n")
        logger.error(f"Scraper failed for {failed_source}: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500


# Keep the old generic route for compatibility if needed, or remove it%s
# For now, we'll keep the EMLCU specific one as legacy or redirect logic%s
# Actually, let's keep EMLCU specific route if the UI uses it, but we are rewriting the UI to use the new one.
# So I will replacing upload_emlcu with the generic one or just add it before/after%s
# The user wants "button infront of each source list".
# I'll keep upload_emlcu for backward compat if I didn't delete the old UI code yet. 
# But I will replace the block I see in the view_file output.

@screening_bp.route('/api/upload-source', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def upload_source_file():
    """
    Handle manual file upload for a specific source asynchronously.
    Returns a task_id to poll for status.
    """
    if not current_user.is_admin() and not current_user.is_compliance_officer():
        return jsonify({'success': False, 'error': 'Access denied'}), 403
    
    try:
        if 'file' not in request.files:
            return jsonify({'success': False, 'error': 'No file part'}), 400
            
        file = request.files['file']
        source = request.form.get('source')
        
        if file.filename == '':
            return jsonify({'success': False, 'error': 'No selected file'}), 400
            
        if not source:
            return jsonify({'success': False, 'error': 'No source specified'}), 400

        # Validate file extension based on source
        valid_exts = {
            'un': '.xml',
            'ofac': '.xml',
            'eu': '.xml',
            'hmt': '.xml',
            'emlcu': '.xlsx',
            'internal_blacklist': '.csv',
            'internal_pep': '.csv'
        }
        
        # Check source prefix or exact match
        source_key = None
        if 'un_' in source or source == 'un': source_key = 'un'
        elif 'ofac' in source: source_key = 'ofac'
        elif 'eu_' in source or source == 'eu': source_key = 'eu'
        elif 'hmt' in source or 'uk' in source: source_key = 'hmt'
        elif 'emlcu' in source: source_key = 'emlcu'
        elif source == 'internal_pep': source_key = 'internal_pep'
        elif 'internal' in source or 'custom' in source: source_key = 'internal_blacklist'
        
        if not source_key:
             return jsonify({'success': False, 'error': f'Unsupported source type: {source}'}), 400
             
        # Validate extension
        if source_key in ('internal_blacklist', 'internal_pep'):
            if not (file.filename.lower().endswith('.csv') or file.filename.lower().endswith('.xlsx') or file.filename.lower().endswith('.xls')):
                return jsonify({'success': False, 'error': 'Invalid file. Requires CSV or Excel file.'}), 400
        else:
            ext = valid_exts.get(source_key, '.xml')
            if not file.filename.lower().endswith(ext):
                 # For EMLCU allow any Excel variant (.xls, .xlsm, .xlsa, etc.)
                 if source_key == 'emlcu' and any(file.filename.lower().endswith(e) for e in ['.xls', '.xlsm', '.xlsa', '.xlsx']):
                     pass
                 else:
                    return jsonify({'success': False, 'error': f'Invalid file type. Expected {ext} for {source}'}), 400
        
        # Save to temp location
        upload_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'uploads')
        os.makedirs(upload_dir, exist_ok=True)
        
        timestamp = __import__('datetime').datetime.now().strftime('%Y%m%d_%H%M%S')
        # Determine extension for saving
        if source_key in ('internal_blacklist', 'internal_pep'):
            if file.filename.lower().endswith('.xlsx') or file.filename.lower().endswith('.xls'):
                _ext = '.xlsx'
            else:
                _ext = '.csv'
        else:
            _ext = valid_exts.get(source_key, '.xml')
        safe_filename = f"{source}_upload_{timestamp}{_ext}"
        file_path = os.path.join(upload_dir, safe_filename)
        file.save(file_path)
        
        # Generate Task ID
        task_id = str(uuid.uuid4())
        
        # Start async thread
        thread = threading.Thread(target=run_async_import, args=(task_id, file_path, source_key))
        thread.daemon = True # Allow app to exit even if thread is running
        thread.start()
        
        return jsonify({
            'success': True,
            'task_id': task_id,
            'message': 'Upload started. Processing in background...'
        })

    except Exception as e:
        import traceback
        error_details = traceback.format_exc()
        # source_key is only assigned at line ~1650, after the file/source
        # form fields are read — an exception before that point would still
        # crash this handler with NameError without this fallback.
        failed_source = locals().get('source_key') or locals().get('source', 'unknown')
        print(f"\n🚨 FATAL SCRAPER ERROR ({failed_source}):\n{error_details}\n")
        logger.error(f"Scraper failed for {failed_source}: {e}")
        traceback.print_exc()
        return jsonify({
            'success': False,
            'error': str(e)
        }), 500

@screening_bp.route('/api/task_status/<task_id>', methods=['GET'])
@login_required
@permission_required('screening', level='view')
def get_task_status(task_id):
    try:
        conn = _get_task_db_conn()
        cur = conn.cursor()
        cur.execute("SELECT status, message, progress, total, result FROM screening_tasks WHERE task_id = %s", (task_id,))
        row = cur.fetchone()
        cur.close()
        conn.close()
        if row:
            return jsonify({
                'success': True,
                'status': row[0],
                'message': row[1] or '',
                'progress': row[2] or 0,
                'total': row[3] or 100,
                'result': row[4] or {}
            })
    except Exception:
        pass
    # Fallback to in-memory
    if task_id in TASK_STATUS:
        info = TASK_STATUS[task_id]
        return jsonify({
            'success': True,
            'status': info['status'],
            'message': info.get('message', ''),
            'progress': info.get('progress', 0),
            'total': info.get('total', 0),
            'result': info.get('result', {})
        })
    return jsonify({'success': False, 'error': 'Task not found'}), 404
def upload_emlcu():
    # ... logic ...
    # Wait, I should just redirect this to the new logic if I want cleanlyness, 
    # but the new logic expects 'source' param.
    # I will leave the old one alone and add the new one above it.
    pass

    #     file.save(file_path)
    #     
    #     # Import using the EMLCU importer
    #     import sys
    #     scripts_dir = os.path.join(os.path.dirname(os.path.dirname(__file__)), 'scripts')
    #     if scripts_dir not in sys.path:
    #         sys.path.insert(0, scripts_dir)
    #     
    #     from import_emlcu_excel import import_emlcu_file
        
    #     stats = import_emlcu_file(file_path)
    #     
    #     return jsonify({
    #         'success': True,
    #         'message': 'EMLCU file imported successfully',
    #         'file_name': file.filename,
    #         'stats': {
    #             'added': stats.get('added', 0),
    #             'updated': stats.get('updated', 0),
    #             'total_processed': stats.get('total_processed', 0),
    #             'sheet_stats': stats.get('sheet_stats', {})
    #         }
    #     })
    #     
    # except Exception as e:
    #     import traceback
    #     traceback.print_exc()
    #     return jsonify({
    #         'success': False,
    #         'error': str(e)
    #     })
    #             'error': str(e)
    #         }), 500
@screening_bp.route('/transactions/<customer_id>')
@login_required
@permission_required('screening', level='view')
def view_customer_transactions(customer_id):
    # Fetch customer details
    customer = query_db("SELECT * FROM customers WHERE customer_reference = %s", (customer_id,), one=True)

    if not customer:
        flash(gettext('Customer %(customer_id)s not found', customer_id=customer_id), 'error')
        return redirect(url_for('screening.dashboard'))
        
    # Fetch transactions
    transactions = query_db("SELECT * FROM customer_transactions WHERE customer_id = %s ORDER BY timestamp DESC", (customer_id,))
    
    # Analyze
    analyzer = TransactionAnalyzer()
    alerts = analyzer.analyze_transactions(customer_id, [dict(tx) for tx in transactions])
    stats = analyzer.get_summary_stats([dict(tx) for tx in transactions])
    
    return render_template('screening/customer_transactions.html', 
                           customer=customer, 
                           transactions=transactions,
                           alerts=alerts,
                           stats=stats)

@screening_bp.route('/reports')
@login_required
@permission_required('screening', level='view')
def reports_dashboard():
    # Fetch recent reports or stats for dashboard
    return render_template('screening/reports_dashboard.html')


@screening_bp.route('/reports/kyc-periodic-review')
@login_required
@permission_required('screening', level='view')
def kyc_periodic_review():
    """KYC Periodic Review Summary Report"""
    # Removed web-only get_db, query_db
    import csv, io
    from datetime import date
    
    today = date.today().isoformat()
    
    customers = query_db("""
        SELECT 
            customer_reference, full_name, company_name,
            risk_classification, status, nationality,
            onboarding_date, last_review_date, next_review_date,
            risk_score,
            CASE 
                WHEN next_review_date IS NULL THEN 'NO_REVIEW_DATE'
                WHEN next_review_date < %s THEN 'OVERDUE'
                WHEN next_review_date <= %s THEN 'DUE_SOON'
                ELSE 'UP_TO_DATE'
            END as review_status
        FROM customers
        WHERE status NOT IN ('CLOSED','REJECTED')
        ORDER BY 
            CASE WHEN next_review_date < %s THEN 0
                 WHEN next_review_date IS NULL THEN 1
                 ELSE 2 END,
            next_review_date ASC NULLS LAST
    """, (today, today, today))
    
    # Export as CSV if requested
    if request.args.get('export') == 'csv':
        output = io.StringIO()
        writer = csv.writer(output)
        writer.writerow([
            'Customer Ref', 'Full Name', 'Risk Classification', 'Status',
            'Nationality', 'Onboarding Date', 'Last Review Date',
            'Next Review Date', 'Risk Score', 'Review Status'
        ])
        for c in customers:
            writer.writerow([
                c['customer_reference'],
                c['full_name'] or c['company_name'] or '',
                c['risk_classification'] or '',
                c['status'] or '',
                c['nationality'] or '',
                c['onboarding_date'] or '',
                c['last_review_date'] or '',
                c['next_review_date'] or '',
                c['risk_score'] or '',
                c['review_status']
            ])
        output.seek(0)
        from flask import Response
        return Response(
            output.getvalue(),
            mimetype='text/csv',
            headers={'Content-Disposition': f'attachment; filename=KYC_Periodic_Review_{today}.csv'}
        )
    
    # Summary stats
    total = len(customers)
    overdue = sum(1 for c in customers if c['review_status'] == 'OVERDUE')
    due_soon = sum(1 for c in customers if c['review_status'] == 'DUE_SOON')
    no_date = sum(1 for c in customers if c['review_status'] == 'NO_REVIEW_DATE')
    high_risk = sum(1 for c in customers if c['risk_classification'] == 'HIGH')
    
    stats = {
        'total': total, 'overdue': overdue,
        'due_soon': due_soon, 'no_date': no_date, 'high_risk': high_risk
    }
    
    return render_template('screening/kyc_periodic_review.html',
                           customers=customers, stats=stats, today=today)

@screening_bp.route('/reports/generate/sar', methods=['GET', 'POST'])
@login_required
@permission_required('screening', level='view')
def generate_sar():
    if request.method == 'POST':
        start_date = request.form.get('start_date')
        end_date = request.form.get('end_date')
        
        service = ReportingService()
        report_data = service.generate_suspicious_activity_report(start_date, end_date)
        
        # Add high-score screenings to suspicious_entities for demo
        recent_hits = query_db("""
            SELECT screened_name as name, screening_result as risk_type, 
                   highest_match_score as score, created_at as detected_at
            FROM screening_results 
            WHERE screening_result IN ('CONFIRMED_HIT', 'POTENTIAL_MATCH')
            AND created_at BETWEEN %s AND %s
        """, (start_date, end_date))
        
        report_data['suspicious_entities'] = [dict(hit) for hit in recent_hits]
        report_data['summary_stats']['high_risk_matches'] = len(recent_hits)
        
        if request.form.get('export') == 'csv':
            csv_content = service.export_as_csv(report_data)
            return Response(
                csv_content,
                mimetype="text/csv",
                headers={"Content-disposition": f"attachment; filename=SAR_{start_date}_{end_date}.csv"}
            )
            
        return render_template('screening/sar_preview.html', report=report_data)
        
    return render_template('screening/generate_sar_form.html')


# =========================================================
# URL Management Routes
# =========================================================

@screening_bp.route('/urls')
@login_required
@permission_required('screening', 'view')
def manage_urls():
    """URL management admin page"""
    db = get_db()
    param = "%s" if current_app.config.get('DB_TYPE', 'sqlite') == 'sqlite' else "%s"
    
    sources = query_db("""
        SELECT id, source_name, source_display_name, source_type, source_url, 
               is_active, priority, last_successful_update, update_frequency_hours
        FROM screening_data_sources
        ORDER BY priority
    """)
    
    return render_template('screening/manage_urls.html', sources=sources)


@screening_bp.route('/urls/update', methods=['POST'])
@login_required
@permission_required('screening', level='admin')
def update_source_url():
    """API endpoint to update a source URL"""
    from .url_config_manager import URLConfigManager
    
    data = request.get_json()
    source_id = data.get('source_id')
    new_url = data.get('url')
    notes = data.get('notes')
    validate = data.get('validate', True)
    
    if not source_id or not new_url:
        return jsonify({'success': False, 'error': 'Missing required fields'}), 400
    
    db_path = current_app.config.get('DATABASE')
    manager = URLConfigManager(db_path)
    success = manager.update_url(source_id, new_url, current_user.id, notes, validate)
    
    if success:
        return jsonify({'success': True, 'message': 'URL updated successfully'})
    else:
        return jsonify({'success': False, 'error': 'URL validation failed or update error'}), 400


@screening_bp.route('/urls/validate', methods=['POST'])
@login_required
@permission_required('screening', 'view')
def validate_source_url():
    """API endpoint to validate a URL"""
    from .url_config_manager import URLConfigManager
    
    data = request.get_json()
    url = data.get('url')
    
    if not url:
        return jsonify({'valid': False, 'error': 'URL is required'}), 200

    # Reject non-HTTP URLs and anything resolving to an internal/private address
    # before the server makes an outbound request on the caller's behalf (SSRF guard).
    safe, err = _is_safe_external_url(url)
    if not safe:
        return jsonify({'valid': False, 'error': err, 'skipped': True}), 200

    try:
        import requests as req
        headers = {'User-Agent': 'ComplyNex-CMS/1.0'}
        # Try GET first with stream=True to avoid full load, or HEAD if preferred
        # Many servers block HEAD, so we try GET directly if needed
        try:
            response = req.get(url, timeout=15, stream=True, headers=headers)
        except Exception:
            # Fallback to HEAD if GET fails for some reason
            response = req.head(url, timeout=15, allow_redirects=True, headers=headers)
        
        result = {
            'valid': response.status_code < 400,
            'status_code': response.status_code,
            'content_type': response.headers.get('Content-Type', ''),
            'error': None if response.status_code < 400 else f'HTTP {response.status_code}'
        }
        return jsonify(result)
        
    except req.exceptions.Timeout:
        return jsonify({'valid': False, 'error': 'Request timeout (>15s)', 'status_code': None})
    except req.exceptions.SSLError:
        return jsonify({'valid': False, 'error': 'SSL certificate error', 'status_code': None})
    except req.exceptions.ConnectionError:
        return jsonify({'valid': False, 'error': 'Connection refused or DNS failure', 'status_code': None})
    except Exception as e:
        return jsonify({'valid': False, 'error': str(e)[:100], 'status_code': None})


@screening_bp.route('/urls/history')
@login_required
@permission_required('screening', 'view')
def get_url_history():
    """API endpoint to get URL history"""
    from .url_config_manager import URLConfigManager
    
    source_id = request.args.get('source_id', type=int)
    
    if not source_id:
        return jsonify({'success': False, 'error': 'source_id is required'}), 400
    
    db_path = current_app.config.get('DATABASE')
    manager = URLConfigManager(db_path)
    history = manager.get_url_history(source_id)
    
    return jsonify({'success': True, 'history': history})


# =========================================================
# Audit Log Routes
# =========================================================

@screening_bp.route('/audit-log')
@login_required
@permission_required('screening', 'view')
def audit_log():
    """Audit log viewer page"""
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 20, type=int)
    status_filter = request.args.get('status', '')
    source_filter = request.args.get('source', '')
    
    # Build query
    conditions = []
    params = []
    
    if status_filter:
        conditions.append("dal.status = %s")
        params.append(status_filter)
    
    where_clause = ""
    if conditions:
        where_clause = "WHERE " + " AND ".join(conditions)
    
    # Get total count
    count_sql = f"SELECT COUNT(*) as cnt FROM data_update_audit_log dal {where_clause}"
    total = query_db(count_sql, params, one=True)
    total_count = total['cnt'] if total else 0
    
    # Get paginated records
    offset = (page - 1) * per_page
    params_page = params + [per_page, offset]
    
    records = query_db(f"""
        SELECT dal.*, u.email as initiated_by_user
        FROM data_update_audit_log dal
        LEFT JOIN users u ON dal.initiated_by = u.id
        {where_clause}
        ORDER BY dal.started_at DESC
        LIMIT %s OFFSET %s
    """, params_page)
    
    total_pages = max(1, (total_count + per_page - 1) // per_page)
    
    return render_template('screening/audit_log.html',
        records=records,
        page=page,
        per_page=per_page,
        total_count=total_count,
        total_pages=total_pages,
        status_filter=status_filter,
        source_filter=source_filter
    )


# =============================================================================
# SCREENING WORKFLOW SYSTEM — Queue, History, Whitelist, Unified API
# =============================================================================

HIGH_RISK_THRESHOLD = 70.0  # Matches ≥ this go to queue for review


@screening_bp.route('/queue')
@login_required
@permission_required('screening')
@permission_required('screening', level='edit')
def screening_queue():
    """Queue dashboard — shows pending reviews for matches ≥70%."""
    status_filter = request.args.get('status', '')
    priority_filter = request.args.get('priority', '')
    source_filter = request.args.get('list_source', '')
    assigned_filter = request.args.get('assigned', '')
    
    # Pagination settings
    page = request.args.get('page', 1, type=int)
    per_page = request.args.get('per_page', 25, type=int)
    if per_page not in [25, 50, 100]:
        per_page = 25
    offset = (page - 1) * per_page

    conditions = []
    params = []
    if status_filter:
        conditions.append("q.status = %s")
        params.append(status_filter)
    if priority_filter:
        conditions.append("q.priority = %s")
        params.append(priority_filter)
    if source_filter:
        conditions.append("lower(q.list_source) = lower(%s)")
        params.append(source_filter)
    if assigned_filter:
        conditions.append("q.assigned_to = %s")
        params.append(int(assigned_filter))
    # ---- p4-reports: drill-down from the screening work / list reports ----
    if request.args.get('resolved_by', type=int):
        conditions.append("q.resolved_by = %s")
        params.append(request.args.get('resolved_by', type=int))
    from screening import user_reports as _UR
    _rq_from = _UR._parse_day(request.args.get('date_from', '')[:10])
    _rq_to = _UR._parse_day(request.args.get('date_to', '')[:10])
    if _rq_from:
        conditions.append("q.created_at >= %s::date")
        params.append(_rq_from.isoformat())
    if _rq_to:
        conditions.append("q.created_at < (%s::date + 1)")
        params.append(_rq_to.isoformat())
    # ---- end p4-reports ----

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    # Count unique entities for pagination
    total_res = query_db(f"""
        SELECT COUNT(DISTINCT entity_name || '|' || COALESCE(entity_type, 'Individual')) as cnt 
        FROM screening_queue q 
        {where}
    """, params, one=True)
    total_count = total_res['cnt'] if total_res else 0

    sort_by = request.args.get('sort', 'priority')
    order = request.args.get('order', 'asc').lower()
    if order not in ['asc', 'desc']:
        order = 'asc'

    sql_order = order.upper()
    
    # Sorting logic for unique entities
    if sort_by == 'date':
        entity_sort = f"group_created_at {sql_order}"
    elif sort_by == 'score':
        entity_sort = f"max_score {sql_order}"
    elif sort_by == 'entity':
        entity_sort = f"entity_name {sql_order}"
    elif sort_by == 'priority':
        entity_sort = f"min_priority_order {'ASC' if sql_order == 'ASC' else 'DESC'}"
    else:
        # Default sort: Priority DESC (High first), then Date DESC
        entity_sort = "min_priority_order ASC, group_created_at DESC"

    # 1. Fetch the subset of entities for the current page
    # 2. Join with the full queue to fetch all hits for those entities
    items = query_db(f"""
        WITH entity_page AS (
            SELECT 
                entity_name, 
                COALESCE(entity_type, 'Individual') as entity_type_norm,
                MAX(match_score) as max_score,
                MIN(CASE priority WHEN 'High' THEN 1 WHEN 'Medium' THEN 2 ELSE 3 END) as min_priority_order,
                MAX(created_at) as group_created_at
            FROM screening_queue q
            {where}
            GROUP BY entity_name, entity_type_norm
            ORDER BY {entity_sort}
            LIMIT %s OFFSET %s
        )
        SELECT q.*, u.email as assigned_email,
               TRIM(COALESCE(u.first_name,'') || ' ' || COALESCE(u.last_name,'')) AS assigned_name,
               TRIM(COALESCE(ru.first_name,'') || ' ' || COALESCE(ru.last_name,'')) AS resolved_name,
               ru.email AS resolved_email,
               TRIM(COALESCE(iu.first_name,'') || ' ' || COALESCE(iu.last_name,'')) AS screened_by_name,
               CASE
                   WHEN EXTRACT(EPOCH FROM (NOW() - q.created_at::timestamp))/86400 > 3 THEN 'critical'
                   WHEN EXTRACT(EPOCH FROM (NOW() - q.created_at::timestamp))/86400 > 2 THEN 'overdue'
                   WHEN EXTRACT(EPOCH FROM (NOW() - q.created_at::timestamp))/86400 > 1 THEN 'aging'
                   ELSE 'ok'
               END as age_status
        FROM screening_queue q
        JOIN entity_page ep ON q.entity_name = ep.entity_name 
             AND COALESCE(q.entity_type, 'Individual') = ep.entity_type_norm
        LEFT JOIN users u ON q.assigned_to = u.id
        LEFT JOIN users ru ON q.resolved_by = ru.id
        LEFT JOIN screening_history sh ON q.screening_history_id = sh.id
        LEFT JOIN users iu ON sh.initiated_by = iu.id
        ORDER BY {entity_sort.replace('min_priority_order', 'ep.min_priority_order').replace('max_score', 'ep.max_score').replace('group_created_at', 'ep.group_created_at').replace('entity_name', 'ep.entity_name')}, 
                 q.match_score DESC
    """, params + [per_page, offset])

    # Stats
    stats = query_db("""
        SELECT
            COUNT(*) as total,
            SUM(CASE WHEN status = 'Pending' THEN 1 ELSE 0 END) as pending,
            SUM(CASE WHEN status = 'In Review' THEN 1 ELSE 0 END) as in_review,
            SUM(CASE WHEN status = 'Resolved' THEN 1 ELSE 0 END) as resolved,
            SUM(CASE WHEN EXTRACT(EPOCH FROM (NOW() - created_at::timestamp))/86400 > 1 AND status != 'Resolved' THEN 1 ELSE 0 END) as aging
        FROM screening_queue
    """, one=True)

    # Compliance officers for assignment dropdown
    officers = query_db("SELECT id, email, (first_name || ' ' || last_name) as full_name FROM users WHERE is_active = 1 ORDER BY first_name")

    total_pages = max(1, (total_count + per_page - 1) // per_page)

    return render_template('screening/queue.html',
        items=items, stats=stats, officers=officers,
        page=page, total_pages=total_pages, total_count=total_count,
        status_filter=status_filter, priority_filter=priority_filter,
        source_filter=source_filter, assigned_filter=assigned_filter,
        sort=sort_by, order=order, per_page=per_page
    )


@screening_bp.route('/queue/<int:id>/review', methods=['GET', 'POST'])
@login_required
@permission_required('screening', level='edit')
@permission_required('screening', level='view')
def queue_review(id):
    """Review a specific queue item with action buttons."""
    # Resolve the three accountability roles to real people rather than
    # rendering a raw id as "User #5":
    #   iu = who ran the screening, u = who it is assigned to,
    #   ru = who dispositioned it (false positive / real match).
    item = query_db("""
        SELECT q.*,
               TRIM(COALESCE(u.first_name,'')  || ' ' || COALESCE(u.last_name,''))  AS assigned_name,
               u.email  AS assigned_email,
               TRIM(COALESCE(ru.first_name,'') || ' ' || COALESCE(ru.last_name,'')) AS resolved_name,
               ru.email AS resolved_email,
               TRIM(COALESCE(iu.first_name,'') || ' ' || COALESCE(iu.last_name,'')) AS screened_by_name,
               iu.email AS screened_by_email,
               sh.created_at AS screened_at
          FROM screening_queue q
          LEFT JOIN users u  ON q.assigned_to = u.id
          LEFT JOIN users ru ON q.resolved_by = ru.id
          LEFT JOIN screening_history sh ON q.screening_history_id = sh.id
          LEFT JOIN users iu ON sh.initiated_by = iu.id
         WHERE q.id = %s
    """, (id,), one=True)
    if not item:
        flash(gettext('Queue item not found.'), 'error')
        return redirect(url_for('screening.screening_queue'))
    
    # Parse match_details JSON
    match_details = {}
    if item['match_details']:
        try:
            match_details = json.loads(item['match_details'])
        except (json.JSONDecodeError, TypeError):
            pass

    if request.method == 'POST':
        action = (request.form.get('resolution') or '').strip()  # false_positive, true_match, pep, escalate
        notes = (request.form.get('resolution_notes') or '').strip()
        if item['status'] == 'Resolved':
            flash(gettext('This item has already been resolved and cannot be decided again.'), 'error')
            return redirect(url_for('screening.queue_review', id=id))
        if item['status'] == CL.QUEUE_PENDING_APPROVAL:
            flash(gettext('A clearance of this hit is waiting for MLRO approval.'), 'warning')
            return redirect(url_for('screening.queue_review', id=id))
        if action not in QUEUE_RESOLUTIONS:
            flash(gettext('Select a valid resolution.'), 'error')
            return redirect(url_for('screening.queue_review', id=id))
        if not notes:
            flash(gettext('Resolution notes are required.'), 'error')
            return redirect(url_for('screening.queue_review', id=id))

        if action == 'false_positive':
            # P4-6: standard reasons (p4-evidence)
            fp_codes, fp_err = _p4_fp_codes(notes)
            if fp_err:
                flash(gettext(fp_err), 'error')
                return redirect(url_for('screening.queue_review', id=id))
            from screening import fp_reasons as FPR
            notes = f"{FPR.as_text(fp_codes)} {notes}".strip()
            sanctions = CL.is_sanctions_hit(item['list_source'], match_details)
            if CL.needs_approval(item['match_score'], sanctions, CL.approval_threshold()):
                _request_clearance('queue', id, item['entity_name'], item['match_name'], item['match_score'],
                                   item['list_source'], sanctions, 'false_positive', notes, item['status'])
                _p4_store_fp_codes('queue', id, fp_codes)
                flash(gettext('Clearance submitted. It takes effect only after MLRO approval (four-eyes).'), 'warning')
                return redirect(url_for('screening.queue_review', id=id))
            _apply_queue_clearance(item, notes, current_user.id)
            CL.log_decision('queue', id, 'decided', 'false_positive', notes, current_user.id)
            _p4_store_fp_codes('queue', id, fp_codes)
            _audit('Screening hit cleared', id, f"Queue #{id} {item['entity_name']!r} cleared: {notes}")
            flash(gettext('Marked as False Positive. The whitelist entry takes effect after MLRO approval.'), 'success')
            return redirect(url_for('screening.screening_queue'))

        elif action == 'true_match':
            execute_db("""
                UPDATE screening_queue
                SET status = 'Resolved', resolution = 'True Match - Block', resolution_notes = %s,
                    resolved_by = %s, resolved_date = CURRENT_TIMESTAMP
                WHERE id = %s
            """, (notes, current_user.id, id))

            # Add to internal blacklist
            execute_db("""
                INSERT INTO internal_blacklist
                    (full_name, entity_type, reason, risk_level, category, source,
                     added_by, added_date, is_active, confirmation_type)
                VALUES (%s, %s, %s, 'HIGH', 'Sanctions Match', %s, %s, CURRENT_TIMESTAMP, 1,
                        'TEAM_CONFIRMED')
            """, (
                item['entity_name'],
                item['entity_type'] or 'Individual',
                f"True sanctions match ({item['list_source']}, score: {item['match_score']}%): {notes}",
                item['list_source'],
                current_user.id
            ))

            # Update source record screening status if linked
            _update_source_screening_status(item, 'Blocked')

            CL.log_decision('queue', id, 'confirmed_match', 'true_match', notes, current_user.id)
            _audit('Screening hit confirmed as true match', id, f"Queue #{id} {item['entity_name']!r}: {notes}")
            _notify_confirmed_match(item['entity_name'], url_for('screening.queue_review', id=id), notes)
            flash(gettext('Confirmed as True Match. Entity blocked and added to internal blacklist.'), 'danger')

        elif action == 'pep':
            execute_db("""
                UPDATE screening_queue
                SET status = 'Resolved', resolution = 'PEP - Flag', resolution_notes = %s,
                    resolved_by = %s, resolved_date = CURRENT_TIMESTAMP
                WHERE id = %s
            """, (notes, current_user.id, id))

            # Add to PEP database
            execute_db("""
                INSERT INTO pep_database
                    (full_name, risk_level, source_list, is_active, created_at)
                VALUES (%s, 'HIGH', %s, 1, CURRENT_TIMESTAMP)
            """, (item['entity_name'], item['list_source']))

            # Update source record
            _update_source_screening_status(item, 'PEP')

            CL.log_decision('queue', id, 'decided', 'pep', notes, current_user.id)
            _audit('Screening hit flagged as PEP', id, f"Queue #{id} {item['entity_name']!r}: {notes}")
            flash(gettext('Entity flagged as PEP. Enhanced Due Diligence required.'), 'warning')

        elif action == 'escalate':
            escalate_to = request.form.get('escalate_to')
            execute_db("""
                UPDATE screening_queue
                SET status = 'Pending', escalated = 1, escalation_reason = %s,
                    assigned_to = %s, resolution_notes = %s
                WHERE id = %s
            """, (notes, escalate_to, notes, id))
            CL.log_decision('queue', id, 'escalated', 'escalate', notes, current_user.id)
            flash(gettext('Case escalated to senior compliance officer.'), 'info')
            return redirect(url_for('screening.screening_queue'))

        # Close the alerts generated for this entity's screening (Rec #5)
        _close_linked_alerts(item['entity_name'], action, notes, current_user.id)

        # Update screening_history
        if item['screening_history_id']:
            execute_db("""
                UPDATE screening_history
                SET status = 'Completed', resolution_date = CURRENT_TIMESTAMP, resolved_by = %s
                WHERE id = %s
            """, (current_user.id, item['screening_history_id']))

        return redirect(url_for('screening.screening_queue'))

    # GET: show review form
    history = None
    if item['screening_history_id']:
        history = query_db("SELECT * FROM screening_history WHERE id = %s",
                           (item['screening_history_id'],), one=True)

    officers = query_db("SELECT id, email, (first_name || ' ' || last_name) as full_name FROM users WHERE is_active = 1 ORDER BY first_name")

    return render_template('screening/queue_review.html',
        item=item, history=history, officers=officers, match_details=match_details,
        decisions=CL.decision_history('queue', id), pending=CL.pending_request('queue', id),
        can_approve=CL.can_approve(current_user))


def _close_linked_alerts(entity_name, resolution, notes, user_id):
    """Auto-disposition AML alerts when their screening is resolved (2026-07-21,
    screening Rec #5). Alerts are created automatically by a DB trigger on
    every screening result, but until now nothing ever closed them - 100% of
    alerts stayed OPEN forever, which reads to an examiner as alerts being
    generated but not managed. Closing them at the moment the analyst
    dispositions the underlying screening keeps the alert lifecycle honest
    without adding a second manual step."""
    try:
        status = 'ESCALATED' if resolution == 'escalate' else 'CLOSED'
        fp = 1 if resolution == 'false_positive' else 0
        execute_db("""
            UPDATE aml_alerts
            SET alert_status = %s, false_positive = %s, resolved_by = %s,
                resolved_at = to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS'),
                resolution_notes = %s,
                updated_at = to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')
            WHERE alert_status = 'OPEN'
              AND screening_result_id IN (
                  SELECT id FROM screening_results WHERE screened_name = %s
              )
        """, (status, fp, user_id,
              f"Auto-{status.lower()} via queue resolution ({resolution}): {notes or ''}",
              entity_name))
    except Exception as e:
        logger.error(f"_close_linked_alerts failed for {entity_name!r}: {e}")


def _update_source_screening_status(queue_item, new_status):
    """Update the screening_status of the original merchant/customer record."""
    if queue_item['source_module'] == 'Merchant KYC' and queue_item['source_record_id']:
        execute_db("""
            UPDATE merchants SET screening_status = %s, last_screening_date = CURRENT_TIMESTAMP
            WHERE id = %s
        """, (new_status, queue_item['source_record_id']))
    elif queue_item['source_module'] == 'Customer KYC' and queue_item['source_record_id']:
        execute_db("""
            UPDATE customers SET screening_status = %s, last_screening_date = CURRENT_TIMESTAMP
            WHERE id = %s
        """, (new_status, queue_item['source_record_id']))
    elif queue_item['source_module'] == 'eKYC' and queue_item['source_record_id']:
        _update_ekyc_session_screening_status(queue_item['source_record_id'], new_status)


def _update_ekyc_session_screening_status(session_id, new_status):
    """
    Routes a resolved eKYC screening_queue item back onto its ekyc_session.
    A confirmed sanctions match blocks onboarding outright (REJECTED)
    regardless of any other pending hit on the same session; everything
    else (false-positive cleared, PEP accepted with EDD) only advances the
    session to DECISION_PENDING once no other eKYC hit is still pending —
    an officer still makes the final Approve/Reject call either way (see
    ekyc/routes.py's session_decision), this only clears screening as a
    blocker to reaching that decision.
    """
    if new_status == 'Blocked':
        execute_db("""
            UPDATE ekyc_session
            SET status = 'REJECTED', final_decision = 'REJECTED', decided_at = CURRENT_TIMESTAMP
            WHERE id = %s AND status NOT IN ('REJECTED', 'ONBOARDED')
        """, (session_id,))
        return

    remaining_pending = query_db("""
        SELECT COUNT(*) AS c FROM screening_queue
        WHERE source_module = 'eKYC' AND source_record_id = %s AND status != 'Resolved'
    """, (session_id,), one=True)
    if remaining_pending and remaining_pending['c'] == 0:
        execute_db("""
            UPDATE ekyc_session SET status = 'DECISION_PENDING'
            WHERE id = %s AND status NOT IN ('REJECTED', 'APPROVED', 'ONBOARDED')
        """, (session_id,))


@screening_bp.route('/queue/<int:id>/assign', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
@permission_required('screening', level='view')
def queue_assign(id):
    """Assign a queue item to a compliance officer."""
    assigned_to = request.form.get('assigned_to', type=int)
    execute_db("UPDATE screening_queue SET assigned_to = %s, status = 'In Review' WHERE id = %s",
               (assigned_to, id))
    flash(gettext('Case assigned successfully.'), 'success')
    return redirect(url_for('screening.screening_queue'))


@screening_bp.route('/queue/bulk-resolve', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
@permission_required('screening', level='view')
def queue_bulk_resolve():
    """Resolve multiple queue items at once."""
    action = (request.form.get('action') or '').strip()  # false_positive, true_match
    notes = (request.form.get('resolution_notes') or '').strip()
    selected_ids_str = request.form.get('selected_ids', '')
    if action not in QUEUE_BULK_RESOLUTIONS:
        flash(gettext('Select a valid resolution.'), 'error')
        return redirect(url_for('screening.screening_queue'))
    if not notes:
        flash(gettext('Resolution notes are required.'), 'error')
        return redirect(url_for('screening.screening_queue'))
    
    if not selected_ids_str:
        flash(gettext('No items selected.'), 'warning')
        return redirect(url_for('screening.screening_queue'))
        
    try:
        selected_ids = [int(id) for id in selected_ids_str.split(',') if id]
    except ValueError:
        flash(gettext('Invalid selection.'), 'error')
        return redirect(url_for('screening.screening_queue'))

    processed_count = 0
    pending_count = 0
    confirmed = []
    threshold = CL.approval_threshold()
    fp_codes = []
    if action == 'false_positive':
        # P4-6: standard reasons (p4-evidence)
        fp_codes, fp_err = _p4_fp_codes(notes)
        if fp_err:
            flash(gettext(fp_err), 'error')
            return redirect(url_for('screening.screening_queue'))
        from screening import fp_reasons as FPR
        notes = f"{FPR.as_text(fp_codes)} {notes}".strip()

    for id in selected_ids:
        # Get item details
        item = query_db("SELECT * FROM screening_queue WHERE id = %s", (id,), one=True)
        if not item or item['status'] == 'Resolved':
            continue

        if item['status'] == CL.QUEUE_PENDING_APPROVAL:
            continue
        if action == 'false_positive':
            try:
                md = json.loads(item['match_details']) if item['match_details'] else {}
            except (TypeError, ValueError):
                md = {}
            sanctions = CL.is_sanctions_hit(item['list_source'], md)
            if CL.needs_approval(item['match_score'], sanctions, threshold):
                _request_clearance('queue', id, item['entity_name'], item['match_name'], item['match_score'],
                                   item['list_source'], sanctions, 'false_positive', notes, item['status'])
                _p4_store_fp_codes('queue', id, fp_codes)
                pending_count += 1
                continue
            _apply_queue_clearance(item, notes, current_user.id, bulk=True)
            CL.log_decision('queue', id, 'decided', 'false_positive', f"(bulk) {notes}", current_user.id)
            _p4_store_fp_codes('queue', id, fp_codes)
            processed_count += 1
            continue

        elif action == 'true_match':
            # 1. Update queue item
            execute_db("""
                UPDATE screening_queue
                SET status = 'Resolved', resolution = 'True Match - Block (Bulk)', resolution_notes = %s,
                    resolved_by = %s, resolved_date = CURRENT_TIMESTAMP
                WHERE id = %s
            """, (notes, current_user.id, id))
            
            # 2. Add to Blacklist
            execute_db("""
                INSERT INTO internal_blacklist
                    (full_name, entity_type, reason, risk_level, category, source,
                     added_by, added_date, is_active, confirmation_type)
                VALUES (%s, %s, %s, 'HIGH', 'Sanctions Match', %s, %s, CURRENT_TIMESTAMP, 1,
                        'TEAM_CONFIRMED')
            """, (
                item['entity_name'],
                item['entity_type'] or 'Individual',
                f"True match confirmed via Bulk Action: {notes}",
                item['list_source'],
                current_user.id
            ))
            
            # 3. Update source status
            if item['source_module']:
                _update_source_screening_status(item, 'Blocked')
            CL.log_decision('queue', id, 'confirmed_match', 'true_match', f"(bulk) {notes}", current_user.id)
            confirmed.append(item['entity_name'])

        # 4. Update History
        if item['screening_history_id']:
             execute_db("""
                UPDATE screening_history
                SET status = 'Completed', resolution_date = CURRENT_TIMESTAMP, resolved_by = %s
                WHERE id = %s
            """, (current_user.id, item['screening_history_id']))
            
        _close_linked_alerts(item['entity_name'], action, notes, current_user.id)
        processed_count += 1

    if confirmed:
        _notify_confirmed_match(', '.join(dict.fromkeys(confirmed)), url_for('screening.screening_queue'), notes)
    _audit('Bulk screening resolution', None,
           f"{action}: {processed_count} resolved, {pending_count} sent for MLRO approval: {notes}")
    flash(gettext('Successfully resolved %(processed_count)s items.', processed_count=processed_count), 'success')
    if pending_count:
        flash(gettext('%(n)s clearance(s) need MLRO approval and were sent to the approval queue.', n=pending_count), 'warning')
    return redirect(url_for('screening.screening_queue'))
def _save_screening_result(name, entity_type, dob, nationality, source_module, source_record_id, result, user_id, screening_type='API', inputs=None, return_ids=False):
    """
    Helper to save screening result to history, results, and queue.
    Returns: history_id, or (history_id, screening_results id) with return_ids=True
    """
    matches = result.get('matches', [])
    total_matches = result.get('total_matches', len(matches))
    highest_score = result.get('highest_score', 0.0)
    
    # Categorize matches
    # Use the threshold defined at line ~1527
    high_risk = [m for m in matches if m.get('match_score', 0) >= HIGH_RISK_THRESHOLD]
    auto_cleared = [m for m in matches if m.get('match_score', 0) < HIGH_RISK_THRESHOLD]

    # Determine status
    if result.get('screening_result') == 'WHITE_LISTED':
        status = 'Completed'
        screening_result = 'WHITE_LISTED'
    elif result.get('screening_result') == 'CONFIRMED_HIT':
        # the decision layer confirmed it (same national ID, or a complete
        # name with nothing contradicting it): say so, do not dilute it
        status = 'Pending Review'
        screening_result = 'CONFIRMED_HIT'
    elif high_risk:
        status = 'Pending Review'
        screening_result = 'POTENTIAL_MATCH'
    elif result.get('incomplete') or result.get('screening_result') == 'INCOMPLETE':
        # P4-1: a source was unavailable during this screening: never "clear"
        status = 'Pending Review'
        screening_result = 'INCOMPLETE'
    else:
        status = 'Completed'
        screening_result = 'CLEAR'

    # P3-11: input-quality warnings travel with the result (evidence of what
    # the decision was based on). The engine computes them; recompute only for
    # callers that pass a result built elsewhere.
    input_warnings = result.get('input_warnings')
    if input_warnings is None:
        try:
            from screening import input_quality as _iq
            input_warnings = _iq.assess(name, entity_type, nationality, dob,
                                        (inputs or {}).get('national_id'))
        except Exception:
            input_warnings = []

    # Save to screening_history
    param = get_param_style()
    db = get_db()
    # screening_date has no column default: without it the History page showed
    # "None" and sorted the row below older screenings.
    screened_at = datetime.now().strftime('%Y-%m-%d %H:%M:%S')
    cur = db.execute(f"""
        INSERT INTO screening_history
            (entity_name, entity_type, screening_type, initiated_by,
             source_module, source_record_id, total_matches_found,
             high_risk_matches, auto_cleared_matches, highest_score,
             screening_result, matches_json, status, processing_time_ms,
             screening_date, created_at)
        VALUES ({param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, CURRENT_TIMESTAMP)
        RETURNING id
    """, (
        name, entity_type, screening_type,
        user_id, source_module, source_record_id,
        total_matches, len(high_risk), len(auto_cleared),
        highest_score, screening_result,
        json.dumps({
            'matches': matches,
            'adverse_media': result.get('adverse_media', []),
            'adverse_media_summary': result.get('adverse_media_summary', {}),
            'search_degraded': bool(result.get('search_degraded', False)),
            'input_warnings': input_warnings,
            'incomplete_reasons': result.get('incomplete_reasons') or [],
            'coverage_warnings': result.get('coverage_warnings') or [],
        }), status,
        result.get('processing_time_ms', 0),
        screened_at,
    ))
    history_id = cur.fetchone()['id']
    db.commit()

    # Also save to screening_results for backward compat
    cur = db.execute(f"""
        INSERT INTO screening_results (
            screening_type, screened_name, screened_dob,
            screening_method, total_matches_found, highest_match_score,
            screening_result, matches, adverse_media, adverse_media_summary,
            processing_time_ms, created_by, search_degraded, status, match_details
        ) VALUES ({param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, 'PENDING', {param})
        RETURNING id
    """, (
        source_module.upper().replace(' ', '_'), name, dob, screening_type,
        total_matches, highest_score, screening_result,
        json.dumps(matches, default=str),
        json.dumps(result.get('adverse_media', []), default=str),
        json.dumps(result.get('adverse_media_summary', {}), default=str),
        result.get('processing_time_ms', 0), user_id,
        1 if result.get('search_degraded') else 0,
        json.dumps({'inputs': dict(inputs or {}, dob=str(dob) if dob else None, nationality=nationality,
                                   entity_type=entity_type),
                    'input_warnings': input_warnings,
                    'incomplete_reasons': result.get('incomplete_reasons') or [],
                    'coverage_warnings': result.get('coverage_warnings') or [],
                    # P4-5 (p4-evidence): records cleared earlier and unchanged (not raised)
                    'cleared_matches': result.get('cleared_matches') or [],
                    'clearance': result.get('clearance')}, default=str)
    ))
    result_id = cur.fetchone()['id']
    db.commit()

    # Tie the history row to the results row so an adjudication made on either
    # screen is visible on both. Without this, resolving from the result page
    # left Screening History showing nothing.
    if history_id:
        try:
            execute_db(
                f"UPDATE screening_history SET screening_result_id = {param} "
                f"WHERE id = {param}", (result_id, history_id))
        except Exception as _e:
            logger.warning(f"Could not link history to result row: {_e}")

    # Create queue items for EVERY match, not just those above the high-risk
    # threshold. A sub-70 match was previously auto-cleared without a human
    # ever seeing it; priority (not visibility) is what should depend on score.
    if history_id:
        for match in matches:
            _score = match.get('match_score', 0) or 0
            if _score >= 90:
                priority = 'High'
            elif _score >= HIGH_RISK_THRESHOLD:
                priority = 'Medium'
            else:
                priority = 'Low'
            execute_db(f"""
                INSERT INTO screening_queue
                    (screening_history_id, entity_name, entity_type, match_name,
                     match_score, list_source, match_details, priority, status,
                     source_module, source_record_id, created_at)
                VALUES ({param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, 'Pending', {param}, {param}, CURRENT_TIMESTAMP)
            """, (
                history_id, name, entity_type,
                match.get('full_name', match.get('watchlist_name_ar', '')),
                match.get('match_score', 0),
                match.get('source', match.get('dataset', 'Unknown')),
                json.dumps(match),
                priority, source_module, source_record_id
            ))

        # Create queue item for Adverse Media if hits found
        adverse_media_hits = result.get('adverse_media', [])
        if adverse_media_hits:
            am_summary = result.get('adverse_media_summary', {})
            am_score = am_summary.get('risk_score', 0)
            priority = 'High' if am_score >= 20 else 'Medium'
            
            execute_db(f"""
                INSERT INTO screening_queue
                    (screening_history_id, entity_name, entity_type, match_name,
                     match_score, list_source, match_details, priority, status,
                     source_module, source_record_id, created_at)
                VALUES ({param}, {param}, {param}, {param}, {param}, {param}, {param}, {param}, 'Pending', {param}, {param}, CURRENT_TIMESTAMP)
            """, (
                history_id, name, entity_type,
                "Adverse Media Findings",
                am_score,
                "Adverse Media",
                json.dumps({'hits': adverse_media_hits}),
                priority, source_module, source_record_id
            ))

    # Update source record screening status
    if source_record_id:
        if source_module == 'Merchant KYC':
            ss = 'Pending Review' if high_risk else ('Whitelisted' if screening_result == 'WHITE_LISTED' else ('Incomplete' if screening_result == 'INCOMPLETE' else 'Clear'))
            risk_rating = 'High' if high_risk else ('Low' if not matches else 'Medium')
            execute_db(f"""
                UPDATE merchants
                SET screening_status = {param}, last_screening_date = CURRENT_TIMESTAMP,
                    last_screened_by = {param}, risk_rating = {param}, sanctions_checked = 1
                WHERE id = {param}
            """, (ss, user_id, risk_rating, source_record_id))
        elif source_module == 'Customer KYC':
            ss = 'Pending Review' if high_risk else ('Whitelisted' if screening_result == 'WHITE_LISTED' else ('Incomplete' if screening_result == 'INCOMPLETE' else 'Clear'))
            execute_db(f"""
                UPDATE customers
                SET screening_status = {param}, last_screening_date = CURRENT_TIMESTAMP,
                    last_screened_by = {param}
                WHERE id = {param}
            """, (ss, user_id, source_record_id))

    return (history_id, result_id) if return_ids else history_id

@login_required
@permission_required('screening', level='edit')
def api_run_screening():
    """
    Unified screening API used by Merchant KYC and Customer KYC.
    Auto-scores results: <70% are auto-cleared, >=70% go to queue.
    Returns JSON with screening summary.
    """
    data = request.get_json() or request.form
    name = data.get('name')
    entity_type = data.get('entity_type', 'Individual')
    dob = data.get('date_of_birth')
    nationality = data.get('nationality')
    source_module = data.get('source_module', 'Manual Screening')
    source_record_id = data.get('source_record_id', type=int) if hasattr(data, 'get') else data.get('source_record_id')

    if not name:
        return jsonify({'success': False, 'error': 'Name is required'}), 400

    # Parse DOB
    formatted_dob = None
    if dob:
        try:
            formatted_dob = datetime.strptime(dob, '%Y-%m-%d').date()
        except (ValueError, TypeError):
            pass

    # Run screening engine (daily screening limit first)
    from screening.limits import consume as _consume_limit
    _consume_limit(1, 'name')
    engine = get_engine()
    result = engine.screen_person(
        name=name,
        date_of_birth=formatted_dob,
        nationality=nationality,
        entity_type=entity_type.upper()
    )
    # engine.close()  # REMOVED: singleton must not be closed per-request
    pass

    matches = result.get('matches', [])
    total_matches = result.get('total_matches', len(matches))
    highest_score = result.get('highest_score', 0.0)

    history_id = _save_screening_result(
        name=name,
        entity_type=entity_type,
        dob=dob,
        nationality=nationality,
        source_module=source_module,
        source_record_id=source_record_id,
        result=result,
        user_id=current_user.id,
        screening_type=data.get('screening_type', 'API')
    )
    # the summary below used names that were never defined here (a NameError on every call):
    # read them back from what was saved
    high_risk = [m for m in matches if (m.get('match_score') or 0) >= HIGH_RISK_THRESHOLD]
    auto_cleared = [m for m in matches if (m.get('match_score') or 0) < HIGH_RISK_THRESHOLD]
    _h = query_db(f"SELECT screening_result, status FROM screening_history WHERE id = {get_param_style()}",
                  (history_id,), one=True) or {}
    screening_result, status = _h.get('screening_result'), _h.get('status')
    queue_ids = [r['id'] for r in (query_db(
        f"SELECT id FROM screening_queue WHERE screening_history_id = {get_param_style()} ORDER BY id",
        (history_id,)) or [])]

    return jsonify({
        'success': True,
        'screening_id': history_id,
        'screening_result': screening_result,
        'status': status,
        'total_matches': total_matches,
        'high_risk_matches': len(high_risk),
        'auto_cleared_matches': len(auto_cleared),
        'highest_score': highest_score,
        'requires_review': (len(high_risk) > 0 or screening_result == 'INCOMPLETE'
                            or status == 'Pending Review' or bool(result.get('incomplete'))),
        'incomplete': bool(result.get('incomplete')) or screening_result == 'INCOMPLETE',
        'queue_ids': queue_ids,
        'processing_time_ms': result.get('processing_time_ms', 0),
        'input_warnings': result.get('input_warnings') or [],
        'incomplete_reasons': result.get('incomplete_reasons') or [],
    })


@screening_bp.route('/history-full')
@login_required
@permission_required('screening')
@permission_required('screening', level='edit')
def screening_history_full():
    """Enhanced screening history with search, filters, and export."""
    search = request.args.get('search', '')
    source_filter = request.args.get('source_module', '')
    status_filter = request.args.get('status', '')
    date_from = request.args.get('date_from', '')
    date_to = request.args.get('date_to', '')
    export = request.args.get('export', '')
    page = request.args.get('page', 1, type=int)
    per_page = 25
    offset = (page - 1) * per_page

    conditions = []
    params = []
    _order_sql, _sort_key, _sort_dir = _sort_clause(HIST_SORT, 'date')
    if search:
        conditions.append("h.entity_name LIKE %s")
        params.append(f"%{search}%")
    if source_filter:
        conditions.append("h.source_module = %s")
        params.append(source_filter)
    if status_filter:
        conditions.append("h.status = %s")
        params.append(status_filter)
    if date_from:
        conditions.append("h.screening_date >= %s")
        params.append(date_from)
    if date_to:
        conditions.append("h.screening_date <= %s")
        params.append(date_to + ' 23:59:59')

    # Which list matched, and score floors — including a different floor per
    # list type, because a sanctions hit and a PEP hit do not warrant the same
    # threshold. matches_json holds the per-match detail.
    if request.args.get('list_source'):
        conditions.append("h.matches_json::text ILIKE %s")
        params.append(f"%{request.args['list_source']}%")
    if request.args.get('min_score'):
        conditions.append("h.highest_score >= %s")
        params.append(float(request.args['min_score']))
    if request.args.get('result'):
        conditions.append("h.screening_result = %s")
        params.append(request.args['result'])
    # ---- p4-reports: drill-down (screenings run by one user) ----
    if request.args.get('initiated_by', type=int):
        conditions.append("h.initiated_by = %s")
        params.append(request.args.get('initiated_by', type=int))
    # ---- end p4-reports ----

    where = ("WHERE " + " AND ".join(conditions)) if conditions else ""

    # Export to Excel
    if export == 'excel':
        rows = query_db(f"""
            SELECT h.*, u.email as initiated_by_email,
                   TRIM(COALESCE(u.first_name,'') || ' ' || COALESCE(u.last_name,'')) AS initiated_by_name,
                   COALESCE(hres.decision, adj.decision) AS decision,
                   COALESCE(hres.decided_by_name, adj.decided_by_name) AS decided_by_name,
                   COALESCE(hres.decided_at, adj.decided_at) AS decided_at
            FROM screening_history h
            LEFT JOIN users u ON h.initiated_by = u.id
            -- Roll the linked review-queue rows up into one decision per
            -- screening: a confirmed true match outranks a false positive,
            -- and anything still unresolved stays Pending.
            LEFT JOIN LATERAL (
                SELECT
                    CASE
                        WHEN bool_or(q.resolution LIKE 'True Match%%') THEN 'True Match'
                        WHEN bool_or(q.resolution LIKE 'PEP%%') THEN 'PEP'
                        WHEN bool_or(q.resolution LIKE 'False Positive%%') THEN 'False Positive'
                        WHEN count(*) > 0 THEN 'Pending'
                        ELSE NULL
                    END AS decision,
                    MAX(TRIM(COALESCE(ru.first_name,'') || ' ' || COALESCE(ru.last_name,''))) AS decided_by_name,
                    MAX(q.resolved_date::text) AS decided_at
                FROM screening_queue q
                LEFT JOIN users ru ON q.resolved_by = ru.id
                WHERE q.screening_history_id = h.id
            ) adj ON TRUE
            -- A decision taken on the screening RESULT page lands on the
            -- history row itself; it takes precedence over the queue rollup.
            LEFT JOIN LATERAL (
                SELECT CASE h.status
                           WHEN 'TRUE_HIT' THEN 'True Match'
                           WHEN 'FALSE_POSITIVE' THEN 'False Positive'
                           ELSE NULL
                       END AS decision,
                       TRIM(COALESCE(hu.first_name,'') || ' ' || COALESCE(hu.last_name,'')) AS decided_by_name,
                       h.resolution_date::text AS decided_at
                  FROM users hu
                 WHERE hu.id = h.resolved_by
            ) hres ON TRUE
            {where}
            ORDER BY {_order_sql}
        """, params)
        return _export_history_excel(rows)

    total_res = query_db(f"SELECT COUNT(*) as cnt FROM screening_history h {where}", params, one=True)
    total_count = total_res['cnt'] if total_res else 0

    records = query_db(f"""
        SELECT h.*, u.email as initiated_by_email,
               TRIM(COALESCE(u.first_name,'') || ' ' || COALESCE(u.last_name,'')) AS initiated_by_name,
               COALESCE(hres.decision, adj.decision) AS decision,
               COALESCE(hres.decided_by_name, adj.decided_by_name) AS decided_by_name,
               COALESCE(hres.decided_at, adj.decided_at) AS decided_at
        FROM screening_history h
        LEFT JOIN users u ON h.initiated_by = u.id
        -- Decision taken on the screening RESULT page (lands on history itself).
        LEFT JOIN LATERAL (
            SELECT CASE h.status
                       WHEN 'TRUE_HIT' THEN 'True Match'
                       WHEN 'FALSE_POSITIVE' THEN 'False Positive'
                       ELSE NULL
                   END AS decision,
                   TRIM(COALESCE(hu.first_name,'') || ' ' || COALESCE(hu.last_name,'')) AS decided_by_name,
                   h.resolution_date::text AS decided_at
              FROM users hu
             WHERE hu.id = h.resolved_by
        ) hres ON TRUE
        -- Otherwise roll up the linked review-queue rows: a confirmed true
        -- match outranks a false positive; unresolved items stay Pending.
        LEFT JOIN LATERAL (
            SELECT CASE
                       WHEN bool_or(q.resolution LIKE 'True Match%%') THEN 'True Match'
                       WHEN bool_or(q.resolution LIKE 'PEP%%') THEN 'PEP'
                       WHEN bool_or(q.resolution LIKE 'False Positive%%') THEN 'False Positive'
                       WHEN count(*) > 0 THEN 'Pending'
                       ELSE NULL
                   END AS decision,
                   MAX(TRIM(COALESCE(ru.first_name,'')||' '||COALESCE(ru.last_name,''))) AS decided_by_name,
                   MAX(q.resolved_date::text) AS decided_at
              FROM screening_queue q
              LEFT JOIN users ru ON q.resolved_by = ru.id
             WHERE q.screening_history_id = h.id
        ) adj ON TRUE
        {where}
        ORDER BY {_order_sql}
        LIMIT %s OFFSET %s
    """, params + [per_page, offset])

    total_pages = max(1, (total_count + per_page - 1) // per_page)

    return render_template('screening/screening_history_full.html',
        records=records, page=page, total_pages=total_pages,
        total_count=total_count, search=search,
        source_filter=source_filter, status_filter=status_filter,
        date_from=date_from, date_to=date_to
    )


@screening_bp.route('/history/<int:id>')
@login_required
@permission_required('screening')
def screening_history_detail(id):
    """View detailed results for a specific screening history record."""
    record = query_db("SELECT h.*, u.email as initiated_by_email FROM screening_history h LEFT JOIN users u ON h.initiated_by = u.id WHERE h.id = %s", (id,), one=True)
    if not record:
        flash(gettext('Screening record not found.'), 'danger')
        return redirect(url_for('screening.screening_history_full'))
    
    record = dict(record)
    
    # Parse matches_json
    matches = []
    adverse_media = []
    if record.get('matches_json'):
        try:
            data = json.loads(record['matches_json'])
            if isinstance(data, dict):
                matches = data.get('matches', [])
                adverse_media = data.get('adverse_media', [])
            elif isinstance(data, list):
                matches = data
        except (json.JSONDecodeError, TypeError):
            pass
    from screening.source_mask import mask_matches as _mask_matches
    matches = _mask_matches(matches)            # local lists: generic category (superadmin: the real source)

    return render_template('screening/screening_history_detail.html',
        record=record, matches=matches, adverse_media=adverse_media)


def _export_history_excel(rows):
    """Export screening history as Excel file."""
    import io
    try:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Screening History"
        headers = ['ID', 'Entity Name', 'Entity Type', 'Date', 'Type',
                   'Source Module', 'Total Matches', 'High Risk', 'Auto-Cleared',
                   'Highest Score', 'Result', 'Status', 'Initiated By']
        ws.append(headers)
        for r in rows:
            ws.append([
                r['id'], r['entity_name'], r['entity_type'],
                r['screening_date'], r['screening_type'],
                r['source_module'], r['total_matches_found'],
                r['high_risk_matches'], r['auto_cleared_matches'],
                r['highest_score'], r['screening_result'],
                r['status'], r.get('initiated_by_email', '')
            ])
        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        return send_file(buffer, as_attachment=True,
                         download_name='screening_history.xlsx',
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    except ImportError:
        # Fallback to CSV
        output = io.StringIO()
        import csv
        writer = csv.writer(output)
        writer.writerow(['ID', 'Entity Name', 'Entity Type', 'Date', 'Type',
                         'Source Module', 'Total Matches', 'High Risk', 'Status'])
        for r in rows:
            writer.writerow([r['id'], r['entity_name'], r['entity_type'],
                             r['screening_date'], r['screening_type'],
                             r['source_module'], r['total_matches_found'],
                             r['high_risk_matches'], r['status']])
        return Response(output.getvalue(), mimetype='text/csv',
                        headers={"Content-disposition": "attachment; filename=screening_history.csv"})


# --- Enhanced Whitelist ---

@screening_bp.route('/whitelist/<int:id>/revoke', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def revoke_whitelist(id):
    """Revoke a whitelist entry.

    Was registered at '/screening/whitelist/...' on a blueprint already mounted
    at /screening, producing /screening/screening/whitelist/... — reachable via
    url_for but broken for any hard-coded link.

    A whitelist entry suppresses sanctions alerts, so revoking one is a
    compliance decision: the operator's reason is captured and an audit row is
    written. The engine reads status='Active', so this takes effect on the very
    next screening run.
    """
    if not CL.can_approve(current_user):
        # The entry was approved by the MLRO; only the approval authority revokes it.
        flash(gettext('Only the MLRO (approval authority) can revoke a whitelist entry.'), 'danger')
        return redirect(url_for('screening.manage_whitelist'))
    row = query_db("SELECT id, name, status FROM screening_whitelist WHERE id = %s",
                   (id,), one=True)
    if not row:
        flash(gettext('Whitelist entry not found.'), 'danger')
        return redirect(url_for('screening.manage_whitelist'))
    if row['status'] == 'Revoked':
        flash(gettext('This entry is already revoked.'), 'info')
        return redirect(url_for('screening.manage_whitelist'))

    reason = (request.form.get('reason') or '').strip()
    if len(reason) < 10:
        flash(gettext('A specific reason (at least 10 characters) is required to revoke a whitelist entry.'), 'danger')
        return redirect(url_for('screening.manage_whitelist'))

    execute_db("UPDATE screening_whitelist SET status = 'Revoked', notes = %s WHERE id = %s",
               (reason, id))
    execute_db("""INSERT INTO screening_whitelist_audit
                     (whitelist_id, entry_name, action, previous_status, new_status,
                      reason, performed_by)
                  VALUES (%s, %s, 'revoked', %s, 'Revoked', %s, %s)""",
               (id, row['name'], row['status'], reason, current_user.id))
    _audit('Whitelist entry revoked', id, f"{row['name']!r}: {reason}")
    flash(gettext('Whitelist entry "%(name)s" revoked. It will be screened normally from now on.', name=row["name"]),
          'warning')
    return redirect(url_for('screening.manage_whitelist'))


@screening_bp.route('/whitelist/<int:id>/reinstate', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def reinstate_whitelist(id):
    """Reinstate a revoked or quarantined entry.

    Quarantined entries are the ones whose name matches an active watchlist
    record. Reinstating one means deliberately suppressing a sanctions alert,
    so the justification is mandatory and permanently recorded.
    """
    row = query_db("SELECT id, name, status FROM screening_whitelist WHERE id = %s",
                   (id,), one=True)
    if not row:
        flash(gettext('Whitelist entry not found.'), 'danger')
        return redirect(url_for('screening.manage_whitelist'))

    reason = (request.form.get('reason') or '').strip()
    if len(reason) < 15:
        flash('Reinstating a whitelist entry suppresses screening alerts. '
              'Please record a specific justification (at least 15 characters).', 'danger')
        return redirect(url_for('screening.manage_whitelist'))

    _wl_request_activation(id, row['name'], row['status'], reason, 'reinstate_requested')
    flash(gettext('Reinstatement of "%(name)s" submitted for MLRO approval. It does not suppress alerts until approved.', name=row['name']),
          'warning')
    return redirect(url_for('screening.manage_whitelist'))




@screening_bp.route('/internal-pep/export')
@login_required
@permission_required('screening', level='admin')   # the full list is ComplyNex data: administrators only
def export_internal_pep():
    """Download internal PEP list as Excel (administrators only, logged)"""
    try:
        from models.audit import AuditLog
        AuditLog.log(current_user.id, 'Export', 'Internal PEP', None, 'Full list exported (Internal PEP)', request.remote_addr)
    except Exception:
        pass
    import io
    try:
        import openpyxl
        from openpyxl.styles import Font, PatternFill, Alignment
    except ImportError:
        flash(gettext('openpyxl not installed'), 'danger')
        return redirect(url_for('blacklist.pep_index'))

    rows = query_db("""
        SELECT id, full_name, original_name, entity_type, national_id,
               date_of_birth, nationality, country, position, category,
               risk_level, reason, source, added_date
        FROM internal_pep WHERE is_active = 1
        ORDER BY full_name
    """)

    wb = openpyxl.Workbook()
    ws = wb.active
    ws.title = 'Internal PEP List'

    headers = ['ID', 'Full Name (EN)', 'Full Name (AR)', 'Type', 'National ID',
               'Date of Birth', 'Nationality', 'Country', 'Position',
               'Category', 'Risk Level', 'Reason', 'Source', 'Added Date']

    header_fill = PatternFill(start_color='1B3A6B', end_color='1B3A6B', fill_type='solid')
    header_font = Font(color='FFFFFF', bold=True)

    for col, header in enumerate(headers, 1):
        cell = ws.cell(row=1, column=col, value=header)
        cell.fill = header_fill
        cell.font = header_font
        cell.alignment = Alignment(horizontal='center')

    for row_idx, row in enumerate(rows, 2):
        ws.cell(row=row_idx, column=1, value=row['id'])
        ws.cell(row=row_idx, column=2, value=row['full_name'])
        ws.cell(row=row_idx, column=3, value=row['original_name'])
        ws.cell(row=row_idx, column=4, value=row['entity_type'])
        ws.cell(row=row_idx, column=5, value=row['national_id'])
        ws.cell(row=row_idx, column=6, value=row['date_of_birth'])
        ws.cell(row=row_idx, column=7, value=row['nationality'])
        ws.cell(row=row_idx, column=8, value=row['country'])
        ws.cell(row=row_idx, column=9, value=row['position'])
        ws.cell(row=row_idx, column=10, value=row['category'])
        ws.cell(row=row_idx, column=11, value=row['risk_level'])
        ws.cell(row=row_idx, column=12, value=row['reason'])
        ws.cell(row=row_idx, column=13, value=row['source'])
        ws.cell(row=row_idx, column=14, value=row['added_date'])

    for col in ws.columns:
        max_length = max((len(str(cell.value or '')) for cell in col), default=10)
        ws.column_dimensions[col[0].column_letter].width = min(max_length + 4, 40)

    output = io.BytesIO()
    wb.save(output)
    output.seek(0)

    from flask import send_file
    from datetime import datetime
    filename = f"internal_pep_{datetime.now().strftime('%Y%m%d')}.xlsx"
    return send_file(output, download_name=filename,
                     as_attachment=True,
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')

@screening_bp.route('/whitelist/export')
@login_required
@permission_required('screening')
def export_whitelist():
    """Export whitelist to Excel/CSV."""
    rows = query_db("SELECT * FROM screening_whitelist ORDER BY added_at DESC")

    import io
    try:
        import openpyxl
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Whitelist"
        headers = ['ID', 'Name', 'Entity Type', 'Reason', 'Status',
                   'Original Match', 'Score', 'List Source',
                   'Added By', 'Added At', 'Approved By', 'Review Date']
        ws.append(headers)
        for r in rows:
            ws.append([
                r['id'], r['name'], r.get('entity_type', ''),
                r['reason'], r.get('status', 'Active'),
                r.get('original_match_name', ''), r.get('original_match_score', ''),
                r.get('original_list_source', ''),
                r['added_by'], r['added_at'],
                r.get('approved_by', ''), r.get('review_date', '')
            ])
        buffer = io.BytesIO()
        wb.save(buffer)
        buffer.seek(0)
        return send_file(buffer, as_attachment=True,
                         download_name='whitelist_export.xlsx',
                         mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')
    except ImportError:
        output = io.StringIO()
        import csv
        writer = csv.writer(output)
        writer.writerow(['ID', 'Name', 'Entity Type', 'Reason', 'Status', 'Added By', 'Added At'])
        for r in rows:
            writer.writerow([r['id'], r['name'], r.get('entity_type', ''),
                             r['reason'], r.get('status', 'Active'),
                             r['added_by'], r['added_at']])
        return Response(output.getvalue(), mimetype='text/csv',
                        headers={"Content-disposition": "attachment; filename=whitelist_export.csv"})


# ============================================================================
# AML ALERT MANAGEMENT (2026-07-21, screening Rec #5)
# The aml_alerts table is populated automatically by a DB trigger on every
# screening result, but had no UI at all - alerts were write-only and 100%
# of them stayed OPEN forever. These routes give the compliance team a
# proper alert lifecycle: triage list with SLA aging, individual
# disposition, bulk disposition, and a one-click backlog cleanup for alerts
# whose underlying screening was already resolved through the queue.
# ============================================================================

@screening_bp.route('/alerts')
@login_required
@permission_required('screening', level='view')
def alerts_list():
    status_filter = request.args.get('status', 'OPEN')
    page = request.args.get('page', 1, type=int)
    per_page = 25
    offset = (page - 1) * per_page

    where = ""
    params = []
    if status_filter and status_filter != 'ALL':
        where = "WHERE alert_status = %s"
        params.append(status_filter)

    total_res = query_db(f"SELECT COUNT(*) AS cnt FROM aml_alerts {where}", params, one=True)
    total_count = total_res['cnt'] if total_res else 0

    alerts = query_db(f"""
        SELECT a.*, u.email AS resolved_by_email,
               GREATEST(0, EXTRACT(EPOCH FROM (CURRENT_TIMESTAMP - a.created_at::timestamp)) / 86400)::int AS age_days
        FROM aml_alerts a
        LEFT JOIN users u ON a.resolved_by = u.id
        {where}
        ORDER BY a.created_at DESC
        LIMIT %s OFFSET %s
    """, params + [per_page, offset])

    counts = query_db("""
        SELECT alert_status, COUNT(*) AS cnt FROM aml_alerts GROUP BY alert_status
    """)
    status_counts = {r['alert_status']: r['cnt'] for r in (counts or [])}

    total_pages = max(1, (total_count + per_page - 1) // per_page)
    return render_template('screening/alerts.html',
        alerts=alerts, page=page, total_pages=total_pages,
        status_filter=status_filter, status_counts=status_counts,
        total_count=total_count)


@screening_bp.route('/alerts/<int:alert_id>/disposition', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def alert_disposition(alert_id):
    action = request.form.get('action')  # close_false_positive, close_resolved, escalate
    notes = request.form.get('notes', '')
    mapping = {
        'close_false_positive': ('CLOSED', 1),
        'close_resolved': ('CLOSED', 0),
        'escalate': ('ESCALATED', 0),
    }
    if action not in mapping:
        flash(gettext('Invalid action.'), 'error')
        return redirect(url_for('screening.alerts_list'))
    status, fp = mapping[action]
    execute_db("""
        UPDATE aml_alerts
        SET alert_status = %s, false_positive = %s, resolved_by = %s,
            resolved_at = to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS'),
            resolution_notes = %s,
            updated_at = to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')
        WHERE id = %s
    """, (status, fp, current_user.id, notes, alert_id))
    try:
        from models.audit import AuditLog
        AuditLog.log(current_user.id, 'Screening', 'AML Alert', alert_id,
                     f"Alert #{alert_id} dispositioned: {action}. Notes: {notes}", request.remote_addr)
    except Exception:
        pass
    flash(gettext('Alert #%(alert_id)s updated.', alert_id=alert_id), 'success')
    return redirect(url_for('screening.alerts_list'))


@screening_bp.route('/alerts/bulk-disposition', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def alerts_bulk_disposition():
    if not current_user.is_admin() and not current_user.is_compliance_officer():
        flash(gettext('Access denied.'), 'error')
        return redirect(url_for('screening.alerts_list'))
    action = request.form.get('action')
    notes = request.form.get('notes', '')
    ids_str = request.form.get('selected_ids', '')

    if action == 'cleanup_resolved':
        # Backlog cleanup: close OPEN alerts whose entity was already
        # dispositioned through the review queue (a Resolved queue item
        # exists for the same entity name) - these are historical alerts
        # from before the alert lifecycle existed.
        execute_db("""
            UPDATE aml_alerts a
            SET alert_status = 'CLOSED', resolved_by = %s,
                resolved_at = to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS'),
                resolution_notes = %s,
                updated_at = to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')
            WHERE a.alert_status = 'OPEN'
              AND EXISTS (
                  SELECT 1 FROM screening_queue q
                  WHERE q.status = 'Resolved'
                    AND q.entity_name = (
                        SELECT r.screened_name FROM screening_results r
                        WHERE r.id = a.screening_result_id
                    )
              )
        """, (current_user.id,
              f"Backlog cleanup: underlying screening already resolved via queue. {notes}"))
        flash(gettext('Backlog cleanup completed: alerts with already-resolved screenings closed.'), 'success')
        return redirect(url_for('screening.alerts_list'))

    try:
        ids = [int(x) for x in ids_str.split(',') if x.strip()]
    except ValueError:
        ids = []
    if not ids:
        flash(gettext('No alerts selected.'), 'warning')
        return redirect(url_for('screening.alerts_list'))

    status = 'CLOSED' if action in ('close_false_positive', 'close_resolved') else 'ESCALATED'
    fp = 1 if action == 'close_false_positive' else 0
    execute_db("""
        UPDATE aml_alerts
        SET alert_status = %s, false_positive = %s, resolved_by = %s,
            resolved_at = to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS'),
            resolution_notes = %s,
            updated_at = to_char(CURRENT_TIMESTAMP, 'YYYY-MM-DD HH24:MI:SS')
        WHERE id = ANY(%s) AND alert_status != 'CLOSED'
    """, (status, fp, current_user.id, f"Bulk disposition ({action}): {notes}", ids))
    flash(f'{len(ids)} alert(s) updated.', 'success')
    return redirect(url_for('screening.alerts_list'))


# =============================================================================
# Ongoing sanctions screening
# =============================================================================

@screening_bp.route('/ongoing')
@login_required
@permission_required('ongoing_screening')
def ongoing_screening_dashboard():
    from services import ongoing_screening as OS
    from database.db import query_db
    return render_template(
        'screening/ongoing.html',
        config=query_db("""SELECT c.*,
                     TRIM(COALESCE(u.first_name,'') || ' ' || COALESCE(u.last_name,'')) AS configured_by_name
                   FROM ongoing_screening_config c
                   LEFT JOIN users u ON u.id = c.configured_by
                   ORDER BY c.id"""),
        criteria_count=dict(query_db("SELECT count(*) AS c FROM screening_risk_criteria "
                                     "WHERE is_active", one=True))['c'],
        runs=OS.recent_runs(10),
        findings=OS.open_findings(100),
        frequencies=['daily', 'weekly', 'monthly', 'quarterly', 'yearly', 'manual'],
        summary=query_db("""
            SELECT count(*) FILTER (WHERE scope='match_set')                    AS monitored,
                   count(*) FILTER (WHERE scope='name' AND status='Active')     AS legacy,
                   count(*) FILTER (WHERE status='Requires Review')             AS quarantined,
                   COALESCE(sum(cleared_match_count),0)                         AS cleared_matches,
                   count(*) FILTER (WHERE scope='match_set'
                                    AND next_screening_at <= NOW())             AS due_now
            FROM screening_whitelist""", one=True),
        can_edit=current_user.can_edit('screening'))


@screening_bp.route('/ongoing/config', methods=['POST'])
@login_required
@permission_required('ongoing_screening', level='edit')
def ongoing_screening_config():
    from database.db import execute_db
    rationale = (request.form.get('rationale') or '').strip()
    if len(rationale) < 10:
        flash('Please record why these cadences were chosen. A screening frequency '
              'is a control decision and needs an owner and a rationale.', 'danger')
        return redirect(url_for('screening.ongoing_screening_dashboard'))

    saved = 0
    for key, val in request.form.items():
        if not key.startswith('freq_') or not val:
            continue
        execute_db("""UPDATE ongoing_screening_config
                         SET frequency=%s, is_configured=TRUE,
                             configured_by=%s, configured_at=NOW(),
                             rationale=%s, updated_by=%s, updated_at=NOW()
                       WHERE id=%s""",
                   (val, current_user.id, rationale, current_user.id, key[5:]))
        saved += 1
    if not saved:
        flash(gettext('No cadence was selected.'), 'warning')
        return redirect(url_for('screening.ongoing_screening_dashboard'))
    # Changing a band's cadence should take effect now, not at the next run —
    # otherwise a shortened cycle silently waits out the old one.
    execute_db("""UPDATE screening_whitelist SET next_screening_at = NOW()
                   WHERE scope='match_set' AND screening_frequency <> 'manual'
                     AND next_screening_at > NOW() + interval '400 days'""")
    flash(f'{saved} cadence(s) set by {current_user.first_name} {current_user.last_name}. '
          f'Recorded with your rationale.', 'success')
    return redirect(url_for('screening.ongoing_screening_dashboard'))


@screening_bp.route('/ongoing/run', methods=['POST'])
@login_required
@permission_required('ongoing_screening', level='edit')
def ongoing_screening_run():
    from services import ongoing_screening as OS
    from database.db import query_db
    n = dict(query_db("SELECT count(*) AS c FROM ongoing_screening_config "
                      "WHERE is_configured", one=True))['c']
    if not n:
        flash('No screening cadence has been set yet. A compliance manager must decide '
              'the frequencies before ongoing screening can run.', 'danger')
        return redirect(url_for('screening.ongoing_screening_dashboard'))
    try:
        engine = get_engine()
    except Exception:
        engine = None
    run_id, stats = OS.run(engine=engine, run_type='manual',
                           triggered_by=current_user.id,
                           include_all=bool(request.form.get('force_all')))
    if stats['new_matches'] or stats['changed'] or stats['delisted']:
        flash(f"Run complete — {stats['names']} name(s) re-screened. "
              f"{stats['new_matches']} new match(es), {stats['changed']} changed listing(s), "
              f"{stats['delisted']} de-listed. These need review.", 'warning')
    else:
        flash(gettext("Run complete — %(names)s name(s) re-screened, nothing new.", names=stats['names']), 'success')
    return redirect(url_for('screening.ongoing_screening_dashboard'))


@screening_bp.route('/ongoing/finding/<int:finding_id>', methods=['POST'])
@login_required
@permission_required('ongoing_screening', level='edit')
def ongoing_finding_action(finding_id):
    """Close out a finding.

    'accept' folds a newly-appeared listing into the cleared set — the analyst
    has reviewed it and it is still not this person. 'escalate' leaves it open
    and marks it for investigation, which is where an STR would be raised from.
    """
    from database.db import execute_db, query_db
    action = request.form.get('action')
    f = query_db("SELECT * FROM ongoing_screening_findings WHERE id=%s",
                 (finding_id,), one=True)
    if not f:
        flash(gettext('Finding not found.'), 'danger')
        return redirect(url_for('screening.ongoing_screening_dashboard'))
    f = dict(f)
    reason = (request.form.get('reason') or '').strip()

    if action == 'accept' and not CL.can_approve(current_user):
        # folding a new >=85 listing into the cleared set clears a hit:
        # only someone with MLRO approval authority may do it
        flash(gettext('Only the MLRO (approval authority) can accept a new match into the cleared set. Escalate it instead.'), 'danger')
        return redirect(url_for('screening.ongoing_screening_dashboard'))
    if action == 'accept':
        if not reason:
            flash(gettext('A reason is required to accept a new match as a false positive.'), 'danger')
            return redirect(url_for('screening.ongoing_screening_dashboard'))
        if f['finding_type'] == 'new_entity' and f['entity_id']:
            execute_db("""INSERT INTO screening_whitelist_matches
                            (whitelist_id, entity_id, entity_name, entity_source,
                             match_score, fingerprint)
                          VALUES (%s,%s,%s,%s,%s,NULL)
                          ON CONFLICT (whitelist_id, entity_id) DO NOTHING""",
                       (f['whitelist_id'], f['entity_id'], f['entity_name'],
                        f['entity_source'], f['match_score']))
        elif f['finding_type'] == 'entity_changed' and f['entity_id']:
            execute_db("""UPDATE screening_whitelist_matches SET fingerprint=%s
                           WHERE whitelist_id=%s AND entity_id=%s""",
                       (f['new_fingerprint'], f['whitelist_id'], f['entity_id']))
        execute_db("""UPDATE screening_whitelist
                         SET cleared_match_count = (
                               SELECT count(*) FROM screening_whitelist_matches
                                WHERE whitelist_id=%s AND is_active)
                       WHERE id=%s""", (f['whitelist_id'], f['whitelist_id']))
        execute_db("""INSERT INTO screening_whitelist_audit
                        (whitelist_id, entry_name, action, previous_status, new_status,
                         reason, performed_by)
                      VALUES (%s,%s,'reinstated','Active','Active',%s,%s)""",
                   (f['whitelist_id'], f['screened_name'],
                    f"Ongoing screening finding accepted: {reason}", current_user.id))
        msg, level = 'Match accepted into the cleared set.', 'success'

    elif action == 'escalate':
        msg, level = ('Escalated for investigation. Raise an STR from the case if confirmed.',
                      'warning')
    else:
        msg, level = 'Finding closed.', 'info'

    execute_db("""UPDATE ongoing_screening_findings
                     SET status=%s, reviewed_by=%s, reviewed_at=NOW()
                   WHERE id=%s""",
               ('escalated' if action == 'escalate' else 'reviewed',
                current_user.id, finding_id))
    flash(msg, level)
    return redirect(url_for('screening.ongoing_screening_dashboard'))


# =============================================================================
# Whitelist case view — the adjudication record for one screened name
#
# "Reinstate" was the wrong word and the wrong model. Putting a name back on a
# list is not a decision anyone makes; the decisions that actually exist are:
#   - it is still not this person        -> confirm, keep suppressing
#   - it IS this person                  -> confirmed match, stop suppressing,
#                                           escalate for an STR
#   - I am not sure                      -> hold for investigation
# The buttons now say those things, and each one records who, when and why.
# =============================================================================

WL_DECISIONS = {
    'confirm_false_positive': ('Active',          'Confirmed false positive'),
    'confirm_true_match':     ('Confirmed Match', 'Confirmed TRUE match'),
    'hold':                   ('Under Investigation', 'Held for investigation'),
    'reopen':                 ('Requires Review', 'Reopened for review'),
}


@screening_bp.route('/whitelist/<int:id>/case')
@login_required
@permission_required('screening')
def whitelist_case(id):
    from database.db import query_db
    from services import ongoing_screening as OS

    entry = query_db("""SELECT w.*, u.first_name, u.last_name, u.email
                        FROM screening_whitelist w
                        LEFT JOIN users u ON u.id = w.added_by
                        WHERE w.id = %s""", (id,), one=True)
    if not entry:
        flash(gettext('Whitelist entry not found.'), 'danger')
        return redirect(url_for('screening.manage_whitelist'))

    e = dict(entry)
    e['effective_status'] = CL.effective_wl_status(e.get('status'), e.get('review_date'))
    appr = query_db("SELECT first_name, last_name FROM users WHERE id = %s", (e.get('approved_by'),), one=True) \
        if e.get('approved_by') else None
    e['approved_by_name'] = (f"{appr['first_name']} {appr['last_name']}" if appr
                             else ('legacy' if e.get('approval_basis') == 'legacy' else None))
    return render_template(
        'screening/whitelist_case.html',
        e=e, can_approve=CL.can_approve(current_user),
        max_review=CL.add_months(datetime.now().date(), CL.REVIEW_MONTHS_MAX).isoformat(),
        default_review=CL.default_review_date().isoformat(),
        cleared=OS.cleared_matches(id),
        # every action ever taken on this entry, newest first
        history=query_db("""SELECT a.*, u.first_name, u.last_name, u.email
                            FROM screening_whitelist_audit a
                            LEFT JOIN users u ON u.id = a.performed_by
                            WHERE a.whitelist_id = %s
                            ORDER BY a.performed_at DESC""", (id,)),
        # what ongoing screening has seen since
        findings=query_db("""SELECT f.*, r.started_at, r.run_type,
                                    u.first_name, u.last_name
                             FROM ongoing_screening_findings f
                             JOIN ongoing_screening_runs r ON r.id = f.run_id
                             LEFT JOIN users u ON u.id = f.reviewed_by
                             WHERE f.whitelist_id = %s
                             ORDER BY f.created_at DESC""", (id,)),
        decisions=WL_DECISIONS,
        can_edit=current_user.can_edit('screening'))


@screening_bp.route('/whitelist/<int:id>/decide', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def whitelist_decide(id):
    """Record a decision on a whitelist case.

    Every path writes an audit row. A decision with no reason is refused —
    suppressing a sanctions alert is a compliance judgement and has to be
    attributable and explained, not a click.
    """
    from database.db import execute_db, query_db

    entry = query_db("SELECT id, name, status FROM screening_whitelist WHERE id=%s",
                     (id,), one=True)
    if not entry:
        flash(gettext('Whitelist entry not found.'), 'danger')
        return redirect(url_for('screening.manage_whitelist'))
    entry = dict(entry)

    decision = request.form.get('decision')
    if decision not in WL_DECISIONS:
        flash(gettext('Unknown decision.'), 'danger')
        return redirect(url_for('screening.whitelist_case', id=id))

    reason = (request.form.get('reason') or '').strip()
    if len(reason) < 15:
        flash('Please record a specific justification (at least 15 characters). '
              'It is kept permanently against your name.', 'danger')
        return redirect(url_for('screening.whitelist_case', id=id))

    new_status, label = WL_DECISIONS[decision]
    freq = request.form.get('screening_frequency')
    if new_status == CL.WL_ACTIVE and entry['status'] != CL.WL_ACTIVE:
        # putting an entry back into effect suppresses alerts: four-eyes
        _wl_request_activation(id, entry['name'], entry['status'], reason, decision)
        flash(gettext('Submitted for MLRO approval. The entry does not suppress alerts until approved.'), 'warning')
        return redirect(url_for('screening.whitelist_case', id=id))

    execute_db("UPDATE screening_whitelist SET status=%s, notes=%s WHERE id=%s",
               (new_status, reason, id))
    if freq:
        execute_db("UPDATE screening_whitelist SET screening_frequency=%s WHERE id=%s",
                   (freq, id))
        from services import ongoing_screening as OS
        OS.schedule_next(id, freq)

    execute_db("""INSERT INTO screening_whitelist_audit
                    (whitelist_id, entry_name, action, previous_status, new_status,
                     reason, performed_by)
                  VALUES (%s,%s,%s,%s,%s,%s,%s)""",
               (id, entry['name'], decision, entry['status'], new_status,
                reason, current_user.id))

    if decision == 'confirm_true_match':
        # Stop suppressing immediately and close the cleared set, so the next
        # screening run raises this name rather than silently passing it.
        execute_db("UPDATE screening_whitelist_matches SET is_active=FALSE "
                   "WHERE whitelist_id=%s", (id,))
        flash(f'"{entry["name"]}" recorded as a CONFIRMED MATCH. It no longer suppresses '
              f'anything and will alert on the next screening. Raise an STR from the case.',
              'danger')
    elif decision == 'confirm_false_positive':
        flash(f'"{entry["name"]}" confirmed as a false positive. It continues to be '
              f'monitored by ongoing screening.', 'success')
    elif decision == 'hold':
        flash(f'"{entry["name"]}" held for investigation. It is not suppressing alerts '
              f'while under investigation.', 'warning')
    else:
        flash(gettext('Reopened for review.'), 'info')

    return redirect(url_for('screening.whitelist_case', id=id))


# =============================================================================
# Risk band criteria — WHO decides a case is critical, and ON WHAT BASIS
#
# The bands existed with no rule behind them, so "CRITICAL" was a label nobody
# owned. Seeded deliberately empty: a risk methodology shipped with someone
# else's assumptions is worse than none, because it looks decided.
# =============================================================================

RISK_FACTORS = [
    ('match_score',    'Match score',            'Score returned by the screening engine'),
    ('list_source',    'List source',            'Which list the match came from, e.g. EMLCU, OFAC'),
    ('list_type',      'Listing type',           'Sanctions, PEP, adverse media, internal'),
    ('entity_type',    'Entity type',            'Individual or organisation'),
    ('is_pep',         'PEP status',             'Whether the subject is a politically exposed person'),
    ('country',        'Country',                'Nationality or country of the listing'),
    ('adverse_media',  'Adverse media',          'Negative media found against the subject'),
    ('customer_type',  'Customer type',          'Merchant, agent, individual'),
    ('manual',         'Manual override',        'Set by a compliance officer on the case'),
]
RISK_OPERATORS = [('gte', 'is at least'), ('lte', 'is at most'),
                  ('equals', 'equals'), ('in', 'is one of'), ('contains', 'contains')]
RISK_BANDS = ['CRITICAL', 'HIGH', 'MODERATE', 'LOW']


@screening_bp.route('/ongoing/criteria', methods=['GET', 'POST'])
@login_required
@permission_required('ongoing_screening', level='edit')
def risk_criteria():
    from database.db import execute_db, query_db

    if request.method == 'POST':
        act = request.form.get('action')
        if act == 'add':
            if not request.form.get('band') or not request.form.get('factor'):
                flash(gettext('Band and factor are both required.'), 'danger')
            else:
                execute_db("""INSERT INTO screening_risk_criteria
                                (band, factor, operator, value, weight, description, created_by)
                              VALUES (%s,%s,%s,%s,%s,%s,%s)""",
                           (request.form.get('band'), request.form.get('factor'),
                            request.form.get('operator') or 'equals',
                            (request.form.get('value') or '').strip() or None,
                            int(request.form.get('weight') or 1),
                            (request.form.get('description') or '').strip() or None,
                            current_user.id))
                flash(gettext('Criterion added.'), 'success')
        elif act == 'toggle':
            execute_db("UPDATE screening_risk_criteria SET is_active = NOT is_active, "
                       "updated_by=%s, updated_at=NOW() WHERE id=%s",
                       (current_user.id, request.form.get('criterion_id')))
            flash(gettext('Criterion enabled/disabled.'), 'info')
        elif act == 'delete':
            execute_db("DELETE FROM screening_risk_criteria WHERE id=%s",
                       (request.form.get('criterion_id'),))
            flash(gettext('Criterion removed.'), 'info')
        return redirect(url_for('screening.risk_criteria'))

    return render_template(
        'screening/risk_criteria.html',
        criteria=query_db("""SELECT c.*,
                   TRIM(COALESCE(u.first_name,'') || ' ' || COALESCE(u.last_name,'')) AS created_by_name,
                   u.email AS created_by_email
                 FROM screening_risk_criteria c
                 LEFT JOIN users u ON u.id = c.created_by
                 ORDER BY CASE c.band WHEN 'CRITICAL' THEN 0 WHEN 'HIGH' THEN 1
                                      WHEN 'MODERATE' THEN 2 ELSE 3 END, c.id"""),
        factors=RISK_FACTORS, operators=RISK_OPERATORS, bands=RISK_BANDS)


# =============================================================================
# Confirmed Matches register  (Phase B)  + sortable list helper  (Phase C)
# =============================================================================

# Whitelisted sort columns. Never interpolate a user-supplied column name into
# SQL — this maps a request parameter to a known-safe expression instead.
CM_SORT = {
    'name':    'entity_name', 'matched': 'matched_name', 'source': 'list_source',
    'type':    'list_type',   'score':   'match_score',  'confirmed': 'confirmed_at',
    'status':  'status',      'action':  'action_taken',
}
HIST_SORT = {
    'name':   'h.entity_name',  'date':   'h.screening_date',
    'score':  'h.highest_score','module': 'h.source_module',
    'result': 'h.screening_result', 'matches': 'h.total_matches_found',
    'status': 'h.status',
}


def _sort_clause(mapping, default_key, default_dir='desc'):
    """(order_by_sql, key, direction) from the request, safely."""
    key = request.args.get('sort', default_key)
    direction = 'asc' if request.args.get('dir', default_dir).lower() == 'asc' else 'desc'
    col = mapping.get(key, mapping[default_key])
    if key not in mapping:
        key = default_key
    return f'{col} {direction.upper()} NULLS LAST', key, direction


@screening_bp.route('/confirmed-matches')
@login_required
@permission_required('screening')
def confirmed_matches():
    """Subjects confirmed as genuine matches.

    This is the register a regulator asks to see: who matched what, on which
    list, who decided, and what was done about it.
    """
    from database.db import query_db
    from screening.cache import list_sources

    where, params = [], []
    if request.args.get('q'):
        where.append('entity_name ILIKE %s'); params.append(f"%{request.args['q']}%")
    if request.args.get('source'):
        where.append('list_source = %s'); params.append(request.args['source'])
    if request.args.get('list_type'):
        where.append('list_type = %s'); params.append(request.args['list_type'])
    if request.args.get('status'):
        where.append('status = %s'); params.append(request.args['status'])
    # score floor, and a separate floor per list type — a sanctions hit and a
    # PEP hit do not warrant the same threshold
    if request.args.get('min_score'):
        where.append('match_score >= %s'); params.append(float(request.args['min_score']))
    if request.args.get('min_sanctions'):
        where.append("(list_type <> 'sanctions' OR match_score >= %s)")
        params.append(float(request.args['min_sanctions']))
    if request.args.get('min_pep'):
        where.append("(list_type <> 'pep' OR match_score >= %s)")
        params.append(float(request.args['min_pep']))

    clause = ('WHERE ' + ' AND '.join(where)) if where else ''
    order, sort_key, sort_dir = _sort_clause(CM_SORT, 'confirmed')

    rows = query_db(f"""SELECT c.*,
                          TRIM(COALESCE(u.first_name,'')||' '||COALESCE(u.last_name,'')) AS confirmed_by_name
                        FROM confirmed_matches c
                        LEFT JOIN users u ON u.id = c.confirmed_by
                        {clause} ORDER BY {order} LIMIT 500""", tuple(params))
    from screening.source_mask import mask_matches as _mask_matches
    rows = _mask_matches([dict(r) for r in rows])     # local lists: generic category (superadmin: the real one)

    return render_template('screening/confirmed_matches.html',
                           rows=rows, sort=sort_key, dir=sort_dir,
                           sources=list_sources(),
                           args=request.args,
                           summary=query_db("""SELECT count(*) AS total,
                                   count(*) FILTER (WHERE status='open')     AS open,
                                   count(*) FILTER (WHERE status='reported') AS reported,
                                   count(*) FILTER (WHERE str_reference IS NOT NULL) AS with_str,
                                   count(DISTINCT normalized_name) AS subjects
                                 FROM confirmed_matches""", one=True),
                           can_edit=current_user.can_edit('screening'))


@screening_bp.route('/confirmed-matches/<int:match_id>/update', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def confirmed_match_update(match_id):
    from database.db import execute_db, query_db

    row = query_db("SELECT id, entity_name FROM confirmed_matches WHERE id=%s",
                   (match_id,), one=True)
    if not row:
        flash(gettext('Record not found.'), 'danger')
        return redirect(url_for('screening.confirmed_matches'))

    action = request.form.get('action_taken') or None
    str_ref = (request.form.get('str_reference') or '').strip() or None
    notes = (request.form.get('notes') or '').strip() or None
    status = request.form.get('status') or 'open'

    execute_db("""UPDATE confirmed_matches
                     SET action_taken=%s, str_reference=%s, notes=%s, status=%s,
                         reported_to_emlcu = (%s IS NOT NULL),
                         str_filed_at = CASE WHEN %s IS NOT NULL AND str_filed_at IS NULL
                                             THEN NOW() ELSE str_filed_at END,
                         str_filed_by = CASE WHEN %s IS NOT NULL AND str_filed_by IS NULL
                                             THEN %s ELSE str_filed_by END,
                         closed_at = CASE WHEN %s = 'closed' THEN NOW() ELSE NULL END,
                         closed_by = CASE WHEN %s = 'closed' THEN %s ELSE NULL END
                   WHERE id=%s""",
               (action, str_ref, notes, status, str_ref, str_ref, str_ref,
                current_user.id, status, status, current_user.id, match_id))
    flash(f'Record updated for {dict(row)["entity_name"]}.', 'success')
    return redirect(request.referrer or url_for('screening.confirmed_matches'))


# ---------------------------------------------------------------------------
# Screening Quality: list freshness, index coverage, measured accuracy
# ---------------------------------------------------------------------------
@screening_bp.route('/quality')
@login_required
@permission_required('screening')
def quality():
    from screening import quality_service as qs
    fresh = qs.list_freshness()
    runs = qs.quality_runs()
    latest = runs[0] if runs else None
    cases = qs.run_cases(latest['id']) if latest else []
    misses = [c for c in cases if c.get('variant') not in ('negative', 'id_different', 'short_form')
              and not c.get('found')][:25]
    false_alerts = [c for c in cases if c.get('variant') == 'negative'
                    and c.get('status') in ('CONFIRMED_HIT', 'POTENTIAL_MATCH')][:25]
    return render_template('screening/quality.html', fresh=fresh, internal=qs.internal_lists(),
                           coverage=qs.index_coverage(fresh), runs=runs, latest=latest,
                           misses=misses, false_alerts=false_alerts, targets=qs.TARGETS,
                           delta=__import__('screening.source_mask', fromlist=['m']).mask_tree(qs.delta_overview()))


@screening_bp.route('/quality/delta/run', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def quality_delta_run():
    from flask_babel import gettext as _
    import subprocess
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    with open(os.path.join(base, 'logs', 'screening_delta.log'), 'a') as lf:
        subprocess.Popen([sys.executable, os.path.join(base, 'scripts', 'screening_delta_rescreen.py')],
                         cwd=base, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    flash(_('Re-screening started. It usually takes less than a minute; refresh this page.'), 'info')
    return redirect(url_for('screening.quality') + '#delta')


@screening_bp.route('/quality/delta/<int:hit_id>', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def quality_delta_review(hit_id):
    from flask_babel import gettext as _
    status = request.form.get('status')
    note = (request.form.get('note') or '').strip()
    if status not in ('true_match', 'false_positive'):
        flash(_('Choose true match or false positive.'), 'danger')
        return redirect(url_for('screening.quality') + '#delta')
    if not note:
        flash(_('Write how you reached the decision.'), 'danger')
        return redirect(url_for('screening.quality') + '#delta')
    execute_db("""UPDATE screening_delta_hits SET status = %s, review_note = %s, reviewed_by = %s,
                   reviewed_at = now() WHERE id = %s AND status = 'open'""",
               (status, note[:2000], current_user.id, hit_id))
    left = query_db("SELECT count(*) AS n FROM screening_delta_hits WHERE status = 'open'", one=True)
    if left and not left['n']:
        try:
            from regcontrols.alerts import resolve_alerts
            resolve_alerts(['screening_delta_hit'], note='all delta re-screening hits reviewed')
        except Exception:
            pass
    flash(_('Decision recorded.'), 'success')
    return redirect(url_for('screening.quality') + '#delta')


@screening_bp.route('/quality/run', methods=['POST'])
@login_required
@permission_required('screening', level='edit')
def quality_run():
    from flask_babel import gettext as _
    if not current_user.is_admin() and not current_user.is_compliance_officer():
        flash(_('Only administrators and compliance officers can start an evaluation.'), 'danger')
        return redirect(url_for('screening.quality'))
    import subprocess
    base = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    log_path = os.path.join(base, 'logs', 'screening_quality_eval.log')
    with open(log_path, 'a') as lf:
        subprocess.Popen([sys.executable, os.path.join(base, 'scripts', 'screening_quality_eval.py'),
                          '--kind', 'manual', '--names', '30'],
                         cwd=base, stdout=lf, stderr=subprocess.STDOUT, start_new_session=True)
    flash(_('Evaluation started. It takes about 10 minutes; refresh this page to see the result.'), 'info')
    return redirect(url_for('screening.quality'))


# =============================================================================
# Four-eyes: MLRO approval queue for clearances and whitelist entries
# =============================================================================

def _wl_request_activation(wid, name, previous_status, reason, action):
    execute_db("""UPDATE screening_whitelist
                     SET status = 'Pending Approval', requested_by = %s, requested_at = NOW(),
                         request_reason = %s, notes = %s
                   WHERE id = %s""", (current_user.id, reason, reason, wid))
    execute_db("""INSERT INTO screening_whitelist_audit
                    (whitelist_id, entry_name, action, previous_status, new_status, reason, performed_by)
                  VALUES (%s,%s,%s,%s,'Pending Approval',%s,%s)""",
               (wid, name, action, previous_status, reason, current_user.id))
    _audit('Whitelist activation requested', wid, f"{name!r}: {reason}")
    CL.notify_approvers(gettext('Whitelist entry awaiting your approval'),
                        gettext('%(name)s was proposed for the whitelist and does not suppress alerts until you approve it.', name=name),
                        link=url_for('screening.approvals'), exclude=current_user.id)


@screening_bp.route('/approvals')
@login_required
@permission_required('screening', level='view')
def approvals():
    """What waits for the MLRO: hit clearances and whitelist entries."""
    show = request.args.get('show', 'pending')
    where = "WHERE r.status = 'pending'" if show != 'decided' else "WHERE r.status <> 'pending'"
    # ---- p4-reports: drill-down (proposals of / decisions by one user) ----
    if request.args.get('requested_by', type=int):
        where += " AND r.requested_by = %d" % request.args.get('requested_by', type=int)
    if request.args.get('decided_by', type=int):
        where += " AND r.decided_by = %d" % request.args.get('decided_by', type=int)
    # ---- end p4-reports ----
    reqs = query_db(f"""
        SELECT r.*,
               TRIM(COALESCE(u.first_name,'') || ' ' || COALESCE(u.last_name,'')) AS requested_by_name,
               TRIM(COALESCE(d.first_name,'') || ' ' || COALESCE(d.last_name,'')) AS decided_by_name
          FROM screening_clearance_requests r
          LEFT JOIN users u ON u.id = r.requested_by
          LEFT JOIN users d ON d.id = r.decided_by
          {where}
         ORDER BY r.requested_at DESC LIMIT 200""")
    wl = query_db("""
        SELECT w.*, TRIM(COALESCE(u.first_name,'') || ' ' || COALESCE(u.last_name,'')) AS requested_by_name
          FROM screening_whitelist w
          LEFT JOIN users u ON u.id = COALESCE(w.requested_by, w.added_by)
         WHERE w.status = 'Pending Approval'
         ORDER BY w.requested_at NULLS LAST, w.id""")
    # P4-6 (p4-evidence): SLA per pending decision
    sla_hours = _p4_sla_hours()
    now = datetime.now()
    overdue = 0
    for r in (reqs or []):
        try:
            if r.get('status') == 'pending' and r.get('requested_at'):
                age_h = (now - r['requested_at']).total_seconds() / 3600.0
                r['sla_age_h'] = round(age_h, 1)
                r['sla_overdue'] = age_h > sla_hours
                overdue += 1 if r['sla_overdue'] else 0
        except Exception:
            pass
    return render_template('screening/approvals.html', reqs=reqs, wl=wl, show=show,
                           can_approve=CL.can_approve(current_user),
                           threshold=CL.approval_threshold(), sla_hours=sla_hours, sla_overdue=overdue)


def _p4_sla_hours():
    try:
        r = query_db("SELECT config_value FROM screening_config WHERE config_key = 'clearance_sla_hours'", one=True)
        v = float(r['config_value']) if r and r['config_value'] else 24.0
        return v if 1 <= v <= 24 * 30 else 24.0
    except Exception:
        return 24.0


@screening_bp.route('/approvals/<int:rid>/decide', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def approval_decide(rid):
    if not CL.can_approve(current_user):
        flash(gettext('Only the MLRO (approval authority) can approve or reject a clearance.'), 'danger')
        return redirect(url_for('screening.approvals'))
    act = request.form.get('action')
    comment = (request.form.get('comment') or '').strip()
    if act not in ('approve', 'reject'):
        flash(gettext('Unknown decision.'), 'danger')
        return redirect(url_for('screening.approvals'))
    if len(comment) < 5:
        flash(gettext('A comment is required to approve or reject.'), 'danger')
        return redirect(url_for('screening.approvals'))
    req = query_db("SELECT * FROM screening_clearance_requests WHERE id = %s", (rid,), one=True)
    if not req or req['status'] != 'pending':
        flash(gettext('This request has already been decided.'), 'warning')
        return redirect(url_for('screening.approvals'))
    err = CL.maker_checker_error(current_user.id, req['requested_by'])
    if err:
        flash(gettext(err), 'danger')
        return redirect(url_for('screening.approvals'))
    new_status = 'approved' if act == 'approve' else 'rejected'
    got = query_db("""UPDATE screening_clearance_requests
                         SET status = %s, decided_by = %s, decided_at = NOW(), decision_comment = %s
                       WHERE id = %s AND status = 'pending' RETURNING id""",
                   (new_status, current_user.id, comment, rid), one=True)
    get_db().commit()
    if not got:
        flash(gettext('This request has already been decided.'), 'warning')
        return redirect(url_for('screening.approvals'))
    tt, tid, maker = req['target_type'], req['target_id'], req['requested_by']
    if act == 'approve':
        notes = f"{req['reason']} | MLRO approval: {comment}"
        if tt == 'queue':
            item = query_db("SELECT * FROM screening_queue WHERE id = %s", (tid,), one=True)
            if item:
                _apply_queue_clearance(item, notes, maker, approved_by=current_user.id, approval_comment=comment)
            link = url_for('screening.queue_review', id=tid)
        else:
            _apply_result_clearance(tid, notes, maker, approved_by=current_user.id, approval_comment=comment)
            link = url_for('screening.view_result', id=tid)
        CL.log_decision(tt, tid, 'approved', req['proposed_decision'], comment, current_user.id, rid)
        _audit('Clearance approved (four-eyes)', tid, f"{tt} #{tid} {req['entity_name']!r}: {comment}")
        msg = gettext('Your clearance of %(name)s was approved by %(user)s.', name=req['entity_name'], user=current_user.get_full_name())
        flash(gettext('Clearance approved. It now takes effect.'), 'success')
    else:
        prev = req['previous_status']
        if tt == 'queue':
            prev = prev if prev in ('Pending', 'In Review') else 'In Review'
            execute_db("UPDATE screening_queue SET status = %s WHERE id = %s AND status = %s",
                       (prev, tid, CL.QUEUE_PENDING_APPROVAL))
            link = url_for('screening.queue_review', id=tid)
        else:
            execute_db("UPDATE screening_results SET status = 'PENDING' WHERE id = %s AND status = %s",
                       (tid, CL.RESULT_PENDING_APPROVAL))
            link = url_for('screening.view_result', id=tid)
        CL.log_decision(tt, tid, 'rejected', req['proposed_decision'], comment, current_user.id, rid)
        _audit('Clearance rejected (four-eyes)', tid, f"{tt} #{tid} {req['entity_name']!r}: {comment}")
        msg = gettext('Your clearance of %(name)s was rejected by %(user)s: %(comment)s',
                      name=req['entity_name'], user=current_user.get_full_name(), comment=comment)
        flash(gettext('Clearance rejected. The hit is open again for review.'), 'warning')
    try:
        from services.notification_service import notify
        notify([maker], gettext('Clearance decision'), msg, link=link,
               category='success' if act == 'approve' else 'warning')
    except Exception as e:
        logger.error(f"notify maker failed: {e}")
    return redirect(request.form.get('next') or url_for('screening.approvals'))


@screening_bp.route('/whitelist/<int:id>/approval', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def whitelist_approval(id):
    """Approve, reject or renew a whitelist entry (MLRO only, with a reason)."""
    back = request.form.get('next') or url_for('screening.manage_whitelist')
    if not CL.can_approve(current_user):
        flash(gettext('Only the MLRO (approval authority) can approve, reject or renew whitelist entries.'), 'danger')
        return redirect(back)
    act = request.form.get('action')
    comment = (request.form.get('comment') or '').strip()
    if act not in ('approve', 'reject', 'renew'):
        flash(gettext('Unknown decision.'), 'danger')
        return redirect(back)
    if len(comment) < 5:
        flash(gettext('A reason is required.'), 'danger')
        return redirect(back)
    e = query_db("SELECT * FROM screening_whitelist WHERE id = %s", (id,), one=True)
    if not e:
        flash(gettext('Whitelist entry not found.'), 'danger')
        return redirect(back)
    maker = e['requested_by'] or e['added_by']
    if act in ('approve', 'reject'):
        if e['status'] != CL.WL_PENDING:
            flash(gettext('This entry is not waiting for approval.'), 'warning')
            return redirect(back)
        err = CL.maker_checker_error(current_user.id, maker)
        if err:
            flash(gettext(err), 'danger')
            return redirect(back)
    if act == 'approve':
        review, rerr = CL.parse_review_date(e['review_date'])
        if rerr:          # the proposed date has passed while waiting: default +12 months
            review = CL.default_review_date()
        execute_db("""UPDATE screening_whitelist
                         SET status = 'Active', approved_by = %s, approval_date = %s, approval_basis = 'mlro',
                             approval_comment = %s, review_date = %s
                       WHERE id = %s AND status = 'Pending Approval'""",
                   (current_user.id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), comment, review.isoformat(), id))
        new_status, audit_action = 'Active', 'approved'
        flash(gettext('"%(name)s" approved. It now suppresses alerts until %(date)s.', name=e['name'], date=review.isoformat()), 'success')
    elif act == 'reject':
        execute_db("""UPDATE screening_whitelist
                         SET status = 'Rejected', rejected_by = %s, rejected_at = NOW(), approval_comment = %s
                       WHERE id = %s AND status = 'Pending Approval'""", (current_user.id, comment, id))
        new_status, audit_action = 'Rejected', 'rejected'
        flash(gettext('"%(name)s" rejected. It does not suppress alerts.', name=e['name']), 'warning')
    else:
        if e['status'] != CL.WL_ACTIVE:
            flash(gettext('Only an active entry can be renewed.'), 'warning')
            return redirect(back)
        review, rerr = CL.parse_review_date(request.form.get('review_date'))
        if rerr:
            flash(gettext(rerr), 'danger')
            return redirect(back)
        execute_db("""UPDATE screening_whitelist
                         SET review_date = %s, approved_by = %s, approval_date = %s, approval_basis = 'mlro',
                             approval_comment = %s
                       WHERE id = %s""",
                   (review.isoformat(), current_user.id, datetime.now().strftime("%Y-%m-%d %H:%M:%S"), comment, id))
        new_status, audit_action = 'Active', 'renewed'
        comment = f"{comment} (new review date {review.isoformat()})"
        flash(gettext('"%(name)s" renewed until %(date)s.', name=e['name'], date=review.isoformat()), 'success')
    execute_db("""INSERT INTO screening_whitelist_audit
                    (whitelist_id, entry_name, action, previous_status, new_status, reason, performed_by)
                  VALUES (%s,%s,%s,%s,%s,%s,%s)""",
               (id, e['name'], audit_action, e['status'], new_status, comment, current_user.id))
    _audit(f'Whitelist entry {audit_action}', id, f"{e['name']!r}: {comment}")
    if act != 'renew' and maker:
        try:
            from services.notification_service import notify
            notify([maker], gettext('Whitelist decision'),
                   gettext('%(name)s: %(decision)s by %(user)s.', name=e['name'],
                           decision=gettext('approved') if act == 'approve' else gettext('rejected'),
                           user=current_user.get_full_name()),
                   link=url_for('screening.whitelist_case', id=id))
        except Exception as ex:
            logger.error(f"notify maker failed: {ex}")
    return redirect(back)


@screening_bp.route('/admin/gold-review', methods=['GET', 'POST'])
@login_required
def gold_review():
    """Gold Set human review by hand in Excel (admin only, audited)."""
    from flask import abort
    from screening import gold_review as GR
    if not current_user.is_admin():
        abort(403)
    if request.method == 'POST':
        f = request.files.get('review_file')
        if not f or not (f.filename or '').lower().endswith('.xlsx'):
            flash(gettext('Choose the filled review workbook (.xlsx).'), 'error')
            return redirect(url_for('screening.config'))
        data = io.BytesIO(f.read(5 * 1024 * 1024 + 1))
        if data.getbuffer().nbytes > 5 * 1024 * 1024:
            flash(gettext('The file is too large.'), 'error')
            return redirect(url_for('screening.config'))
        decisions, problems = GR.parse_upload(data)
        if problems:
            flash(gettext('The review file was not saved: %(p)s', p=' | '.join(problems[:8])), 'error')
            return redirect(url_for('screening.config'))
        totals = GR.save(decisions, current_user.id)
        _audit('Gold Set review uploaded', None,
               f"{len(decisions)} decisions in this file; total reviewed {totals['reviewed']}, "
               f"wrong {totals['wrong']}, unsure {totals['unsure']}")
        flash(gettext('Review saved: %(n)s decisions in this file; %(r)s reviewed so far (%(w)s wrong, %(u)s unsure).',
                      n=len(decisions), r=totals['reviewed'], w=totals['wrong'], u=totals['unsure']), 'success')
        return redirect(url_for('screening.config'))
    try:
        out, n = GR.build_xlsx()
    except OSError:
        flash(gettext('The Gold Set review sample is not available on this server.'), 'error')
        return redirect(url_for('screening.config'))
    _audit('Gold Set review sheet downloaded', None, f'{n} pairs')
    return send_file(out, as_attachment=True, download_name=f"gold_set_review_v{GR.VERSION}.xlsx",
                     mimetype='application/vnd.openxmlformats-officedocument.spreadsheetml.sheet')


# ---------------------------------------------------------------------------
# List versions, update guard, rollback and freshness (Phase 2: P2-1, P2-7)
# ---------------------------------------------------------------------------
import re
LIST_SETTING_FIELDS = (('age', 'max_age_hours'), ('drop', 'max_drop_pct'), ('delist', 'max_delist_pct'),
                       ('min', 'min_abs'))


def _lv_can_act():
    return current_user.is_admin() or CL.can_approve(current_user)


@screening_bp.route('/lists/versions')
@login_required
@permission_required('screening', level='view')
def list_versions():
    from screening import list_versions as LV
    conn = LV.connect()
    try:
        fresh = LV.freshness(conn)
        hist = LV.history(conn, request.args.get('source') or None, limit=80)
        guard_cfg = LV._cfg_json(conn, LV.GUARD_KEY)
        age_cfg = LV._cfg_json(conn, LV.MAX_AGE_KEY)
        targets = {}
        for f in fresh:
            cur_v, prev_v = LV.rollback_target(conn, f['source'])
            if cur_v and prev_v and prev_v.get('has_snapshot'):
                targets[f['source']] = {'current': cur_v['version_no'], 'previous': prev_v['version_no'],
                                        'records': prev_v['snapshot_count']}
        settings = []
        for f in [{'source': 'default', 'name': gettext('All lists (default)')}] + fresh:
            g = guard_cfg.get(f['source']) if isinstance(guard_cfg.get(f['source']), dict) else {}
            settings.append({'source': f['source'], 'name': f['name'],
                             'age': age_cfg.get(f['source']), 'drop': g.get('max_drop_pct'),
                             'delist': g.get('max_delist_pct'), 'min': g.get('min_abs'),
                             'effective': (LV.guard_settings(conn, f['source'], guard_cfg),
                                           LV.max_age_hours(f['source'], age_cfg, f.get('freq')))})
    finally:
        conn.close()
    blocked = [h for h in hist if h['status'] == 'BLOCKED' and not h['approval_used_by']]
    return render_template('screening/list_versions.html', fresh=fresh, history=hist, blocked=blocked,
                           targets=targets, settings=settings, can_act=_lv_can_act(),
                           source_filter=request.args.get('source') or '')


@screening_bp.route('/lists/versions/<int:vid>/approve', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def list_version_approve(vid):
    if not _lv_can_act():
        flash(gettext('Only the MLRO (approval authority) can approve a blocked list update.'), 'error')
        return redirect(url_for('screening.list_versions'))
    from screening import list_versions as LV
    conn = LV.connect()
    try:
        row = LV.approve(conn, vid, current_user.id, request.form.get('reason'))
        src = conn.cursor()
        src.execute("SELECT id FROM screening_data_sources WHERE source_name = %s AND is_active = 1", (row['source'],))
        ds = src.fetchone()
        conn.rollback()
    except ValueError as e:
        conn.close()
        flash(gettext('Not approved: %(e)s', e=str(e)), 'error')
        return redirect(url_for('screening.list_versions'))
    conn.close()
    _audit('Blocked list update approved', vid,
           f"{row['source']} version {row['version_no']}; reason: {(request.form.get('reason') or '').strip()}")
    if ds:
        db_config = dict(get_config().POSTGRES_CONFIG)
        uid = current_user.id

        def _run(source_id):
            try:
                from screening.data_updater_enhanced import EnhancedDataUpdater
                up = EnhancedDataUpdater(db_config)
                up.version_trigger = 'approved'
                up.update_watchlist(source_id=source_id, user_id=uid)
                up.close_db()
                trigger_es_incremental_sync()
            except Exception:
                logger.exception('approved list update failed')
        threading.Thread(target=_run, args=(ds[0],), daemon=True).start()
        flash(gettext('Approved. The update of %(s)s is running again now; if the download is unchanged it will be applied.',
                      s=row['source']), 'success')
    else:
        flash(gettext('Approved. Run the import of %(s)s again with the same file to apply it.', s=row['source']),
              'success')
    return redirect(url_for('screening.list_versions'))


@screening_bp.route('/lists/<source>/rollback', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def list_rollback(source):
    if not _lv_can_act():
        flash(gettext('Only the MLRO (approval authority) can roll a list back.'), 'error')
        return redirect(url_for('screening.list_versions'))
    from screening import list_versions as LV
    reason = (request.form.get('reason') or '').strip()
    if len(reason) < 15:
        flash(gettext('Please give the reason for the rollback (at least 15 characters). Nothing was changed.'), 'error')
        return redirect(url_for('screening.list_versions'))
    conn = LV.connect()
    try:
        problem = LV.rollback_problem(conn, source)
        cur_v, prev_v = LV.rollback_target(conn, source)
    finally:
        conn.close()
    if problem:
        flash(gettext('Rollback not started: %(p)s', p=problem), 'error')
        return redirect(url_for('screening.list_versions'))
    if not (cur_v and prev_v and prev_v.get('has_snapshot')):
        flash(gettext('There is no earlier version of this list to go back to.'), 'error')
        return redirect(url_for('screening.list_versions'))
    uid = current_user.id
    _audit('List rollback started', None,
           f"{source}: version {cur_v['version_no']} -> back to version {prev_v['version_no']}; reason: {reason}")

    def _run():
        c = LV.connect()
        try:
            out = LV.rollback(c, source, uid, reason)
            logger.warning(f'[LIST ROLLBACK] {out}')
            LV.audit(c, uid, 'List rollback completed',
                     f"{source}: now version {out['version_no']} (restored version {out['restored_version']}); "
                     f"deactivated {out['deactivated']}, reactivated {out['reactivated']}, "
                     f"active {out['active_before']} -> {out['active_after']}")
            trigger_es_incremental_sync()
        except Exception as e:
            logger.exception('list rollback failed')
            LV.audit(c, uid, 'List rollback failed', f'{source}: {str(e)[:300]}')
            LV.alert(c, source, 'rollback_failed', f'List rollback failed: {source}',
                     'The rollback did not complete; the list was left as it was. See the application log.', force=True)
        finally:
            c.close()
    threading.Thread(target=_run, daemon=True).start()
    flash(gettext('Rollback of %(s)s to version %(v)s started. It is recorded as a new version; the search index follows within minutes.',
                  s=source, v=prev_v['version_no']), 'success')
    return redirect(url_for('screening.list_versions'))


@screening_bp.route('/lists/versions/settings', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def list_version_settings():
    if not _lv_can_act():
        flash(gettext('Only the MLRO (approval authority) can change the list settings.'), 'error')
        return redirect(url_for('screening.list_versions'))
    from screening import list_versions as LV
    why = (request.form.get('reason') or '').strip()
    if len(why) < 15:
        flash(gettext('Please give the reason for the change (at least 15 characters). Nothing was saved.'), 'error')
        return redirect(url_for('screening.list_versions'))
    guard, age, skipped, shown = {}, {}, [], []
    sources = request.form.getlist('source')
    for s in sources:
        if not re.fullmatch(r'[a-z0-9_]{2,60}', s or ''):
            skipped.append(s)
            continue
        shown.append(s)
        for field, key in LIST_SETTING_FIELDS:
            raw = (request.form.get(f'{field}__{s}') or '').strip()
            if raw == '':
                continue
            if key == 'max_age_hours':
                age[s] = raw
            else:
                guard.setdefault(s, {})[key] = raw
    problems = LV.validate_settings(guard, age)
    if problems:
        flash(gettext('Nothing was saved: %(p)s', p='; '.join(problems[:6])), 'error')
        return redirect(url_for('screening.list_versions'))
    guard = {s: {k: float(v) for k, v in g.items()} for s, g in guard.items()}
    age = {s: float(v) for s, v in age.items()}
    conn = LV.connect()
    try:
        old_g, old_a = LV._cfg_json(conn, LV.GUARD_KEY), LV._cfg_json(conn, LV.MAX_AGE_KEY)
        # merge: lists shown on the form are replaced (a cleared field removes the override);
        # lists that were not on the form keep their stored values
        guard = dict({k: v for k, v in old_g.items() if k not in shown}, **guard)
        age = dict({k: v for k, v in old_a.items() if k not in shown}, **age)
        c = conn.cursor()
        for key, val, desc in ((LV.GUARD_KEY, guard, 'List update guard limits'),
                               (LV.MAX_AGE_KEY, age, 'Allowed age of each list (hours)')):
            c.execute("""INSERT INTO screening_config (config_key, config_value, category, description, updated_at)
                         VALUES (%s, %s, 'lists', %s, CURRENT_TIMESTAMP)
                         ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value,
                                                                updated_at = CURRENT_TIMESTAMP""",
                      (key, json.dumps(val, sort_keys=True), desc))
        conn.commit()
    finally:
        conn.close()
    if (old_g, old_a) != (guard, age):
        _audit('List update settings changed', None,
               f'guard {json.dumps(old_g, sort_keys=True)} -> {json.dumps(guard, sort_keys=True)}; '
               f'allowed age {json.dumps(old_a, sort_keys=True)} -> {json.dumps(age, sort_keys=True)}; reason: {why}')
    if skipped:
        flash(gettext('Not saved for these list names (invalid): %(n)s', n=', '.join(skipped[:10])), 'warning')
    flash(gettext('List settings saved.'), 'success')
    return redirect(url_for('screening.list_versions'))


# ============================================================================ P4-3 action by list type
# (kept as one block at the end of the file: another Phase 4 branch edits other parts of routes.py)
@screening_bp.route('/config/list-actions')
@login_required
@permission_required('screening', level='view')
def list_actions():
    from screening import workflow as WF
    table = WF.action_table(force=True)
    return render_template('screening/list_actions.html', types=WF.LIST_TYPES, labels=WF.LIST_TYPE_LABEL,
                           actions=WF.ACTIONS, table=table, defaults=WF.DEFAULT_TABLE, can_edit=_lv_can_act())


@screening_bp.route('/config/list-actions', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def list_actions_save():
    from screening import workflow as WF
    if not _lv_can_act():
        flash(gettext('Only the MLRO (approval authority) can change this table.'), 'error')
        return redirect(url_for('screening.list_actions'))
    why = (request.form.get('reason') or '').strip()
    if len(why) < 15:
        flash(gettext('Please give the reason for the change (at least 15 characters). Nothing was saved.'), 'error')
        return redirect(url_for('screening.list_actions'))
    old = WF.action_table(force=True)
    new = dict(old)
    for t in WF.LIST_TYPES:
        v = (request.form.get(f'action__{t}') or '').strip()
        if v:
            new[t] = v
    problems = WF.validate_table(new)
    if problems:
        flash(gettext('Nothing was saved: %(p)s', p='; '.join(problems[:6])), 'error')
        return redirect(url_for('screening.list_actions'))
    if new == old:
        flash(gettext('No change.'), 'info')
        return redirect(url_for('screening.list_actions'))
    execute_db(f"""INSERT INTO screening_config (config_key, config_value, category, description, updated_at)
                   VALUES ({get_param_style()}, {get_param_style()}, 'workflow', 'Action required for each kind of list (MLRO)', CURRENT_TIMESTAMP)
                   ON CONFLICT (config_key) DO UPDATE SET config_value = EXCLUDED.config_value, updated_at = CURRENT_TIMESTAMP""",
               (WF.TABLE_KEY, json.dumps(new, sort_keys=True)))
    changed = {k: f'{old.get(k)} -> {v}' for k, v in new.items() if old.get(k) != v}
    _audit('List action table changed', None, f'{json.dumps(changed, sort_keys=True)}; reason: {why}')
    WF.action_table(force=True)
    flash(gettext('Action table saved. It applies to new screenings (and to hits shown from older results).'), 'success')
    return redirect(url_for('screening.list_actions'))


# ==== P4-10 / G11 (p4-reports): screening work by user, hits by list and country ===============
def _rep_team_view():
    """Team-wide figures: MLRO (approval authority) and admins; everyone else sees their own."""
    try:
        return bool(current_user.is_admin() or CL.can_approve(current_user))
    except Exception:
        return False


def _rep_q(sql, params):
    return query_db(sql, params) or []


def _rep_meta(title, df, dt, team, extra=None):
    m = {'Report': gettext(title), 'Period': f'{df} - {dt}',
         'Scope': gettext('Team') if team else gettext('Own figures'),
         'Generated by': current_user.get_full_name(),
         'Generated at': datetime.now().strftime('%Y-%m-%d %H:%M')}
    m.update(extra or {})
    return m


_XLSX = 'application/vnd.openxmlformats-officedocument.spreadsheetml.sheet'


@screening_bp.route('/reports/team')
@login_required
@permission_required('screening', level='view')
def team_report():
    """P4-10: what each analyst / MLRO did in a period (an analyst sees only their own row)."""
    from screening import user_reports as UR
    df, dt, dt_x = UR.period(request.args.get('date_from'), request.args.get('date_to'))
    team = _rep_team_view()
    sla = _p4_sla_hours()
    rows = UR.user_stats(_rep_q, df, dt_x, sla_hours=sla, user_id=None if team else current_user.id)
    if request.args.get('export') == 'excel':
        data = UR.workbook(users=rows, tr=gettext,
                           meta=_rep_meta('Screening work by user', df, dt, team, {'SLA hours': sla}))
        _audit('Screening work report exported', None,
               f"period {df}..{dt}; scope {'team' if team else 'own'}; {len(rows)} user(s)")
        return send_file(io.BytesIO(data), mimetype=_XLSX, as_attachment=True,
                         download_name=f'screening_work_{df}_{dt}.xlsx')
    return render_template('screening/team_report.html', rows=rows, tot=UR.totals(rows),
                           date_from=df, date_to=dt, team=team, sla=sla)


@screening_bp.route('/reports/lists')
@login_required
@permission_required('screening', level='view')
def list_report():
    """G11: hits by list, list category, customer country and listed country, with the
    false-positive rate of each (for tuning). Team-wide, so MLRO / admin only."""
    from screening import user_reports as UR
    if not _rep_team_view():
        flash(gettext('Only the MLRO can see the team-wide breakdown by list and country.'), 'warning')
        return redirect(url_for('screening.team_report'))
    df, dt, dt_x = UR.period(request.args.get('date_from'), request.args.get('date_to'))
    bd = UR.list_breakdown(_rep_q, df, dt_x)
    from screening import list_display as _LD
    if not _LD.can_see_sources():                  # our list names, no source codes in drill-down links
        bd = dict(bd, by_list=_LD.regroup_rows(bd.get('by_list')))
    if request.args.get('export') == 'excel':
        data = UR.workbook(breakdown=bd, tr=gettext, meta=_rep_meta('Hits by list and country', df, dt, True))
        _audit('Screening list report exported', None, f'period {df}..{dt}; {bd["total"]} hit(s)')
        return send_file(io.BytesIO(data), mimetype=_XLSX, as_attachment=True,
                         download_name=f'screening_hits_by_list_{df}_{dt}.xlsx')
    return render_template('screening/list_report.html', bd=bd, date_from=df, date_to=dt)
# ==== end P4-10 / G11 ===========================================================================


# ============================================================================================
# p4-parties: G10 related parties on the result page, G13 PEP relatives / associates (manual)
# ============================================================================================
def _g10_parties(rid):
    """Parties section of a merchant / corporate customer's screening result (None otherwise)."""
    try:
        from kyb import parties_screening as _g10
        return _g10.for_result(rid)
    except Exception:
        return None


def _g13_relation_back(rid):
    back = request.form.get('back') or ''
    if back.startswith('/screening/result/'):
        return redirect(back)
    return redirect(url_for('screening.view_result', id=rid)) if rid else redirect(url_for('screening.dashboard'))


@screening_bp.route('/pep-relations/add', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def pep_relation_add():
    """G13: the MLRO records that a listed record is a relative / close associate of a listed PEP
    (reason required, audited). Both records must belong to the screening result."""
    import psycopg2
    import psycopg2.extras
    from flask import abort
    from config import Config
    from screening import pep_relations as PR
    from screening import profile_view as pv
    if not (current_user.is_admin() or CL.can_approve(current_user)):
        abort(403)
    rid = request.form.get('rid', type=int)
    this_id = request.form.get('this_id', type=int)
    other_id = request.form.get('other_id', type=int)
    direction = request.form.get('direction') or 'relative_of'
    rtype = request.form.get('relation_type') or ''
    relship = (request.form.get('relationship') or '').strip()
    reason = (request.form.get('reason') or '').strip()
    result = query_db(f"SELECT matches FROM screening_results WHERE id = {get_param_style()}", (rid,), one=True) if rid else None
    if not result or not this_id or not other_id:
        abort(404)
    matches_all = result['matches']
    matches_all = json.loads(matches_all) if isinstance(matches_all, str) else (matches_all or [])
    hit_ids = {str(x.get('id')) for x in matches_all if isinstance(x, dict)
               and not str(x.get('source') or '').upper().startswith('INTERNAL')}
    if str(this_id) not in hit_ids:
        abort(403)                      # the record must be a hit of this result
    conn = psycopg2.connect(**Config.POSTGRES_CONFIG, cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur = conn.cursor()
        cur.execute("SELECT * FROM screening_watchlist WHERE id = ANY(%s) AND is_active = 1", ([this_id, other_id],))
        rows = {r['id']: dict(r) for r in cur.fetchall()}
        if this_id not in rows or other_id not in rows:
            flash(gettext('Both records must be active listed records.'), 'warning')
            return _g13_relation_back(rid)
        this_row, other_row = rows[this_id], rows[other_id]
        pep_row, rel_row = (other_row, this_row) if direction == 'relative_of' else (this_row, other_row)
        try:
            new_id = PR.add_manual(conn, pep_row, rel_row, rtype, relship, current_user.id, reason)
        except ValueError as e:
            conn.rollback()
            flash(gettext(str(e)), 'warning')
            return _g13_relation_back(rid)
        cur.execute("""INSERT INTO audit_logs (user_id, action, module, item_id, details, ip_address, created_at)
                       VALUES (%s, 'PEP relation added', 'Screening', %s, %s, %s, now())""",
                    (current_user.id, new_id,
                     f'Relation {new_id}: watchlist #{rel_row["id"]} is {rtype} of #{pep_row["id"]} '
                     f'({relship[:60]}); result {rid}; reason: {reason[:300]}', request.remote_addr))
        conn.commit()
        flash(gettext('Relation recorded.'), 'success')
    except Exception:
        conn.rollback()
        current_app.logger.exception('G13: relation could not be recorded')
        flash(gettext('The relation could not be recorded.'), 'danger')
    finally:
        conn.close()
    return _g13_relation_back(rid)


@screening_bp.route('/pep-relations/<int:relation_id>/remove', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def pep_relation_remove(relation_id):
    """G13: the MLRO removes a relation (kept as inactive; an import never revives it)."""
    import psycopg2
    import psycopg2.extras
    from flask import abort
    from config import Config
    from screening import pep_relations as PR
    if not (current_user.is_admin() or CL.can_approve(current_user)):
        abort(403)
    rid = request.form.get('rid', type=int)
    reason = (request.form.get('reason') or '').strip()
    result = query_db(f"SELECT matches FROM screening_results WHERE id = {get_param_style()}", (rid,), one=True) if rid else None
    if not result:
        abort(404)
    matches_all = result['matches']
    matches_all = json.loads(matches_all) if isinstance(matches_all, str) else (matches_all or [])
    conn = psycopg2.connect(**Config.POSTGRES_CONFIG, cursor_factory=psycopg2.extras.RealDictCursor)
    try:
        cur = conn.cursor()
        # the relation must touch a hit of this result
        sids = {(PR.side_source(x.get('source')), str(x.get('source_id'))) for x in matches_all
                if isinstance(x, dict) and x.get('source_id')}
        cur.execute("""SELECT pep_source, pep_source_id, related_source, related_source_id
                         FROM screening_pep_relations WHERE id = %s""", (relation_id,))
        r = cur.fetchone()
        if not r or not ({(r['pep_source'], r['pep_source_id']), (r['related_source'], r['related_source_id'])} & sids):
            abort(403)
        try:
            ok = PR.deactivate(conn, relation_id, current_user.id, reason)
        except ValueError as e:
            conn.rollback()
            flash(gettext(str(e)), 'warning')
            return _g13_relation_back(rid)
        if ok:
            cur.execute("""INSERT INTO audit_logs (user_id, action, module, item_id, details, ip_address, created_at)
                           VALUES (%s, 'PEP relation removed', 'Screening', %s, %s, %s, now())""",
                        (current_user.id, relation_id, f'Relation {relation_id} removed; result {rid}; reason: {reason[:300]}',
                         request.remote_addr))
        conn.commit()
        flash(gettext('Relation removed.') if ok else gettext('The relation was already removed.'), 'success' if ok else 'info')
    except Exception as e:
        conn.rollback()
        if getattr(e, 'code', None) == 403:
            raise
        current_app.logger.exception('G13: relation could not be removed')
        flash(gettext('The relation could not be removed.'), 'danger')
    finally:
        conn.close()
    return _g13_relation_back(rid)


# ==== wave4: report drill-down filters survive pagination and are shown ========================
_DRILL_KEYS = ('initiated_by', 'resolved_by', 'requested_by', 'decided_by',
               'list_source', 'result', 'min_score', 'date_from', 'date_to')
_DRILL_USER_KEYS = {'initiated_by': 'Run by', 'resolved_by': 'Resolved by',
                    'requested_by': 'Proposed by', 'decided_by': 'Decided by'}
_DRILL_LABELS = {'list_source': 'List', 'result': 'Result', 'min_score': 'Minimum score',
                 'date_from': 'From', 'date_to': 'To'}


@screening_bp.context_processor
def _drill_context():
    def drill_args(*exclude):
        try:
            return {k: request.args.get(k) for k in _DRILL_KEYS
                    if k not in exclude and request.args.get(k)}
        except Exception:
            return {}

    def drill_labels():
        out = []
        for k, v in drill_args().items():
            label = _DRILL_USER_KEYS.get(k) or _DRILL_LABELS.get(k) or k
            if k in _DRILL_USER_KEYS:
                try:
                    u = query_db("SELECT TRIM(COALESCE(first_name,'') || ' ' || COALESCE(last_name,'')) AS n "
                                 "FROM users WHERE id = %s", (int(v),), one=True)
                    v = (u or {}).get('n') or v
                except Exception:
                    pass
            out.append((gettext(label), v))
        return out
    return {'drill_args': drill_args, 'drill_labels': drill_labels}


@screening_bp.app_template_filter('http_only')
def _http_only(url):
    """A link from list / media data is rendered only when it is http(s); otherwise '#'."""
    u = str(url or '').strip()
    return u if u.lower().startswith(('http://', 'https://')) else '#'


# ==== P5-5 (p5-gold): monthly screening drift report ============================================
def _drift_conn_q(timeout_s=60):
    from screening import list_versions as LV
    conn = LV.connect()
    try:
        c0 = conn.cursor()
        c0.execute(f"SET statement_timeout = '{int(timeout_s)}s'")
        conn.commit()
    except Exception:
        conn.rollback()

    def q(sql, params):
        c = conn.cursor()
        c.execute(sql, params)
        rows = c.fetchall()
        conn.rollback()
        return rows
    return conn, q


def _drift_month(v):
    import re as _re
    v = (v or '').strip()[:7]
    return v if _re.match(r'^20\d\d-(0[1-9]|1[0-2])$', v) else None


@screening_bp.route('/reports/drift')
@login_required
@permission_required('screening', level='view')
def drift_report():
    """P5-5: the monthly drift report (lists, hits, false-positive rates, INCOMPLETE rate,
    Gold Set and end-to-end quality), month against month. MLRO / admin only."""
    from screening import drift as D
    if not _rep_team_view():
        flash(gettext('Only the MLRO can see the drift report.'), 'warning')
        return redirect(url_for('screening.team_report'))
    months = query_db("""SELECT to_char(month, 'YYYY-MM') AS month, jsonb_array_length(alerts) AS alerts,
                                created_at, created_by FROM screening_drift_reports ORDER BY month DESC LIMIT 36""") or []
    month = _drift_month(request.args.get('month')) or (months[0]['month'] if months else None)
    metrics, alerts, prev = None, [], None
    if month:
        conn, _q = _drift_conn_q()
        try:
            metrics, alerts = D.load(conn, month)
            prev, _ = D.load(conn, D.month_before(month))
        finally:
            conn.close()
    from screening import list_display as _LD
    if not _LD.can_see_sources():                  # per-list figures under our list names
        names = set((metrics or {}).get('lists') or {}) | set((metrics or {}).get('hits_by_list') or {})
        alerts = _LD.public_alerts(alerts, names)
        if metrics:
            metrics = dict(metrics, lists=_LD.regroup_counts(metrics.get('lists')),
                           hits_by_list=_LD.regroup_counts(metrics.get('hits_by_list')))
        if prev:
            prev = dict(prev, lists=_LD.regroup_counts(prev.get('lists')),
                        hits_by_list=_LD.regroup_counts(prev.get('hits_by_list')))
    if metrics and request.args.get('export') == 'excel':
        data = D.workbook(month, metrics, alerts or [], tr=gettext)
        _audit('Screening drift report exported', None, f'month {month}; {len(alerts or [])} alert(s)')
        return send_file(io.BytesIO(data), mimetype=_XLSX, as_attachment=True,
                         download_name=f'screening_drift_{month}.xlsx')
    return render_template('screening/drift_report.html', months=months, month=month, m=metrics,
                           alerts=alerts or [], prev=prev or {}, default_month=D.previous_month())


@screening_bp.route('/reports/drift/run', methods=['POST'])
@login_required
@permission_required('screening', level='view')
def drift_report_run():
    """Build (or rebuild) one month's drift report now. MLRO / admin only, audited."""
    from screening import drift as D
    if not _rep_team_view():
        flash(gettext('Only the MLRO can see the drift report.'), 'warning')
        return redirect(url_for('screening.team_report'))
    month = _drift_month(request.form.get('month')) or D.previous_month()
    if _DRIFT_RUNNING.get(month):
        flash(gettext('The drift report for %(m)s is already being built; refresh in a minute.', m=month), 'info')
        return redirect(url_for('screening.drift_report', month=month))
    who = current_user.get_full_name()
    _DRIFT_RUNNING[month] = True

    def _build():
        # in the background: the queries (a count over the 2.3M list records among them) must
        # not hold a web worker; each statement is capped at 60 s
        try:
            conn, q = _drift_conn_q()
            try:
                D.run(conn, q, month, created_by=who)
            finally:
                conn.close()
        except Exception as e:
            logger.error('drift report %s failed: %s', month, e)
        finally:
            _DRIFT_RUNNING.pop(month, None)
    import threading as _th
    _th.Thread(target=_build, daemon=True).start()
    _audit('Screening drift report build started', None, f'month {month}')
    flash(gettext('The drift report for %(m)s is being built; refresh this page in a minute.', m=month), 'success')
    return redirect(url_for('screening.drift_report', month=month))


_DRIFT_RUNNING = {}   # month -> True while a build-now runs in this worker
# ==== end P5-5 ==================================================================================

# Local negative-lists workbook import (superadmin page): routes live in screening/local_lists/routes.py
from screening.local_lists import routes as _local_lists_routes  # noqa: E402,F401
