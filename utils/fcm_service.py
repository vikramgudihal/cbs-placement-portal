"""Secure Firebase Cloud Messaging (FCM HTTP v1) push notification service.

Uses lightweight google-auth + requests (Vercel serverless safe, zero firebase-admin bloat).
Enforces strict server-derived department (MBA/MCA) and role (Super Admin / Admin / Faculty)
token ownership, input bounds, dead-token pruning, and same-origin click links.
"""

from concurrent.futures import ThreadPoolExecutor, as_completed
import datetime
import json
import os
import re
import threading

from bson.objectid import ObjectId
import requests
from google.auth.transport.requests import Request as GoogleAuthRequest
from google.oauth2 import service_account

from utils.branch_helpers import SUPPORTED_BRANCHES, normalize_branch_code, parse_target_branches


FCM_SCOPE = 'https://www.googleapis.com/auth/firebase.messaging'
_TOKEN_REGEX = re.compile(r'^[A-Za-z0-9:_\-]{20,512}$')
_MAX_TOKENS_PER_USER = 10

_token_lock = threading.Lock()
_cached_credentials = None
_cached_project_id = None
_cached_sa_fingerprint = None


def get_fcm_web_config():
    """Return safe public Firebase Web SDK configuration only when fully configured."""
    api_key = (os.environ.get('FIREBASE_API_KEY') or '').strip()
    project_id = (os.environ.get('FIREBASE_PROJECT_ID') or '').strip()
    sender_id = (os.environ.get('FIREBASE_MESSAGING_SENDER_ID') or '').strip()
    app_id = (os.environ.get('FIREBASE_APP_ID') or '').strip()
    vapid_key = (os.environ.get('FIREBASE_VAPID_KEY') or '').strip()
    auth_domain = (os.environ.get('FIREBASE_AUTH_DOMAIN') or (f'{project_id}.firebaseapp.com' if project_id else '')).strip()
    storage_bucket = (os.environ.get('FIREBASE_STORAGE_BUCKET') or (f'{project_id}.firebasestorage.app' if project_id else '')).strip()

    if not all([api_key, project_id, sender_id, app_id, vapid_key]):
        return {}

    return {
        'apiKey': api_key,
        'authDomain': auth_domain,
        'projectId': project_id,
        'storageBucket': storage_bucket,
        'messagingSenderId': sender_id,
        'appId': app_id,
        'vapidKey': vapid_key,
    }


def _load_service_account_info():
    """Load Firebase service account dictionary from env JSON/file or split env variables."""
    raw_sa = (os.environ.get('FIREBASE_SERVICE_ACCOUNT_JSON') or '').strip()
    if raw_sa:
        if raw_sa.startswith('{'):
            info = json.loads(raw_sa)
            if isinstance(info, dict) and info.get('private_key'):
                info['private_key'] = info['private_key'].replace('\\n', '\n')
            return info
        if os.path.isfile(raw_sa):
            with open(raw_sa, encoding='utf-8') as fh:
                return json.load(fh)

    client_email = (os.environ.get('FIREBASE_CLIENT_EMAIL') or '').strip()
    private_key = (os.environ.get('FIREBASE_PRIVATE_KEY') or '').strip()
    project_id = (os.environ.get('FIREBASE_PROJECT_ID') or '').strip()
    if client_email and private_key and project_id:
        return {
            'type': 'service_account',
            'project_id': project_id,
            'client_email': client_email,
            'private_key': private_key.replace('\\n', '\n'),
            'token_uri': 'https://oauth2.googleapis.com/token',
        }
    return None


def is_fcm_server_configured():
    """Return True if server-side FCM HTTP v1 credentials are available."""
    try:
        info = _load_service_account_info()
        return bool(info and info.get('project_id') and info.get('client_email') and info.get('private_key'))
    except Exception:
        return False


def is_fcm_client_configured():
    """Return True if browser Firebase Web SDK keys + VAPID key are available."""
    return bool(get_fcm_web_config())


def _get_fcm_auth_header():
    """Return (bearer_token, project_id) using cached Google OAuth2 credentials."""
    global _cached_credentials, _cached_project_id, _cached_sa_fingerprint

    info = _load_service_account_info()
    if not info:
        return None, None

    fingerprint = f"{info.get('project_id')}|{info.get('client_email')}|{len(info.get('private_key') or '')}"
    with _token_lock:
        if _cached_credentials is None or _cached_sa_fingerprint != fingerprint:
            _cached_credentials = service_account.Credentials.from_service_account_info(
                info, scopes=[FCM_SCOPE]
            )
            _cached_project_id = (info.get('project_id') or os.environ.get('FIREBASE_PROJECT_ID') or '').strip()
            _cached_sa_fingerprint = fingerprint

        if not _cached_credentials.valid or not _cached_credentials.token:
            _cached_credentials.refresh(GoogleAuthRequest())

        return _cached_credentials.token, _cached_project_id


def is_valid_fcm_token(token):
    """Validate structural format and bounds of a device FCM registration token."""
    return isinstance(token, str) and bool(_TOKEN_REGEX.match(token.strip()))


def sanitize_internal_link(link, default='/notifications'):
    """Restrict push click target links strictly to same-origin relative portal paths."""
    if not isinstance(link, str):
        return default
    clean = link.strip()
    if not clean or not clean.startswith('/') or clean.startswith('//') or '\\' in clean:
        return default
    if any(ch in clean for ch in ('\r', '\n', '\x00')):
        return default
    return clean[:256]


def resolve_authoritative_user_scope(db, user_id):
    """Derive trusted role, admin_level, and MBA/MCA department directly from MongoDB."""
    try:
        uid = user_id if isinstance(user_id, ObjectId) else ObjectId(str(user_id))
    except Exception:
        return None

    user_doc = db.users.find_one(
        {'_id': uid},
        {'role': 1, 'admin_level': 1, 'branch': 1, 'is_approved': 1, 'is_guest': 1, 'status': 1}
    )
    if not user_doc or user_doc.get('is_guest'):
        return None

    status = str(user_doc.get('status') or '').strip().lower()
    if status in ('blocked', 'suspended', 'rejected'):
        return None

    role = (user_doc.get('role') or '').strip().lower()
    admin_level = (user_doc.get('admin_level') or '').strip().lower()

    if role == 'admin':
        # Never allow unapproved admin/faculty accounts to register for internal alerts
        if admin_level != 'super_admin' and user_doc.get('is_approved') is False:
            return None
        return {
            'user_id': uid,
            'role': 'admin',
            'admin_level': admin_level or 'admin',
            'branch': 'ALL',
        }

    if role == 'student':
        if user_doc.get('is_approved') is False:
            return None
        st_doc = db.students.find_one(
            {'user_id': uid},
            {'branch': 1, 'academic': 1, 'is_guest': 1, 'is_active': 1}
        )
        if st_doc and st_doc.get('is_guest'):
            return None

        branch = ''
        if st_doc:
            acad = st_doc.get('academic') if isinstance(st_doc.get('academic'), dict) else {}
            pg = acad.get('pg') if isinstance(acad.get('pg'), dict) else {}
            branch = normalize_branch_code(st_doc.get('branch'), pg_degree=pg.get('degree'), pg_branch=pg.get('branch'))
        if not branch:
            branch = normalize_branch_code(user_doc.get('branch'))

        return {
            'user_id': uid,
            'role': 'student',
            'admin_level': '',
            'branch': branch if branch in SUPPORTED_BRANCHES else '',
        }

    return None


def register_fcm_token(db, user_id, token, user_agent=''):
    """Validate and bind an FCM token strictly to the server-authenticated user scope."""
    if not is_valid_fcm_token(token):
        return False, 'Invalid FCM device token format.', None

    scope = resolve_authoritative_user_scope(db, user_id)
    if not scope:
        return False, 'Account not eligible for push notification registration.', None

    clean_token = token.strip()
    now = datetime.datetime.now()
    db.fcm_tokens.update_one(
        {'token': clean_token},
        {
            '$set': {
                'token': clean_token,
                'user_id': scope['user_id'],
                'role': scope['role'],
                'admin_level': scope['admin_level'],
                'branch': scope['branch'],
                'user_agent': (user_agent or '')[:180],
                'updated_at': now,
                'last_seen_at': now,
            },
            '$setOnInsert': {'created_at': now},
        },
        upsert=True,
    )

    # Prune excess old tokens per user to prevent token-stuffing bloat
    user_tokens = list(
        db.fcm_tokens.find({'user_id': scope['user_id']}, {'_id': 1})
        .sort('updated_at', -1)
    )
    if len(user_tokens) > _MAX_TOKENS_PER_USER:
        stale_ids = [t['_id'] for t in user_tokens[_MAX_TOKENS_PER_USER:]]
        if stale_ids:
            db.fcm_tokens.delete_many({'_id': {'$in': stale_ids}})

    return True, 'Device registered for push notifications.', scope


def unregister_fcm_token(db, user_id, token=None):
    """Remove token(s) owned strictly by user_id (safe on shared-device logout)."""
    try:
        uid = user_id if isinstance(user_id, ObjectId) else ObjectId(str(user_id))
    except Exception:
        return 0

    query = {'user_id': uid}
    if token:
        if not is_valid_fcm_token(token):
            return 0
        query['token'] = token.strip()
    res = db.fcm_tokens.delete_many(query)
    return res.deleted_count


def _resolve_https_fcm_link(relative_path):
    """Build an HTTPS URL for FCM webpush.fcm_options.link, or None if no HTTPS host is known.

    FCM HTTP v1 strictly requires HTTPS URLs in webpush.fcm_options.link and rejects
    relative '/...' paths with HTTP 400 INVALID_ARGUMENT. Relative path is always kept
    in data.url for sw.js notificationclick handling.
    """
    safe_path = sanitize_internal_link(relative_path)
    raw_origin = (
        os.environ.get('PUBLIC_ORIGIN')
        or os.environ.get('VERCEL_PROJECT_PRODUCTION_URL')
        or os.environ.get('VERCEL_URL')
        or ''
    ).strip().rstrip('/')
    if not raw_origin:
        return None
    if '://' not in raw_origin:
        if raw_origin.startswith(('localhost', '127.0.0.1')):
            return None
        raw_origin = f'https://{raw_origin}'
    if not raw_origin.lower().startswith('https://'):
        return None
    return f'{raw_origin}{safe_path}'


def _send_single_token_v1(http_sess, endpoint, access_token, token, title, body, link, notif_type, tag):
    """Send a single FCM HTTP v1 webpush/data notification message."""
    webpush_block = {
        'headers': {
            'Urgency': 'high',
            'TTL': '86400',
        },
        'notification': {
            'title': title[:120],
            'body': body[:320],
            'icon': '/static/images/cbs_official_seal.png',
            'badge': '/static/images/logo-192.png',
            'tag': tag[:64],
        },
    }
    https_link = _resolve_https_fcm_link(link)
    if https_link:
        webpush_block['fcm_options'] = {'link': https_link}

    payload = {
        'message': {
            'token': token,
            'notification': {
                'title': title[:120],
                'body': body[:320],
            },
            'data': {
                'title': title[:120],
                'body': body[:320],
                'url': link,
                'type': notif_type[:48],
                'icon': '/static/images/cbs_official_seal.png',
                'badge': '/static/images/logo-192.png',
            },
            'webpush': webpush_block,
        }
    }

    resp = http_sess.post(
        endpoint,
        headers={
            'Authorization': f'Bearer {access_token}',
            'Content-Type': 'application/json; charset=UTF-8',
        },
        json=payload,
        timeout=4.5,
    )
    if 200 <= resp.status_code < 300:
        return True, False

    err_txt = (resp.text or '').upper()
    is_dead_token = (
        resp.status_code == 404
        or 'UNREGISTERED' in err_txt
        or 'REGISTRATION_TOKEN_NOT_REGISTERED' in err_txt
        or ('INVALID_ARGUMENT' in err_txt and 'REGISTRATION TOKEN' in err_txt)
    )
    return False, is_dead_token


def dispatch_fcm_tokens(db, tokens, title, body, link='/notifications', notif_type='general', tag='cbs-3icell', is_testing=False, app_logger=None):
    """Dispatch FCM HTTP v1 notifications concurrently and auto-prune dead tokens."""
    clean_tokens = []
    seen = set()
    for t in (tokens or []):
        if is_valid_fcm_token(t) and t not in seen:
            seen.add(t)
            clean_tokens.append(t)

    summary = {
        'configured': is_fcm_server_configured(),
        'targeted_tokens': len(clean_tokens),
        'sent': 0,
        'failed': 0,
        'pruned': 0,
    }
    if not clean_tokens or is_testing or not summary['configured']:
        return summary

    safe_link = sanitize_internal_link(link)
    safe_title = (title or 'CBS 3i-cell Update').strip()[:120]
    safe_body = (body or 'Open the CBS 3i-cell portal to view details.').strip()[:320]

    try:
        access_token, project_id = _get_fcm_auth_header()
        if not access_token or not project_id:
            return summary
    except Exception as exc:
        if app_logger:
            app_logger.warning(f"FCM auth error: {exc}")
        return summary

    endpoint = f'https://fcm.googleapis.com/v1/projects/{project_id}/messages:send'
    dead_tokens = []

    with requests.Session() as http_sess:
        workers = min(12, max(1, len(clean_tokens)))
        with ThreadPoolExecutor(max_workers=workers) as pool:
            futs = {
                pool.submit(
                    _send_single_token_v1,
                    http_sess, endpoint, access_token, tok,
                    safe_title, safe_body, safe_link, notif_type, tag
                ): tok
                for tok in clean_tokens
            }
            for fut in as_completed(futs):
                tok = futs[fut]
                try:
                    ok, is_dead = fut.result()
                    if ok:
                        summary['sent'] += 1
                    else:
                        summary['failed'] += 1
                        if is_dead:
                            dead_tokens.append(tok)
                except Exception:
                    summary['failed'] += 1

    if dead_tokens:
        try:
            del_res = db.fcm_tokens.delete_many({'token': {'$in': dead_tokens}})
            summary['pruned'] = del_res.deleted_count
        except Exception:
            pass

    return summary


def send_fcm_to_users(db, user_ids, title, body, link='/notifications', notif_type='general', tag='cbs-3icell-direct', is_testing=False, app_logger=None):
    """Send FCM push notifications strictly to explicit user ObjectIds."""
    if not user_ids:
        return {'configured': is_fcm_server_configured(), 'targeted_tokens': 0, 'sent': 0, 'failed': 0, 'pruned': 0}

    oids = []
    for uid in user_ids:
        try:
            oids.append(uid if isinstance(uid, ObjectId) else ObjectId(str(uid)))
        except Exception:
            continue
    if not oids:
        return {'configured': is_fcm_server_configured(), 'targeted_tokens': 0, 'sent': 0, 'failed': 0, 'pruned': 0}

    rows = list(db.fcm_tokens.find({'user_id': {'$in': oids}}, {'token': 1}))
    return dispatch_fcm_tokens(
        db, [r['token'] for r in rows if r.get('token')],
        title=title, body=body, link=link, notif_type=notif_type, tag=tag,
        is_testing=is_testing, app_logger=app_logger
    )


def send_fcm_by_audience(
    db,
    title,
    body,
    link='/',
    target_branches=None,
    notify_students=True,
    notify_staff=True,
    staff_levels=None,
    notif_type='general',
    tag='cbs-3icell-broadcast',
    is_testing=False,
    app_logger=None,
):
    """Send department-isolated student FCM push and/or staff push (Super Admin, Admin, Faculty)."""
    or_clauses = []

    if notify_students:
        branches = [b for b in parse_target_branches(target_branches) if b in SUPPORTED_BRANCHES]
        if branches:
            or_clauses.append({'role': 'student', 'branch': {'$in': branches}})

    if notify_staff:
        staff_clause = {'role': 'admin'}
        if staff_levels:
            staff_clause['admin_level'] = {'$in': list(staff_levels)}
        or_clauses.append(staff_clause)

    if not or_clauses:
        return {'configured': is_fcm_server_configured(), 'targeted_tokens': 0, 'sent': 0, 'failed': 0, 'pruned': 0}

    query = {'$or': or_clauses} if len(or_clauses) > 1 else or_clauses[0]
    rows = list(db.fcm_tokens.find(query, {'token': 1}))
    return dispatch_fcm_tokens(
        db, [r['token'] for r in rows if r.get('token')],
        title=title, body=body, link=link, notif_type=notif_type, tag=tag,
        is_testing=is_testing, app_logger=app_logger
    )
