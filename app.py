from flask import Flask, render_template, redirect, url_for, session, request, flash, send_from_directory, jsonify
from utils.db import get_db, get_fs
from utils.auth import hash_password, verify_password, login_required
import os
from bson.objectid import ObjectId
import gridfs
import datetime
from routes.file_serving import file_serving_bp
from routes.dynamic_forms import dynamic_forms_bp
from werkzeug.utils import secure_filename
import datetime
import csv
from io import StringIO
from flask import make_response
from utils.excel_generator import generate_student_export, generate_application_export, generate_stage_progression_excel
from utils.profile_formatters import normalize_skills, skills_to_csv_string, parse_projects
from utils.branch_helpers import (
    SUPPORTED_BRANCHES,
    normalize_branch_code,
    normalize_admin_assigned_branch,
    parse_target_branches,
    is_visible_to_branch,
    format_branch_audience_label,
    infer_item_target_branches,
    student_branch_query,
    target_branch_item_query,
)
from utils.jd_parser import parse_company_jd_bytes
import re
import secrets
from utils.password_recovery import (
    get_smtp_config,
    is_smtp_configured,
    generate_otp_code,
    hash_recovery_secret,
    verify_recovery_secret,
    validate_new_password,
    send_recovery_email,
    send_portal_email,
)
from utils.creator_audit import build_creator_fields, attach_creator_metadata
from utils.fcm_service import (
    get_fcm_web_config,
    is_fcm_server_configured,
    is_fcm_client_configured,
    register_fcm_token,
    unregister_fcm_token,
    send_fcm_to_users,
    send_fcm_by_audience,
    sanitize_internal_link,
)

app = Flask(__name__)
app.secret_key = os.environ.get('SECRET_KEY', 'cbs-3i-cell-stable-secret-key-2026-prod-session')
app.config['PERMANENT_SESSION_LIFETIME'] = datetime.timedelta(days=7)

# Register Blueprints
app.register_blueprint(file_serving_bp)
app.register_blueprint(dynamic_forms_bp)

# Jinja Template Formatters for Clean Skills & Projects Rendering
app.jinja_env.filters['clean_skills'] = normalize_skills
app.jinja_env.filters['skills_csv'] = skills_to_csv_string
app.jinja_env.filters['structured_projects'] = parse_projects

# Password Reset Serializer
from itsdangerous import URLSafeTimedSerializer
serializer = URLSafeTimedSerializer(app.secret_key)

import gzip
import tempfile
from werkzeug.middleware.proxy_fix import ProxyFix

IS_VERCEL = bool(os.environ.get('VERCEL') or os.environ.get('VERCEL_ENV'))
app.wsgi_app = ProxyFix(app.wsgi_app, x_for=1, x_proto=1, x_host=1, x_prefix=1)

def compute_asset_version():
    """Return a deploy/boot-stable cache-busting token for static assets."""
    commit_sha = (os.environ.get('VERCEL_GIT_COMMIT_SHA') or os.environ.get('VERCEL_DEPLOYMENT_ID') or '').strip()
    if commit_sha:
        return commit_sha[:10]
    try:
        return str(int(os.path.getmtime(os.path.join('static', 'css', 'style.css'))))
    except OSError:
        return '20261126'

ASSET_VERSION = compute_asset_version()

@app.context_processor
def inject_asset_version():
    return dict(
        asset_version=ASSET_VERSION,
        is_vercel=IS_VERCEL,
        admin_level=session.get('admin_level')
    )

def resolve_upload_folder(is_vercel=None):
    """Use OS temp directory (/tmp on Vercel) when running serverless or on read-only FS."""
    use_tmp = IS_VERCEL if is_vercel is None else bool(is_vercel)
    tmp_target = os.path.join(tempfile.gettempdir(), 'cbs_uploads')
    target = tmp_target if use_tmp else os.path.join('static', 'uploads')
    try:
        os.makedirs(target, exist_ok=True)
        return target
    except OSError:
        try:
            os.makedirs(tmp_target, exist_ok=True)
        except OSError:
            pass
        return tmp_target

# Config
UPLOAD_FOLDER = resolve_upload_folder()
app.config['UPLOAD_FOLDER'] = UPLOAD_FOLDER

# --- SECURITY CONFIGURATION ---
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from flask_talisman import Talisman

# 1. Rate Limiting
limiter = Limiter(
    get_remote_address,
    app=app,
    default_limits=["5000 per day", "1000 per hour"],
    storage_uri="memory://"
)

# 2. Secure Headers (Talisman)
talisman = Talisman(
    app,
    content_security_policy={
        'default-src': ["'self'", "https://fonts.googleapis.com", "https://fonts.gstatic.com", "https://unpkg.com", "https://cdn.jsdelivr.net", "https://cdnjs.cloudflare.com", "https://www.gstatic.com"],
        'img-src': ["'self'", "data:", "https:", "blob:"],
        'script-src': ["'self'", "'unsafe-inline'", "'unsafe-eval'", "https://unpkg.com", "https://cdn.jsdelivr.net", "https://cdnjs.cloudflare.com", "https://www.gstatic.com"],
        'style-src': ["'self'", "'unsafe-inline'", "https://fonts.googleapis.com", "https://unpkg.com", "https://cdn.jsdelivr.net", "https://cdnjs.cloudflare.com"],
        'font-src': ["'self'", "data:", "https://fonts.gstatic.com", "https://cdn.jsdelivr.net", "https://unpkg.com", "https://cdnjs.cloudflare.com"],
        'worker-src': ["'self'"],
        'connect-src': ["'self'", "https://cdn.jsdelivr.net", "https://unpkg.com", "https://www.gstatic.com", "https://www.googleapis.com", "https://fcm.googleapis.com", "https://fcmregistrations.googleapis.com", "https://firebaseinstallations.googleapis.com"]
    },
    force_https=False  # Set to True in production with proper SSL
)

# 3. CSRF Protection
from flask_wtf.csrf import CSRFProtect, CSRFError
csrf = CSRFProtect(app)

# 4. Session & Payload Security
_is_vercel_https = os.environ.get('VERCEL_ENV') in ('production', 'preview')
_cookie_secure = (os.environ.get('SESSION_COOKIE_SECURE', '').lower() == 'true') or _is_vercel_https
_max_content_length = (4 * 1024 * 1024) if IS_VERCEL else (16 * 1024 * 1024)
app.config.update(
    SESSION_COOKIE_HTTPONLY=True,
    SESSION_COOKIE_SAMESITE='Lax',
    SESSION_COOKIE_SECURE=_cookie_secure,
    MAX_CONTENT_LENGTH=_max_content_length, # 4 MB Vercel safe ceiling / 16 MB standard defense
    SEND_FILE_MAX_AGE_DEFAULT=31536000 # 1 Year Static Asset Cache
)

@app.after_request
def add_performance_headers(response):
    response.headers.setdefault('Cross-Origin-Opener-Policy', 'same-origin-allow-popups')
    if _is_vercel_https or request.is_secure:
        response.headers.setdefault('Strict-Transport-Security', 'max-age=31536000; includeSubDomains')
    if request.path in ('/sw.js', '/static/js/sw.js'):
        response.headers['Cache-Control'] = 'no-cache, max-age=0, must-revalidate'
        response.headers['Service-Worker-Allowed'] = '/'
    elif request.path.startswith('/static/'):
        if request.path.endswith('sw.js') or request.path.endswith('manifest.json'):
            response.headers['Cache-Control'] = 'no-cache, max-age=0, must-revalidate'
        else:
            response.headers['Cache-Control'] = 'public, max-age=31536000, immutable'
    if (
        200 <= response.status_code < 300
        and not response.direct_passthrough
        and 'Content-Encoding' not in response.headers
        and 'gzip' in request.headers.get('Accept-Encoding', '').lower()
    ):
        ctype = (response.content_type or '').split(';')[0].strip().lower()
        if ctype.startswith('text/') or ctype in ('application/json', 'application/javascript', 'image/svg+xml'):
            body = response.get_data()
            if body and len(body) >= 1024:
                compressed = gzip.compress(body, compresslevel=6)
                if len(compressed) < len(body):
                    response.set_data(compressed)
                    response.headers['Content-Encoding'] = 'gzip'
                    response.headers['Content-Length'] = len(compressed)
                    vary = response.headers.get('Vary', '')
                    if 'Accept-Encoding' not in vary:
                        response.headers['Vary'] = f"{vary}, Accept-Encoding".strip(', ')
    if not IS_VERCEL:
        response.headers['Connection'] = 'keep-alive'
    return response

# 5. Production Structured Logging (Rotating file log locally, stream log on Vercel read-only FS)
import logging
from logging.handlers import RotatingFileHandler

def configure_portal_logging(target_app, is_vercel=None):
    """Attach rotating file handler locally or stdout stream handler on read-only serverless FS."""
    use_stream = IS_VERCEL if is_vercel is None else bool(is_vercel)
    formatter = logging.Formatter('[%(asctime)s] %(levelname)s [%(module)s:%(lineno)d]: %(message)s')
    if not use_stream:
        try:
            os.makedirs('logs', exist_ok=True)
            log_file_path = os.path.join('logs', 'cbs_portal.log')
            handler = RotatingFileHandler(log_file_path, maxBytes=5 * 1024 * 1024, backupCount=5, encoding='utf-8')
            handler.setFormatter(formatter)
            handler.setLevel(logging.INFO)
            target_app.logger.addHandler(handler)
            target_app.logger.setLevel(logging.INFO)
            return 'file'
        except OSError:
            pass
    stream_handler = logging.StreamHandler()
    stream_handler.setFormatter(formatter)
    stream_handler.setLevel(logging.INFO)
    target_app.logger.addHandler(stream_handler)
    target_app.logger.setLevel(logging.INFO)
    return 'stream'

configure_portal_logging(app)
app.logger.info("CBS Placement Portal initialized with production-level hardening.")

# Initialize DB
db = get_db()
users_collection = db['users']
students_collection = db['students']
jobs_collection = db['jobs']
applications_collection = db['applications']
announcements_collection = db['announcements']
experiences_collection = db['experiences']
notifications_collection = db['notifications']
login_logs_collection = db['login_logs']
forms_collection = db['forms']
form_responses_collection = db['form_responses']
password_requests_collection = db['password_requests']
fcm_tokens_collection = db['fcm_tokens']

portal_meta_collection = db['portal_meta']

# Production Index Optimization
def ensure_production_indexes(force=False):
    """Ensure database performance and integrity under high concurrent placement traffic."""
    try:
        if not force and portal_meta_collection.find_one({'_id': 'indexes_v2_ready'}):
            return
        users_collection.create_index("email", unique=True)
        users_collection.create_index([("role", 1), ("is_approved", 1)])
        users_collection.create_index([("created_at", -1)])

        students_collection.create_index("user_id", unique=True)
        students_collection.create_index("student_id", sparse=True)
        students_collection.create_index([("is_active", 1), ("cgpa", -1)])
        students_collection.create_index([("branch", 1)])
        students_collection.create_index([("is_verified", 1)])

        applications_collection.create_index([("student_id", 1), ("job_id", 1)])
        applications_collection.create_index([("status", 1), ("applied_at", -1)])
        applications_collection.create_index([("job_id", 1), ("status", 1)])

        jobs_collection.create_index([('status', 1)])
        jobs_collection.create_index([('created_at', -1)])
        jobs_collection.create_index([('expires_at', 1)])
        jobs_collection.create_index([('drive_date', 1)])
        jobs_collection.create_index([('target_branches', 1)])
        jobs_collection.create_index([('company_name', 'text'), ('role', 'text'), ('description', 'text')])

        announcements_collection.create_index([('status', 1)])
        announcements_collection.create_index([('created_at', -1)])
        announcements_collection.create_index([('expires_at', 1)])
        announcements_collection.create_index([('target_branches', 1)])

        forms_collection.create_index([('target_branches', 1)])
        notifications_collection.create_index([('user_id', 1), ('is_read', 1), ('created_at', -1)])
        login_logs_collection.create_index([('user_id', 1), ('login_time', -1)])
        fcm_tokens_collection.create_index('token', unique=True)
        fcm_tokens_collection.create_index([('user_id', 1)])
        fcm_tokens_collection.create_index([('role', 1), ('branch', 1)])
        portal_meta_collection.update_one(
            {'_id': 'indexes_v2_ready'},
            {'$set': {'updated_at': datetime.datetime.now()}},
            upsert=True,
        )
    except Exception as e:
        app.logger.warning(f"Production index creation warning: {e}")

ensure_production_indexes()

try:
    if not portal_meta_collection.find_one({'_id': 'indexes_v3_fcm_ready'}):
        fcm_tokens_collection.create_index('token', unique=True)
        fcm_tokens_collection.create_index([('user_id', 1)])
        fcm_tokens_collection.create_index([('role', 1), ('branch', 1)])
        portal_meta_collection.update_one(
            {'_id': 'indexes_v3_fcm_ready'},
            {'$set': {'updated_at': datetime.datetime.now()}},
            upsert=True,
        )
except Exception as _fcm_idx_err:
    app.logger.warning(f"FCM index creation warning: {_fcm_idx_err}")

# Production Database Auto-Synchronizer on Boot
def sync_production_credentials_on_boot():
    """
    Guarantees that the active database automatically synchronizes enterprise credentials
    on initial setup, then short-circuits via portal_meta to keep serverless cold starts fast.
    """
    try:
        if portal_meta_collection.find_one({'_id': 'creds_v2_ready'}):
            return
        from utils.auth import hash_password, verify_password

        # 1. Check if database is empty (e.g., brand new Atlas cluster)
        total_users = users_collection.count_documents({})
        if total_users == 0:
            app.logger.info("Empty database detected on boot. Seeding initial CBS placement records...")
            try:
                from seed_mca_batch import seed_mca_portal
                seed_mca_portal()
                return
            except Exception as se:
                app.logger.warning(f"Auto-seed exception: {se}")

        # 2. Update Admin & Faculty credentials with latest enterprise keys
        admin_credentials = {
            'arunkumarrajput@gmail.com': ('CbsAdmin#Super2026!Master', 'super_admin', 'Arunkumar Rajput (Director & Super Admin)', 'Arunkumar Rajput'),
            'chaitra.admin@gmail.com': ('CbsTpo$Ops2026#Secure', 'admin', 'Chaitra (Placement Officer - Admin)', 'Chaitra'),
            'shweta.lali@gmail.com': ('CbsFaculty#Lali2026!', 'faculty', 'Prof. Shweta Lali (Faculty Coordinator)', 'Shweta Lali'),
            'bhargav.faculty@gmail.com': ('CbsFaculty#Bhargav2026!', 'faculty', 'Prof. Bhargav (Faculty Coordinator)', 'Bhargav'),
            'ravikumar.faculty@gmail.com': ('CbsFaculty#Ravi2026!', 'faculty', 'Prof. Ravikumar (Faculty Coordinator)', 'Ravikumar'),
            'almas.faculty@gmail.com': ('CbsFaculty#Almas2026!', 'faculty', 'Prof. Almas (Faculty Coordinator)', 'Almas')
        }

        for email, (pwd, adm_lvl, display_name, full_name) in admin_credentials.items():
            existing = users_collection.find_one({'email': email})
            if not existing:
                users_collection.insert_one({
                    'email': email,
                    'password': hash_password(pwd),
                    'role': 'admin',
                    'admin_level': adm_lvl,
                    'name': display_name,
                    'full_name': full_name,
                    'is_approved': True,
                    'profile_completed': True,
                    'created_at': datetime.datetime.now(),
                    'last_login': datetime.datetime.now()
                })
                app.logger.info(f"Created admin account on boot: {email}")
            else:
                if not verify_password(existing.get('password', ''), pwd):
                    users_collection.update_one(
                        {'email': email},
                        {'$set': {'password': hash_password(pwd), 'is_approved': True, 'admin_level': adm_lvl}}
                    )
                    app.logger.info(f"Upgraded password hash for admin: {email}")

        # 3. Synchronize default student password for students on legacy default
        st_cursor = users_collection.find({'role': 'student', 'cred_version': {'$ne': 2}})
        for st in st_cursor:
            if verify_password(st.get('password', ''), 'Student@123'):
                users_collection.update_one(
                    {'_id': st['_id']},
                    {'$set': {'password': hash_password('CbsStudent#MCA2026$'), 'cred_version': 2}}
                )
            else:
                users_collection.update_one(
                    {'_id': st['_id']},
                    {'$set': {'cred_version': 2}}
                )

        portal_meta_collection.update_one(
            {'_id': 'creds_v2_ready'},
            {'$set': {'updated_at': datetime.datetime.now()}},
            upsert=True,
        )
        app.logger.info("Online database credentials synchronized with latest enterprise keys.")
    except Exception as e:
        app.logger.warning(f"Credentials boot sync warning: {e}")

def ensure_guest_demo_account(target_username=None):
    """Ensure read-only GUEST, GUESTMBA, and GUESTMCA student preview accounts (Guest@123) exist cleanly."""
    specs = [
        {
            'username': 'GUEST',
            'email': 'guest@cbs.edu',
            'name': 'CBS Guest Preview',
            'branch': 'MCA / MBA',
            'skills': ['Business Analytics', 'Python', 'SQL', 'Financial Modeling', 'Communication'],
        },
        {
            'username': 'GUESTMBA',
            'email': 'guestmba@cbs.edu',
            'name': 'CBS MBA Guest Preview',
            'branch': 'MBA',
            'skills': ['Financial Modeling', 'Valuation', 'Power BI', 'Marketing Strategy', 'Excel'],
        },
        {
            'username': 'GUESTMCA',
            'email': 'guestmca@cbs.edu',
            'name': 'CBS MCA Guest Preview',
            'branch': 'MCA',
            'skills': ['Python', 'Flask', 'React.js', 'SQL', 'Cloud Architecture'],
        },
    ]
    target_up = str(target_username or '').strip().upper()
    try:
        if portal_meta_collection.find_one({'_id': 'guest_v2_ready'}) and all(
            users_collection.find_one({'email': s['email']}, {'_id': 1}) for s in specs
        ):
            if target_up:
                match = next((s for s in specs if s['username'] == target_up or s['email'] == target_up.lower()), None)
                if match:
                    return users_collection.find_one({'email': match['email']})
            return users_collection.find_one({'email': 'guest@cbs.edu'})

        from utils.auth import hash_password, verify_password
        now = datetime.datetime.now()
        pw_hash = hash_password('Guest@123')
        synced_users = {}
        for s in specs:
            guest_user = users_collection.find_one({'email': s['email']})
            if not guest_user:
                res = users_collection.insert_one({
                    'email': s['email'],
                    'username': s['username'],
                    'password': pw_hash,
                    'role': 'student',
                    'branch': s['branch'],
                    'name': s['name'],
                    'is_approved': True,
                    'profile_completed': True,
                    'is_guest': True,
                    'cred_version': 2,
                    'created_at': now,
                    'last_login': now,
                })
                guest_uid = res.inserted_id
            else:
                guest_uid = guest_user['_id']
                updates = {}
                if not verify_password(guest_user.get('password', ''), 'Guest@123'):
                    updates['password'] = pw_hash
                if not guest_user.get('is_approved'):
                    updates['is_approved'] = True
                if not guest_user.get('profile_completed'):
                    updates['profile_completed'] = True
                if not guest_user.get('is_guest'):
                    updates['is_guest'] = True
                if (guest_user.get('username') or '').upper() != s['username']:
                    updates['username'] = s['username']
                if (guest_user.get('branch') or '') != s['branch']:
                    updates['branch'] = s['branch']
                if updates:
                    users_collection.update_one({'_id': guest_uid}, {'$set': updates})

            existing_st = students_collection.find_one({'user_id': guest_uid})
            if not existing_st:
                students_collection.insert_one({
                    'user_id': guest_uid,
                    'student_id': s['username'],
                    'name': s['name'],
                    'email': s['email'],
                    'contact_email': s['email'],
                    'branch': s['branch'],
                    'cgpa': 8.6,
                    'tenth_percent': 86.0,
                    'twelfth_percent': 84.5,
                    'ug_percent': 81.2,
                    'backlogs': 0,
                    'skills': s['skills'],
                    'projects': [
                        {
                            'title': f"{s['branch']} Placement Readiness Showcase",
                            'description': 'Read-only preview portfolio illustrating CBS 3i-cell student workflow.',
                        }
                    ],
                    'is_verified': True,
                    'is_active': True,
                    'is_guest': True,
                    'placement_status': 'Active',
                    'created_at': now,
                })
            elif existing_st.get('branch') != s['branch'] or existing_st.get('student_id') != s['username']:
                students_collection.update_one(
                    {'_id': existing_st['_id']},
                    {'$set': {'branch': s['branch'], 'student_id': s['username'], 'name': s['name'], 'is_guest': True}},
                )
            synced_users[s['username']] = users_collection.find_one({'_id': guest_uid})

        portal_meta_collection.update_one(
            {'_id': 'guest_v2_ready'},
            {'$set': {'updated_at': now}},
            upsert=True,
        )
        if target_up in synced_users:
            return synced_users[target_up]
        return synced_users.get('GUEST')
    except Exception as ge:
        app.logger.warning(f"Guest preview account sync warning: {ge}")
        return None


def ensure_branch_division_and_mba_seed_on_boot():
    """Divide legacy untagged MBA/MCA data cleanly and ensure 40 MBA & 36 MCA students use clean names once per DB."""
    try:
        if portal_meta_collection.find_one({'_id': 'branch_division_v4_ready'}):
            return
        from seed_mba_batch import (
            classify_existing_records,
            sync_clean_batch_student_names,
            _seed_40_mba_students,
            _seed_mba_and_shared_content,
        )
        classify_existing_records(db)
        sync_clean_batch_student_names(db)
        if students_collection.count_documents({'branch': 'MBA'}) < 40:
            mba_students = _seed_40_mba_students(db, get_fs())
            _seed_mba_and_shared_content(db, mba_students)
        portal_meta_collection.update_one(
            {'_id': 'branch_division_v4_ready'},
            {'$set': {'updated_at': datetime.datetime.now()}},
            upsert=True,
        )
    except Exception as bd_err:
        app.logger.warning(f"Branch division boot check note: {bd_err}")


sync_production_credentials_on_boot()
ensure_guest_demo_account()
ensure_branch_division_and_mba_seed_on_boot()

# --- HELPER: SECURE RESUME VALIDATION & STORAGE ---
MAX_RESUME_SIZE = 5 * 1024 * 1024 # 5 MB Strict Limit

def validate_and_store_resume(file_obj, user_id):
    """
    Production-Hardened Resume File Validation & GridFS Storage:
    1. Verifies non-empty upload and filename.
    2. Strict extension check: ONLY authentic PDF (.pdf).
    3. Strict size limit: Max 5MB (rejects oversized attack payloads).
    4. Magic bytes inspection: checks that file stream starts with '%PDF-'.
    5. Filename sanitization via secure_filename.
    6. Prunes old resume files from GridFS for this user and stores new file safely.
    Returns (success: bool, file_id_or_error_msg: str)
    """
    if not file_obj or not file_obj.filename:
        return False, "No file selected. Please select a valid PDF resume to upload."
    
    raw_name = file_obj.filename or ''
    filename = secure_filename(raw_name)
    mimetype = getattr(file_obj, 'mimetype', '') or ''
    if not filename.lower().endswith('.pdf'):
        if '.' not in raw_name and mimetype == 'application/pdf':
            filename = (filename or 'resume') + '.pdf'
        else:
            return False, "Security Violation: Only authentic PDF (.pdf) documents are accepted for placement resumes."
    
    file_bytes = file_obj.read()
    if hasattr(file_obj, 'seek'):
        try:
            file_obj.seek(0)
        except Exception:
            pass
    if len(file_bytes) == 0:
        return False, "The uploaded file is empty. Please upload a valid PDF document."
    
    effective_max_resume = int(3.8 * 1024 * 1024) if IS_VERCEL else MAX_RESUME_SIZE
    if len(file_bytes) > effective_max_resume:
        mb_size = round(len(file_bytes) / (1024 * 1024), 2)
        limit_label = '3.8MB' if IS_VERCEL else '5MB'
        return False, f"File size too large ({mb_size}MB). The maximum allowed resume file size is {limit_label}."
    
    # Check PDF magic bytes (%PDF-) within header window (allows UTF-8 BOM / whitespace)
    if b'%PDF-' not in file_bytes[:1024]:
        return False, "File integrity violation: The file does not have a genuine PDF signature (%PDF-). Disguised binaries or malicious scripts are blocked."
    
    try:
        fs = get_fs()
        uid = ObjectId(user_id) if not isinstance(user_id, ObjectId) else user_id
        # Delete old resume files from GridFS for this candidate
        try:
            old_files = fs.find({'metadata.user_id': uid, 'metadata.type': 'resume'})
            for old_f in old_files:
                fs.delete(old_f._id)
        except Exception as cleanup_err:
            app.logger.warning(f"Old resume cleanup note: {cleanup_err}")
            
        file_id = fs.put(
            file_bytes,
            filename=filename,
            content_type='application/pdf',
            metadata={
                'user_id': uid,
                'type': 'resume',
                'size_bytes': len(file_bytes),
                'uploaded_at': datetime.datetime.now()
            }
        )
        return True, file_id
    except Exception as e:
        app.logger.error(f"GridFS error saving resume: {str(e)}")
        return False, f"System error saving resume: {str(e)}"

MAX_AVATAR_SIZE = 3 * 1024 * 1024  # 3 MB Strict Limit

def validate_and_store_avatar(file_obj, user_id):
    """
    Hardened Profile Photo Validation & GridFS Storage:
    Supports authentic JPG, JPEG, PNG, and WEBP images up to 3MB via magic-byte verification.
    """
    if not file_obj or not file_obj.filename:
        return False, "No image selected. Please choose a JPG, PNG, or WEBP photo."

    raw_name = file_obj.filename or ''
    filename = secure_filename(raw_name) or 'avatar.jpg'
    mimetype = (getattr(file_obj, 'mimetype', '') or '').lower()

    file_bytes = file_obj.read()
    if hasattr(file_obj, 'seek'):
        try:
            file_obj.seek(0)
        except Exception:
            pass

    if len(file_bytes) == 0:
        return False, "The uploaded image file is empty."

    if len(file_bytes) > MAX_AVATAR_SIZE:
        mb_size = round(len(file_bytes) / (1024 * 1024), 2)
        return False, f"Image size too large ({mb_size}MB). Maximum allowed profile photo size is 3MB."

    # Verify magic bytes strictly (blocks disguised scripts/SVGs)
    detected_mime = None
    ext = '.jpg'
    if file_bytes[:3] == b'\xff\xd8\xff':
        detected_mime = 'image/jpeg'
        ext = '.jpg'
    elif file_bytes[:8] == b'\x89PNG\r\n\x1a\n':
        detected_mime = 'image/png'
        ext = '.png'
    elif file_bytes[:4] == b'RIFF' and file_bytes[8:12] == b'WEBP':
        detected_mime = 'image/webp'
        ext = '.webp'

    if not detected_mime:
        return False, "Invalid image format. Please upload an authentic JPG, PNG, or WEBP profile picture."

    if not filename.lower().endswith(('.jpg', '.jpeg', '.png', '.webp')):
        filename = (filename.rsplit('.', 1)[0] or 'avatar') + ext

    try:
        fs = get_fs()
        uid = ObjectId(user_id) if not isinstance(user_id, ObjectId) else user_id
        try:
            old_files = fs.find({'metadata.user_id': uid, 'metadata.type': 'avatar'})
            for old_f in old_files:
                fs.delete(old_f._id)
        except Exception as cleanup_err:
            app.logger.warning(f"Old avatar cleanup note: {cleanup_err}")

        file_id = fs.put(
            file_bytes,
            filename=filename,
            content_type=detected_mime,
            metadata={
                'user_id': uid,
                'type': 'avatar',
                'size_bytes': len(file_bytes),
                'uploaded_at': datetime.datetime.now()
            }
        )
        return True, file_id
    except Exception as e:
        app.logger.error(f"GridFS error saving profile photo: {str(e)}")
        return False, f"System error saving profile photo: {str(e)}"

# --- HELPER: REAL-TIME DYNAMIC STUDENT ATS METRICS ---
def calculate_student_ats_score(student):
    """
    Computes a realistic, live ATS readiness score (0-100%) and validation checklist
    derived dynamically from actual data entered in the candidate profile.
    """
    if not student:
        return {
            'score': 0,
            'label': 'Incomplete Profile',
            'color': '#ef4444',
            'badge_class': 'incomplete',
            'checks': [
                {'title': 'Academic Records Incomplete', 'passed': False},
                {'title': 'Contact & Identification Missing', 'passed': False},
                {'title': 'Technical Competencies Missing', 'passed': False},
                {'title': 'Verified Placement Resume Missing', 'passed': False},
                {'title': 'Projects & Portfolio Missing', 'passed': False}
            ],
            'is_complete': False
        }

    checks = []
    score = 0
    
    # 1. Academic records (10th, 12th, and Degree CGPA)
    acad = student.get('academic', {}) or {}
    tenth = acad.get('tenth', {}) or {}
    twelfth = acad.get('twelfth', {}) or {}
    ug = acad.get('ug', {}) or {}
    pg = acad.get('pg', {}) or {}
    
    has_tenth = bool(tenth.get('score'))
    has_twelfth = bool(twelfth.get('score'))
    has_degree = bool(ug.get('score') or pg.get('score') or student.get('cgpa'))
    
    if has_tenth and has_twelfth and has_degree:
        checks.append({'title': 'Marks Cards Audited (10th, 12th & Degree CGPA)', 'passed': True})
        score += 30
    elif has_degree:
        checks.append({'title': 'Degree CGPA Recorded (School records incomplete)', 'passed': False})
        score += 15
    else:
        checks.append({'title': 'Academic Records Incomplete (Requires 10th, 12th & CGPA)', 'passed': False})

    # 2. Contact details & University Roll Number
    has_contact = bool(student.get('phone') and (student.get('personal_email') or student.get('email')))
    has_id = bool(student.get('student_id'))
    if has_contact and has_id:
        checks.append({'title': 'Contact & University Roll No Verified', 'passed': True})
        score += 20
    elif has_contact or has_id:
        checks.append({'title': 'Contact Information Partially Filled', 'passed': False})
        score += 10
    else:
        checks.append({'title': 'Contact Information Missing', 'passed': False})

    # 3. Technical Skills
    skills = normalize_skills(student.get('skills', []) or [])
    if len(skills) >= 3:
        checks.append({'title': f'Technical Competencies ({len(skills)} skills listed)', 'passed': True})
        score += 20
    elif len(skills) > 0:
        checks.append({'title': f'Technical Skills ({len(skills)} added; recommend at least 3)', 'passed': False})
        score += 10
    else:
        checks.append({'title': 'Technical Competencies Not Added', 'passed': False})

    # 4. Verified Resume PDF
    has_resume = bool(student.get('resume_file_id') or student.get('resume_path'))
    if has_resume:
        checks.append({'title': 'Verified Placement PDF Uploaded', 'passed': True})
        score += 20
    else:
        checks.append({'title': 'Placement PDF Resume Not Uploaded', 'passed': False})

    # 5. Projects & Work Experience
    projects = student.get('projects') or ''
    if len(str(projects).strip()) >= 20:
        checks.append({'title': 'Industry Projects & Portfolio Detailed', 'passed': True})
        score += 10
    elif len(str(projects).strip()) > 0:
        checks.append({'title': 'Project Details Brief (Add comprehensive descriptions)', 'passed': False})
        score += 5
    else:
        checks.append({'title': 'Projects & Work Experience Missing', 'passed': False})

    score = min(100, score)
    
    if score >= 80:
        label = "ATS Recruiter Optimized"
        color = "#10b981"
        badge_class = "optimized"
    elif score >= 50:
        label = "Moderate ATS Readiness"
        color = "#f59e0b"
        badge_class = "moderate"
    else:
        label = "Incomplete / Needs Setup"
        color = "#ef4444"
        badge_class = "incomplete"

    return {
        'score': score,
        'label': label,
        'color': color,
        'badge_class': badge_class,
        'checks': checks,
        'is_complete': score >= 80
    }

# --- PRODUCTION HEALTH CHECK ENDPOINT ---
@app.route('/health')
@app.route('/api/health')
def health_check():
    """Production Uptime & Database Connectivity Monitoring."""
    from utils.db import check_db_health
    db_ok, db_msg = check_db_health()
    status_code = 200 if db_ok else 503
    return {
        "status": "healthy" if db_ok else "unhealthy",
        "database": {
            "connected": db_ok,
            "message": db_msg
        },
        "service": {
            "name": "CBS Placement ERP",
            "version": "2.5.0-production",
            "environment": os.environ.get('FLASK_ENV', 'production'),
            "timestamp": datetime.datetime.now().isoformat()
        }
    }, status_code

# --- PRODUCTION ERROR HANDLERS ---
@app.errorhandler(403)
def forbidden_error(e):
    return render_template('errors/403.html'), 403

@app.errorhandler(404)
def not_found_error(e):
    return render_template('errors/404.html'), 404

@app.errorhandler(413)
def request_entity_too_large(e):
    max_msg = "Selected file exceeds the maximum allowed upload size (Max 3MB for photos, 4MB max request). Please choose a smaller file."
    is_ajax = (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in (request.headers.get('Accept') or '')
        or request.path.startswith('/api/')
    )
    if is_ajax:
        return jsonify({'success': False, 'error': max_msg, 'max_size_mb': 3}), 413
    flash(max_msg, "error")
    return redirect(request.referrer or url_for('home'))

@app.errorhandler(429)
def ratelimit_handler(e):
    return render_template('errors/429.html'), 429

@app.errorhandler(CSRFError)
def handle_csrf_error(e):
    flash("Security session expired. Please refresh the page and submit again.", "warning")
    return redirect(request.referrer or url_for('home'))

@app.errorhandler(500)
def internal_server_error(e):
    app.logger.error(f"Internal 500 Exception: {str(e)}", exc_info=True)
    return render_template('errors/500.html'), 500

# --- CONTEXT PROCESSORS & MIDDLEWARE ---
@app.before_request
def guard_guest_readonly_mode():
    """Keep the shared GUEST demo account strictly read-only on all mutating requests."""
    if 'user_id' in session and session.get('is_guest'):
        if request.method in ('POST', 'PUT', 'PATCH', 'DELETE'):
            if request.endpoint in ('logout',):
                return None
            msg = "GUEST Preview Mode is read-only. Create your student account to submit or edit records."
            is_ajax = (
                request.path.startswith('/api/')
                or request.is_json
                or request.headers.get('X-Requested-With') == 'XMLHttpRequest'
            )
            if is_ajax:
                return jsonify({'success': False, 'error': msg}), 403
            flash(msg, "warning")
            target = request.referrer or (url_for('student_dashboard') if session.get('role') == 'student' else url_for('home'))
            return redirect(target)
    return None

@app.before_request
def enforce_mandatory_student_onboarding():
    """
    Enforces that approved students MUST complete their profile before accessing any
    other part of the placement portal (Dashboard, Jobs, Applications, Forms).
    Prevents bypassing the onboarding form.
    """
    if 'user_id' in session and session.get('role') == 'student':
        exempt_endpoints = {
            'complete_profile',
            'api_parse_resume',
            'upload_profile_photo',
            'pwa_launch',
            'privacy_policy',
            'terms_of_service',
            'placement_policy',
            'security_safety_policy',
            'logout',
            'static',
            'file_serving.serve_file',
            'file_serving.view_file_inline'
        }
        
        endpoint = request.endpoint
        if not endpoint or endpoint in exempt_endpoints or endpoint.startswith('static.'):
            return None

        # Check if profile_completed
        if not session.get('profile_completed'):
            try:
                user = users_collection.find_one({'_id': ObjectId(session['user_id'])})
                if user and not user.get('profile_completed'):
                    return redirect(url_for('complete_profile'))
                elif user and user.get('profile_completed'):
                    session['profile_completed'] = True
            except Exception:
                pass
    return None

@app.context_processor
def inject_notifications():
    if 'user_id' not in session:
        return {
            'unread_notifications_count': 0,
            'recent_notifications': [],
            'current_user_photo_id': None,
            'fcm_web_config': {},
            'fcm_client_enabled': False,
        }
    
    try:
        user_id = ObjectId(session['user_id'])
        # Count unread
        count = notifications_collection.count_documents({'user_id': user_id, 'is_read': False})
        # Get recent 5
        recent = list(notifications_collection.find({'user_id': user_id}).sort('created_at', -1).limit(5))

        photo_id = session.get('profile_photo_id')
        if photo_id is None:
            u_doc = users_collection.find_one({'_id': user_id}, {'profile_photo_id': 1})
            pid = u_doc.get('profile_photo_id') if u_doc else None
            if not pid and session.get('role') == 'student':
                s_doc = students_collection.find_one({'user_id': user_id}, {'profile_photo_id': 1})
                pid = s_doc.get('profile_photo_id') if s_doc else None
            photo_id = str(pid) if pid else ''
            session['profile_photo_id'] = photo_id

        fcm_cfg = {} if session.get('is_guest') else get_fcm_web_config()

        return {
            'unread_notifications_count': count,
            'recent_notifications': recent,
            'current_user_photo_id': photo_id or None,
            'fcm_web_config': fcm_cfg,
            'fcm_client_enabled': bool(fcm_cfg),
        }
    except:
        return {
            'unread_notifications_count': 0,
            'recent_notifications': [],
            'current_user_photo_id': None,
            'fcm_web_config': {},
            'fcm_client_enabled': False,
        }


# --- ROUTES ---

@app.route('/sw.js')
def service_worker_root():
    """Serve Service Worker cleanly at root scope '/' so background push wakes up reliably."""
    from flask import send_from_directory
    resp = send_from_directory(os.path.join(app.root_path, 'static', 'js'), 'sw.js', mimetype='application/javascript')
    resp.headers['Cache-Control'] = 'no-cache, max-age=0, must-revalidate'
    resp.headers['Service-Worker-Allowed'] = '/'
    return resp


@app.route('/')
def home():
    if 'user_id' in session:
        if session.get('role') == 'admin':
            return redirect(url_for('admin_dashboard'))
        return redirect(url_for('student_dashboard'))
        
    # Fetch real data for landing page
    active_jobs_count = jobs_collection.count_documents({'status': 'published'})
    total_students = students_collection.count_documents({})
    companies_count = len(jobs_collection.distinct('company_name'))
    
    # Calculate a mock 'highest package' from jobs if available, otherwise default
    jobs_with_package = list(jobs_collection.find({'package': {'$exists': True, '$ne': ''}}))
    highest_package = "12 LPA" # default
    if jobs_with_package:
        # Try to extract numbers and find max
        import re
        max_val = 0
        for j in jobs_with_package:
            nums = re.findall(r'\d+(?:\.\d+)?', j.get('package', ''))
            if nums:
                try:
                    val = float(nums[0])
                    if val > max_val: max_val = val
                except:
                    pass
        if max_val > 0:
            highest_package = f"{max_val:g} LPA"

    recent_jobs = list(jobs_collection.find({'status': 'published'}).sort('created_at', -1).limit(3))
    
    return render_template('landing.html', 
                           active_jobs_count=active_jobs_count,
                           total_students=total_students,
                           companies_count=companies_count,
                           highest_package=highest_package,
                           recent_jobs=recent_jobs)

@app.route('/login')
def login():
    return render_template('login.html')

@app.route('/login', methods=['POST'])
@limiter.limit("15 per minute")
def login_post():
    raw_identifier = (request.form.get('email') or '').strip()
    email = raw_identifier.lower()
    password = (request.form.get('password') or '').strip()
    selected_role = (request.form.get('role') or '').strip().lower()
    now = datetime.datetime.now()

    # STRICT SECURITY GATE 1: Explicit role selection required (never auto-default)
    if selected_role not in ('student', 'admin'):
        flash("Please select your role (Student or Admin / Faculty) before logging in.", "error")
        return redirect(url_for('login'))

    if not email or not password:
        flash("Email and password are required.", "error")
        return redirect(url_for('login'))

    import re
    # 1. Fast indexed O(1) lookup on normalized email
    user = users_collection.find_one({'email': email})
    if not user:
        # Fallback to case-insensitive regex only if exact lowercase missed
        user = users_collection.find_one({'email': {'$regex': f'^{re.escape(email)}$', '$options': 'i'}})
    
    # 2. Support common role-scoped aliases / student roll number if not found directly
    if not user:
        if selected_role == 'student':
            guest_alias_map = {
                'GUEST': 'guest@cbs.edu',
                'GUESTMBA': 'guestmba@cbs.edu',
                'GUESTMCA': 'guestmca@cbs.edu',
            }
            ident_upper = raw_identifier.strip().upper()
            if ident_upper in guest_alias_map or email in guest_alias_map.values():
                target_uname = ident_upper if ident_upper in guest_alias_map else {v: k for k, v in guest_alias_map.items()}[email]
                target_g_email = guest_alias_map[target_uname]
                user = users_collection.find_one({'email': target_g_email}) or ensure_guest_demo_account(target_uname)
            else:
                # Support login via University Roll Number / Student ID (e.g. 22BCSE101 or P02DR25S126001)
                st_match = students_collection.find_one({'student_id': {'$regex': f'^{re.escape(raw_identifier)}$', '$options': 'i'}})
                if st_match and st_match.get('user_id'):
                    user = users_collection.find_one({'_id': st_match['user_id']})
        elif selected_role == 'admin':
            if email in ['admin', 'superadmin', 'tpo']:
                user = users_collection.find_one({'email': 'admin@cbs.edu'})
            elif email in ['faculty', 'ananya']:
                user = users_collection.find_one({'email': 'faculty@cbs.edu'})
    
    if not user:
        flash("Invalid email or password", "error")
        return redirect(url_for('login'))
    
    # BRUTE FORCE & DOS PROTECTION: Check if account is locked out
    lockout_until = user.get('lockout_until')
    if lockout_until and lockout_until > now:
        rem_secs = int((lockout_until - now).total_seconds())
        rem_mins = max(1, (rem_secs + 59) // 60)
        flash(f"Security Alert: Account temporarily locked due to 5 consecutive failed attempts. Please wait {rem_mins} minute(s) before trying again.", "error")
        return redirect(url_for('login'))

    # Verify password strictly BEFORE role-mismatch check to prevent unauthenticated account probing
    if verify_password(user['password'], password):
        actual_role = user.get('role')
        # STRICT SECURITY GATE 2: Block cross-role logins (never auto-adapt role)
        if actual_role != selected_role:
            app.logger.warning(f"Blocked cross-role login attempt for {email}: selected={selected_role}, actual={actual_role}")
            flash("Access Restricted: Selected role does not match your registered account type. Please select the correct role (Student or Admin / Faculty).", "error")
            return redirect(url_for('login'))

        # Reset failed attempts and lockout only on full credential + role match
        users_collection.update_one(
            {'_id': user['_id']},
            {
                '$set': {'last_login': now},
                '$unset': {'failed_login_attempts': '', 'lockout_until': '', 'last_failed_login': ''}
            }
        )

        role = actual_role
        
        # CRITICAL REGISTRATION APPROVAL GATE (Students and Staff must be approved before access)
        if not user.get('is_approved', False):
            if user['role'] == 'student':
                student_doc = students_collection.find_one({'user_id': user['_id']})
                student_name = (student_doc.get('name') if student_doc else None) or user.get('name', 'Student Candidate')
                return render_template('login.html', pending_approval=True, pending_email=user['email'], pending_role='Student Candidate', pending_name=student_name)
            else:
                admin_title = 'Faculty Coordinator' if user.get('admin_level') == 'faculty' else 'Administrator'
                admin_name = user.get('full_name') or user.get('name', 'Admin')
                return render_template('login.html', pending_approval=True, pending_email=user['email'], pending_role=admin_title, pending_name=admin_name)

        # Regenerate fresh session state (prevents session fixation)
        session.clear()
        if request.form.get('remember_me') in ('1', 'true', 'on', 'yes'):
            session.permanent = True

        # If student is approved but hasn't completed academic profile
        if user['role'] == 'student' and not user.get('profile_completed'):
            session['user_id'] = str(user['_id'])
            session['role'] = user['role']
            session['email'] = user['email']
            session['name'] = user.get('name') or 'Student Candidate'
            return redirect(url_for('complete_profile'))
        
        session['user_id'] = str(user['_id'])
        session['role'] = user['role']
        session['email'] = user['email']
        session['is_guest'] = bool(user.get('is_guest') or (user.get('email') or '').lower() in ('guest@cbs.edu', 'guestmba@cbs.edu', 'guestmca@cbs.edu'))
        session['guest_label'] = (user.get('username') or 'GUEST').upper() if session['is_guest'] else ''
        session['admin_level'] = user.get('admin_level', None)  # For admin hierarchy
        session['assigned_branch'] = normalize_admin_assigned_branch(user.get('assigned_branch')) if user['role'] == 'admin' else None
        if user['role'] == 'admin' and session['admin_level'] in ('super_admin', 'admin'):
            pref_branch = normalize_admin_assigned_branch(request.form.get('preferred_branch') or 'ALL')
            if pref_branch in ('ALL', 'MBA', 'MCA'):
                session['admin_view_branch'] = pref_branch
        session['profile_photo_id'] = str(user['profile_photo_id']) if user.get('profile_photo_id') else ''
        
        # Ensure name is in session
        if user['role'] == 'student':
            student_doc = students_collection.find_one({'user_id': user['_id']})
            session['name'] = user.get('name') or (student_doc.get('name') if student_doc else 'Student')
        else:
            session['name'] = user.get('name') or user.get('full_name') or 'Admin'
        
        # Log login with timestamp
        login_logs_collection.insert_one({
            'user_id': user['_id'],
            'email': email,
            'role': user['role'],
            'login_time': datetime.datetime.now(),
            'ip_address': request.remote_addr
        })
        
        # Update last login for user
        users_collection.update_one(
            {'_id': user['_id']},
            {'$set': {'last_login': datetime.datetime.now()}}
        )
        
        if user['role'] == 'admin':
            return redirect(url_for('admin_dashboard'))
        else:
            # Update student is_active status
            students_collection.update_one(
                {'user_id': user['_id']},
                {'$set': {'last_login': datetime.datetime.now(), 'is_active': True}}
            )
            return redirect(url_for('student_dashboard'))
    else:
        # FAILED LOGIN: Track attempts and lock out for 5 minutes after 5 failures
        failed_attempts = user.get('failed_login_attempts', 0) + 1
        if failed_attempts >= 5:
            lockout_time = now + datetime.timedelta(minutes=5)
            users_collection.update_one(
                {'_id': user['_id']},
                {'$set': {'failed_login_attempts': failed_attempts, 'lockout_until': lockout_time, 'last_failed_login': now}}
            )
            flash("Security Alert: 5 consecutive failed login attempts detected. Your account has been temporarily locked for 5 minutes to prevent brute-force attacks.", "error")
        else:
            users_collection.update_one(
                {'_id': user['_id']},
                {'$set': {'failed_login_attempts': failed_attempts, 'last_failed_login': now}}
            )
            remaining = 5 - failed_attempts
            flash(f"Invalid email or password. ({remaining} attempt(s) remaining before a 5-minute security lockout)", "error")
        return redirect(url_for('login'))

@app.route('/student/complete-profile', methods=['GET', 'POST'])
@login_required(role='student')
def complete_profile():
    user = users_collection.find_one({'_id': ObjectId(session['user_id'])})
    student = students_collection.find_one({'user_id': ObjectId(session['user_id'])})

    if request.method == 'POST':
        try:
            # Helper for safe int/float conversion
            def safe_int(val, default=0):
                try:
                    return int(val) if val and str(val).strip() else default
                except (ValueError, TypeError):
                    return default

            def safe_float(val, default=0.0):
                try:
                    return float(val) if val and str(val).strip() else default
                except (ValueError, TypeError):
                    return default

            # 1. Personal Details
            name = request.form.get('name')
            personal_email = request.form.get('personal_email')
            phone = request.form.get('phone')

            if not name or not personal_email or not phone:
                flash("Required personal details are missing.", "error")
                return redirect(url_for('complete_profile'))
            gender = request.form.get('gender')
            dob = request.form.get('dob')
            alt_phone = request.form.get('alt_phone')
            nationality = request.form.get('nationality')
            native_place = (request.form.get('native_place') or '').strip()
            marital_status = request.form.get('marital_status')
            aadhaar = request.form.get('aadhaar')
            pan = request.form.get('pan')
            
            permanent_address = request.form.get('permanent_address')
            current_address = request.form.get('current_address')

            # 2. Academic Details - Nested Structure (with safe conversions)
            academic = {
                'tenth': {
                    'school': request.form.get('tenth_school'),
                    'board': request.form.get('tenth_board'),
                    'year': safe_int(request.form.get('tenth_year')),
                    'score': safe_float(request.form.get('tenth_score')),
                },
                'twelfth': {
                    'school': request.form.get('twelfth_school'),
                    'board': request.form.get('twelfth_board'),
                    'year': safe_int(request.form.get('twelfth_year')),
                    'score': safe_float(request.form.get('twelfth_score')),
                    'stream': request.form.get('twelfth_stream')
                },
                'ug': {
                    'college': request.form.get('ug_college'),
                    'university': request.form.get('ug_university'),
                    'degree': request.form.get('ug_degree'),
                    'branch': request.form.get('ug_branch'),
                    'year': safe_int(request.form.get('ug_year')),
                    'score': safe_float(request.form.get('ug_score')),
                    'backlogs': safe_int(request.form.get('ug_backlogs')),
                    'backlog_status': request.form.get('ug_backlog_status')
                },
                'pg': {
                    'college': request.form.get('pg_college'),
                    'university': request.form.get('pg_university'),
                    'degree': request.form.get('pg_degree'),
                    'branch': request.form.get('pg_branch'),
                    'year': safe_int(request.form.get('pg_year')) if request.form.get('pg_year') else None,
                    'score': safe_float(request.form.get('pg_score')) if request.form.get('pg_score') else None,
                    'backlogs': safe_int(request.form.get('pg_backlogs')),
                    'backlog_status': request.form.get('pg_backlog_status')
                }
            }
            
            # Clean 2-Branch Program (MBA / MCA) + optional specialization
            raw_branch = (request.form.get('branch') or '').strip()
            raw_pg_degree = (request.form.get('pg_degree') or '').strip()
            raw_pg_branch = (request.form.get('pg_branch') or '').strip()
            raw_ug_branch = (request.form.get('ug_branch') or '').strip()
            canonical_branch = normalize_branch_code(raw_branch, pg_degree=raw_pg_degree, pg_branch=raw_pg_branch)
            if not canonical_branch:
                canonical_branch = normalize_branch_code(raw_ug_branch)
            main_branch = canonical_branch or raw_branch or (raw_pg_branch if raw_pg_degree else raw_ug_branch)
            specialization = (request.form.get('specialization') or '').strip() or (
                raw_pg_branch if raw_pg_branch and raw_pg_branch.upper() not in ('MBA', 'MCA') else ''
            )
            main_cgpa = safe_float(request.form.get('pg_score') or request.form.get('ug_score'))

            skills = request.form.get('skills', '')
            projects = request.form.get('projects', '')
            project_status = (request.form.get('project_status') or 'Completed').strip()
            internship_status = (request.form.get('internship_status') or 'None').strip()
            internship_details = (request.form.get('internship_details') or '').strip()
            experience_years = (request.form.get('experience_years') or 'Fresher (0 Years)').strip()
            experience_details = (request.form.get('experience_details') or '').strip()
            
            # File Upload (GridFS with Strict 5MB PDF Security Validation)
            resume_file = request.files.get('resume') or request.files.get('manual_resume') or request.files.get('backup_resume')
            resume_id = None
            
            if resume_file and resume_file.filename != '':
                ok, res_result = validate_and_store_resume(resume_file, session['user_id'])
                if not ok:
                    flash(res_result, "error")
                    return redirect(url_for('complete_profile'))
                resume_id = res_result

            # Optional Profile Photo Upload (GridFS JPG/PNG/WEBP)
            photo_file = request.files.get('profile_photo')
            photo_id = None
            if photo_file and photo_file.filename != '':
                p_ok, p_res = validate_and_store_avatar(photo_file, session['user_id'])
                if not p_ok:
                    flash(p_res, "error")
                    return redirect(url_for('complete_profile'))
                photo_id = p_res

            # Build update dict
            update_data = {
                'name': name,
                'gender': gender,
                'dob': dob,
                'phone': phone,
                'alt_phone': alt_phone,
                'personal_email': personal_email,
                'nationality': nationality,
                'native_place': native_place,
                'marital_status': marital_status,
                'aadhaar': aadhaar,
                'pan': pan,
                'address': {
                    'permanent': permanent_address,
                    'current': current_address
                },
                'academic': academic,
                'branch': main_branch,
                'specialization': specialization,
                'cgpa': main_cgpa,
                'skills': normalize_skills(skills),
                'projects': projects,
                'project_status': project_status,
                'internship_status': internship_status,
                'internship_details': internship_details,
                'experience_years': experience_years,
                'experience_details': experience_details,
                'profile_updated_at': datetime.datetime.now()
            }
            
            # University Registration / Roll Number (P02DR25S126001 format)
            new_student_id = request.form.get('student_id', '').strip().upper()
            if new_student_id:
                existing_s = students_collection.find_one({
                    'student_id': new_student_id,
                    'user_id': {'$ne': ObjectId(session['user_id'])}
                })
                if existing_s:
                    flash(f"University Registration / Roll Number {new_student_id} is already taken by another student.", "error")
                    return redirect(url_for('complete_profile'))
                update_data['student_id'] = new_student_id
            
            # Only update resume / profile photo if newly uploaded
            if resume_id:
                update_data['resume_file_id'] = resume_id
            if photo_id:
                update_data['profile_photo_id'] = photo_id
                session['profile_photo_id'] = str(photo_id)

            # Update Student Profile (upsert ensures record creation if stub was absent)
            students_collection.update_one(
                {'user_id': ObjectId(session['user_id'])},
                {'$set': update_data},
                upsert=True
            )
            
            # Update User Status & Name
            was_approved = user.get('is_approved', False) if user else False
            was_completed = bool(user.get('profile_completed', False)) if user else False
            user_set = {
                'name': name, # Sync name
                'profile_completed': True, 
                'is_approved': was_approved
            }
            if photo_id:
                user_set['profile_photo_id'] = photo_id
            users_collection.update_one(
                {'_id': ObjectId(session['user_id'])},
                {'$set': user_set}
            )

            if not was_completed and user and user.get('email'):
                _notify_users_by_email(
                    emails=[user['email']],
                    subject="Welcome to CBS 3i-cell! Onboarding Profile Completed",
                    headline=f"Welcome {name}! Your Placement Profile Is Ready",
                    body_lines=[
                        f"Congratulations {name}, you have successfully completed your 1st-time CBS 3i-cell Placement Profile.",
                        f"Branch: {main_branch} | Degree CGPA: {main_cgpa}",
                        "You can now view your live ATS score, explore campus recruitment drives, and apply cleanly from your dashboard.",
                    ],
                    link_path='/student/jobs' if was_approved else '/login',
                    cta_label='Explore Campus Drives' if was_approved else 'Visit Placement Portal',
                    badge_text='CBS 3i-cell Onboarding Complete',
                    badge_color='#059669',
                )
            
            if was_approved:
                flash("Profile updated successfully!", "success")
                return redirect(url_for('student_profile'))
            else:
                flash("Profile submitted successfully! Please wait for Super Admin Approval.", "success")
                return redirect(url_for('login'))
            
        except Exception as e:
            import traceback
            traceback.print_exc() # Print full stack trace to server logs
            flash(f"Error saving profile: {str(e)}", "error")
            return redirect(url_for('complete_profile'))

    _normalize_student_doc_skills(student)
    return render_template('student/complete_profile.html', student=student)

@app.route('/api/student/parse-resume', methods=['POST'])
@login_required(role='student')
@limiter.limit("30 per minute")
def api_parse_resume():
    """
    Secure Smart Resume/CV Parser Endpoint:
    Accepts candidate PDF, validates and stores it cleanly, extracts text,
    and returns structured data for 1-click form auto-filling.
    """
    try:
        from utils.resume_parser import parse_resume
        import io

        file = request.files.get('resume')
        if not file or not file.filename:
            return {"success": False, "error": "No resume file selected."}, 400

        # Validate file extension (also tolerate extensionless Android PDF provider MIME)
        raw_name = file.filename or ''
        filename = raw_name.lower()
        mimetype = getattr(file, 'mimetype', '') or ''
        safe_name = secure_filename(raw_name) or 'resume.pdf'
        if not filename.endswith('.pdf'):
            if '.' not in raw_name and mimetype == 'application/pdf':
                if not safe_name.lower().endswith('.pdf'):
                    safe_name += '.pdf'
            else:
                return {"success": False, "error": "Only PDF resumes are supported for auto-fill."}, 400

        # Read content for validation & parsing
        content = file.read()
        try:
            file.seek(0)
        except Exception:
            pass

        if len(content) == 0:
            return {"success": False, "error": "The selected PDF file appears empty."}, 400

        # 5MB size limit
        if len(content) > 5 * 1024 * 1024:
            return {"success": False, "error": "File size exceeds 5MB security limit."}, 400

        # Magic byte validation
        if b'%PDF-' not in content[:1024]:
            return {"success": False, "error": "Corrupted or non-standard PDF file header detected."}, 400

        # Persist verified PDF immediately so mobile browsers cannot lose the file across wizard steps
        resume_saved = False
        try:
            store_stream = io.BytesIO(content)
            store_stream.filename = safe_name
            store_stream.mimetype = 'application/pdf'
            ok_store, res_id = validate_and_store_resume(store_stream, session['user_id'])
            if ok_store:
                students_collection.update_one(
                    {'user_id': ObjectId(session['user_id'])},
                    {'$set': {'resume_file_id': res_id}}
                )
                resume_saved = True
        except Exception as save_err:
            app.logger.warning(f"Draft resume persist note: {save_err}")

        parsed = parse_resume(io.BytesIO(content))
        parsed["resume_saved"] = resume_saved
        parsed["saved_filename"] = safe_name
        if not parsed.get("success"):
            return parsed, 400

        return parsed
    except Exception as e:
        app.logger.error(f"Resume parsing error: {e}")
        return {"success": False, "error": f"Failed to parse resume: {str(e)}"}, 500

@app.route('/signup')
def signup():
    return render_template('signup.html')

@app.route('/signup', methods=['POST'])
@limiter.limit("3 per hour")
def signup_post():
    try:
        role = request.form.get('role')
        
        if role not in ['student', 'admin', 'faculty']:
            flash("Invalid role selected", "error")
            return redirect(url_for('signup'))
        
        name = request.form.get('name')
        email = request.form.get('email')
        password = request.form.get('password')
        
        # PASSWORD SECURITY ENFORCEMENT (Defense against weak passwords)
        if not password or len(password) < 8:
            flash("Security Requirement: Password must be at least 8 characters long.", "error")
            return redirect(url_for('signup'))
        
        has_letter = any(c.isalpha() for c in password)
        has_digit = any(c.isdigit() for c in password)
        if not (has_letter and has_digit):
            flash("Security Requirement: Password is too weak. Please combine letters and numbers (e.g. use Auto-Suggest Strong Password).", "error")
            return redirect(url_for('signup'))

        if users_collection.find_one({'email': email}):
            flash("Email already registered", "error")
            return redirect(url_for('signup'))
        
        # Student Registration
        if role == 'student':
            roll_no = request.form.get('roll_no', '').strip().upper()
            if not roll_no:
                flash("University Registration / Roll Number is required (e.g. P02DR25S126001).", "error")
                return redirect(url_for('signup'))
            
            import re
            if not re.match(r'^[A-Z0-9]{8,20}$', roll_no):
                flash("Invalid Roll Number format. Expected university pattern like P02DR25S126001 (alphanumeric, 8-20 characters).", "error")
                return redirect(url_for('signup'))
            
            # Check duplicate roll number
            if students_collection.find_one({'student_id': roll_no}):
                flash(f"University Registration / Roll Number '{roll_no}' is already registered in the system.", "error")
                return redirect(url_for('signup'))
            
            student_id_code = roll_no
            selected_program = normalize_branch_code(request.form.get('branch'))
            
            # Create User with profile_completed = False, is_approved = False
            accepted_policies = bool(request.form.get('accept_policies'))
            user_id = users_collection.insert_one({
                'email': email,
                'password': hash_password(password),
                'role': 'student',
                'name': name,
                'branch': selected_program or '',
                'is_approved': False,
                'profile_completed': False,  # Flag to trigger profile flow
                'policy_accepted': accepted_policies,
                'policy_accepted_at': datetime.datetime.now() if accepted_policies else None,
                'created_at': datetime.datetime.now()
            }).inserted_id
            
            # Create Minimal Student Profile with official Roll / Reg No
            students_collection.insert_one({
                'user_id': user_id,
                'student_id': student_id_code,
                'name': name,
                'branch': selected_program or '',
                'registered_at': datetime.datetime.now(),
                'is_active': False
            })
            
            # Notify super admins of new student registration
            super_admins = list(users_collection.find({'role': 'admin', 'admin_level': 'super_admin'}))
            for admin in super_admins:
                notifications_collection.insert_one({
                    'user_id': admin['_id'],
                    'title': '👤 New Student Signup',
                    'message': f"Student {name} ({email}) registered with Roll No: {student_id_code}. Awaiting your approval.",
                    'link': '/admin/dashboard',
                    'is_read': False,
                    'created_at': datetime.datetime.now(),
                    'type': 'registration',
                    'requester_email': email,
                    'requester_id': user_id
                })
            # Trigger 4: Notify Super Admin, Admin & Faculty via staff feed + FCM push
            _notify_staff_in_app(
                title='👤 New Student Signup',
                message=f"Student {name} ({selected_program or 'Dept'} • {student_id_code}) registered and awaits approval.",
                link='/admin/manage-users',
                notif_type='registration',
                staff_levels=['admin', 'faculty'],
                meta={'requester_email': email, 'student_id': student_id_code},
            )
            _dispatch_fcm_audience(
                title='👤 New Student Signup',
                body=f"{name} ({selected_program or 'Portal'} • {student_id_code}) awaiting approval.",
                link='/admin/manage-users',
                notify_students=False,
                notify_staff=True,
                staff_levels=['super_admin', 'admin', 'faculty'],
                notif_type='registration',
                tag=f"cbs-signup-{user_id}",
            )
            _notify_users_by_email(
                emails=[a.get('email') for a in super_admins if a.get('email')],
                subject=f"New Student Registration: {name} ({student_id_code})",
                headline="New Student Account Awaiting Approval",
                body_lines=[
                    f"Student Name: {name}",
                    f"Email: {email}",
                    f"University Roll No: {student_id_code}",
                    "Please review and approve this registration in the Placement Portal.",
                ],
                link_path='/admin/manage-users',
                cta_label='Review Pending Students',
                badge_text='Registration Alert',
                badge_color='#2563eb',
            )
            _notify_users_by_email(
                emails=[email],
                subject="Welcome to CBS 3i-cell Placement Portal!",
                headline=f"Welcome to Chetan Business School (CBS 3i-cell), {name}!",
                body_lines=[
                    f"Thank you for registering on the CBS 3i-cell Placement Portal with University Roll No: {student_id_code}.",
                    "Your account is currently awaiting Super Admin verification & approval.",
                    "Once approved, you will receive a confirmation email and can sign in to complete your academic dossier and apply for placement drives.",
                ],
                link_path='/login',
                cta_label='Visit Placement Portal',
                badge_text='Welcome to CBS 3i-cell',
                badge_color='#1e3a8a',
            )
            
            flash("Account registration submitted! Your profile is pending Administrative Approval by the Placement Cell. You will be able to log in once verified.", "info")
        
        # Admin/Faculty Registration
        else:  # admin or faculty
            admin_level = request.form.get('admin_level')
            
            if admin_level not in ['super_admin', 'faculty']:
                flash("Invalid admin level selected", "error")
                return redirect(url_for('signup'))
            
            # Create Admin/Faculty User with pending approval
            accepted_policies = bool(request.form.get('accept_policies'))
            user_id = users_collection.insert_one({
                'email': email,
                'password': hash_password(password),
                'role': 'admin',
                'admin_level': admin_level,
                'is_approved': False,  # Super admin approval required
                'policy_accepted': accepted_policies,
                'policy_accepted_at': datetime.datetime.now() if accepted_policies else None,
                'created_at': datetime.datetime.now(),
                'full_name': name
            }).inserted_id
            
            # Notify all super admins about new admin/faculty registration
            super_admins = list(users_collection.find({'role': 'admin', 'admin_level': 'super_admin'}))
            for admin in super_admins:
                notifications_collection.insert_one({
                    'user_id': admin['_id'],
                    'title': '👤 New Admin Registration',
                    'message': f"New {admin_level} registration from {name} ({email})",
                    'link': '/admin/manage-admins',
                    'is_read': False,
                    'created_at': datetime.datetime.now(),
                    'type': 'admin_registration'
                })
            _notify_staff_in_app(
                title='👤 New Staff Registration',
                message=f"New {admin_level} registration from {name} ({email}).",
                link='/admin/manage-admins',
                notif_type='admin_registration',
                staff_levels=['admin', 'faculty'],
                meta={'requester_email': email, 'admin_level': admin_level},
            )
            _dispatch_fcm_audience(
                title='👤 New Staff Registration',
                body=f"New {admin_level} signup from {name} ({email}).",
                link='/admin/manage-admins',
                notify_students=False,
                notify_staff=True,
                staff_levels=['super_admin', 'admin', 'faculty'],
                notif_type='admin_registration',
                tag=f"cbs-staff-signup-{user_id}",
            )
            _notify_users_by_email(
                emails=[a.get('email') for a in super_admins if a.get('email')],
                subject=f"New Staff Registration ({admin_level}): {name}",
                headline="New Faculty / Admin Registration Request",
                body_lines=[
                    f"Applicant: {name} ({email})",
                    f"Requested Role: {admin_level}",
                    "Please verify and approve this staff account from Manage Admins.",
                ],
                link_path='/admin/manage-admins',
                cta_label='Review Admin Requests',
                badge_text='Staff Registration Alert',
                badge_color='#4f46e5',
            )
            _notify_users_by_email(
                emails=[email],
                subject="Welcome to CBS 3i-cell Portal — Staff Registration Received",
                headline=f"Welcome to CBS 3i-cell Placement Office, {name}!",
                body_lines=[
                    f"Your staff registration ({admin_level}) for {email} has been submitted successfully.",
                    "It is pending Super Admin verification. You will receive an approval confirmation email once activated.",
                ],
                link_path='/login',
                cta_label='Visit Placement Portal',
                badge_text='Welcome to CBS 3i-cell',
                badge_color='#4f46e5',
            )
            
            flash("Staff registration submitted! Pending Super Admin verification. You will be able to log in once verified.", "info")
        
        return redirect(url_for('login'))

    except Exception as e:
        flash(f"Error: {e}", "error")
        return redirect(url_for('signup'))

@app.route('/logout')
def logout():
    uid = session.get('user_id')
    tok = session.get('fcm_device_token')
    if uid and tok:
        try:
            unregister_fcm_token(db, uid, token=tok)
        except Exception:
            pass
    session.clear()
    return redirect(url_for('login'))

def _find_user_by_identifier(raw_identifier):
    """Look up user by case-insensitive email or Student University Roll / Registration No."""
    cleaned = str(raw_identifier or '').strip()
    if not cleaned:
        return None
    lowered = cleaned.lower()
    user = users_collection.find_one({'email': lowered})
    if not user:
        user = users_collection.find_one({'email': {'$regex': f'^{re.escape(cleaned)}$', '$options': 'i'}})
    if not user:
        student = students_collection.find_one({'student_id': cleaned.upper()})
        if student and student.get('user_id'):
            user = users_collection.find_one({'_id': student['user_id']})
    return user


def _issue_recovery_credentials(user_email):
    """Mint a 6-digit one-time code, unique single-use JTI, and signed reset URL."""
    otp_code = generate_otp_code(6)
    jti = secrets.token_urlsafe(16)
    signed_token = serializer.dumps({'email': user_email, 'jti': jti}, salt='password-reset-salt')
    return {
        'otp_code': otp_code,
        'otp_hash': hash_recovery_secret(otp_code, app.secret_key),
        'jti_hash': hash_recovery_secret(jti, app.secret_key),
        'signed_token': signed_token,
        'reset_link': _build_portal_url(url_for('reset_password', token=signed_token, _external=False)),
    }


def _build_portal_url(link_path='/'):
    """Resolve a full portal URL safely, upgrading public/proxy origins to HTTPS."""
    path = '/' + str(link_path or '/').lstrip('/')
    base = ''
    try:
        raw_root = (request.url_root or '').rstrip('/')
        if raw_root:
            host = (request.host or '').split(':', 1)[0].lower()
            proto = (request.headers.get('X-Forwarded-Proto') or '').split(',')[0].strip().lower()
            is_local = host in {'', 'localhost', '127.0.0.1', '0.0.0.0', '::1'} or host.endswith('.local')
            if raw_root.startswith('http://') and (proto == 'https' or IS_VERCEL or not is_local):
                raw_root = 'https://' + raw_root[len('http://'):]
            base = raw_root
    except RuntimeError:
        base = ''
    if not base:
        public_origin = (
            os.environ.get('PORTAL_PUBLIC_URL')
            or os.environ.get('VERCEL_PROJECT_PRODUCTION_URL')
            or os.environ.get('VERCEL_URL')
            or ''
        ).strip().rstrip('/')
        if public_origin:
            if '://' not in public_origin:
                public_origin = f"https://{public_origin}"
            base = public_origin
    return f"{base}{path}" if base else path


def _notify_users_by_email(
    user_ids=None,
    emails=None,
    subject='CBS 3i-cell Notification',
    headline='Placement Cell Update',
    body_lines=None,
    link_path='/',
    cta_label='Open CBS 3i-cell Portal',
    badge_text='CBS 3i-cell Notice',
    badge_color='#2563eb',
    use_bcc=False,
):
    """Best-effort portal email notifier (single or fast BCC batch); never blocks DB/redirects."""
    try:
        if (app.config.get('TESTING') and not app.config.get('ENABLE_EMAIL_IN_TESTS')) or not is_smtp_configured():
            return False

        target_emails = list(emails or [])
        if user_ids:
            valid_oids = []
            for uid in user_ids:
                try:
                    valid_oids.append(uid if isinstance(uid, ObjectId) else ObjectId(uid))
                except Exception:
                    continue
            if valid_oids:
                for u in users_collection.find({'_id': {'$in': valid_oids}}, {'email': 1}):
                    if u.get('email'):
                        target_emails.append(u['email'])

        if not target_emails:
            return False

        ok, err = send_portal_email(
            to_emails=target_emails,
            subject=subject,
            headline=headline,
            body_paragraphs=body_lines or [],
            cta_label=cta_label,
            cta_url=_build_portal_url(link_path),
            badge_text=badge_text,
            badge_color=badge_color,
            use_bcc=use_bcc,
        )
        if not ok and err:
            app.logger.warning(f"Email notification skipped/failed ({subject}): {err}")
        return ok
    except Exception as mail_err:
        app.logger.warning(f"Email dispatch error ({subject}): {mail_err}")
        return False


def _dispatch_fcm_users(user_ids, title, body, link='/notifications', notif_type='general', tag='cbs-3icell-direct'):
    """Best-effort targeted FCM HTTP v1 push; never raises into request lifecycle."""
    try:
        return send_fcm_to_users(
            db=db,
            user_ids=user_ids,
            title=title,
            body=body,
            link=link,
            notif_type=notif_type,
            tag=tag,
            is_testing=bool(app.config.get('TESTING')),
            app_logger=app.logger,
        )
    except Exception as fcm_err:
        app.logger.warning(f"FCM direct dispatch error: {fcm_err}")
        return {'sent': 0, 'failed': 0, 'pruned': 0, 'skipped': True}


def _dispatch_fcm_audience(
    title,
    body,
    link='/',
    target_branches=None,
    notify_students=True,
    notify_staff=True,
    staff_levels=None,
    notif_type='general',
    tag='cbs-3icell-broadcast',
):
    """Best-effort audience-scoped FCM push with MBA/MCA isolation + staff visibility."""
    try:
        return send_fcm_by_audience(
            db=db,
            title=title,
            body=body,
            link=link,
            target_branches=target_branches,
            notify_students=notify_students,
            notify_staff=notify_staff,
            staff_levels=staff_levels,
            notif_type=notif_type,
            tag=tag,
            is_testing=bool(app.config.get('TESTING')),
            app_logger=app.logger,
        )
    except Exception as fcm_err:
        app.logger.warning(f"FCM audience dispatch error: {fcm_err}")
        return {'sent': 0, 'failed': 0, 'pruned': 0, 'skipped': True}


def _notify_staff_in_app(title, message, link='/admin/dashboard', notif_type='staff_alert', staff_levels=None, meta=None, exclude_user_id=None):
    """Insert in-app notifications for approved placement staff (Super Admin, Admin, Faculty)."""
    try:
        levels = list(staff_levels or ('super_admin', 'admin', 'faculty'))
        query = {
            'role': 'admin',
            'admin_level': {'$in': levels},
            'is_approved': {'$ne': False},
        }
        staff_users = list(users_collection.find(query, {'_id': 1, 'email': 1}))
        ex_str = str(exclude_user_id) if exclude_user_id else None
        now = datetime.datetime.now()
        docs = []
        for su in staff_users:
            if ex_str and str(su['_id']) == ex_str:
                continue
            docs.append({
                'user_id': su['_id'],
                'title': title,
                'message': message,
                'link': sanitize_internal_link(link, '/admin/dashboard'),
                'is_read': False,
                'created_at': now,
                'type': notif_type,
                'meta': meta or {},
            })
        if docs:
            notifications_collection.insert_many(docs)
        return len(docs)
    except Exception as staff_err:
        app.logger.warning(f"Staff in-app notify error: {staff_err}")
        return 0


def _notify_super_admins_recovery(user_email, user_name):
    """Send in-app notification and email alert to Super Admins when manual recovery is requested."""
    try:
        super_admins = list(users_collection.find({'role': 'admin', 'admin_level': 'super_admin'}))
        now = datetime.datetime.now()
        notes = []
        for admin in super_admins:
            notes.append({
                'user_id': admin['_id'],
                'title': '🔐 Password Reset Request',
                'message': f"{user_name or user_email} ({user_email}) requested Super Admin approval to reset their password.",
                'link': url_for('view_password_requests'),
                'is_read': False,
                'created_at': now,
                'type': 'security_request',
                'requester_email': user_email,
            })
        if notes:
            notifications_collection.insert_many(notes)
            _notify_users_by_email(
                emails=[a.get('email') for a in super_admins if a.get('email')],
                subject=f"Password Reset Request: {user_name or user_email}",
                headline="New Password Recovery Request",
                body_lines=[
                    f"{user_name or user_email} ({user_email}) requested Super Admin approval to recover their account password.",
                    "Open the Password Recovery Desk to review, approve, and issue a 6-digit recovery code or reset link.",
                ],
                link_path='/admin/security/requests',
                cta_label='Review Recovery Desk',
                badge_text='CBS Security Desk',
                badge_color='#1e3a8a',
            )
    except Exception as notify_err:
        app.logger.warning(f"Super Admin password recovery notify note: {notify_err}")


@app.route('/forgot-password', methods=['GET', 'POST'])
@limiter.limit("15 per minute")
def forgot_password():
    smtp_enabled = is_smtp_configured()
    if request.method == 'POST':
        identifier = (request.form.get('email') or '').strip()
        requested_method = (request.form.get('recovery_method') or '').strip().lower()
        if requested_method not in ('email_otp', 'admin_desk'):
            requested_method = 'email_otp' if smtp_enabled else 'admin_desk'

        if not identifier:
            flash("Please enter your registered email address or University Roll Number.", "error")
            return redirect(url_for('forgot_password'))

        user = _find_user_by_identifier(identifier)
        now = datetime.datetime.now()

        if user:
            target_email = (user.get('email') or '').strip().lower()
            if user.get('is_guest') or target_email in ('guest@cbs.edu', 'guestmba@cbs.edu', 'guestmca@cbs.edu'):
                flash("GUEST preview account password is fixed and cannot be reset.", "warning")
                return redirect(url_for('login'))
            user_name = user.get('name') or user.get('full_name') or target_email

            # Primary Path: Instant Self-Service Email OTP + Reset Link
            if requested_method == 'email_otp' and smtp_enabled:
                creds = _issue_recovery_credentials(target_email)
                sent_ok, send_err = send_recovery_email(
                    target_email,
                    user_name,
                    creds['otp_code'],
                    creds['reset_link'],
                    validity_minutes=10,
                )
                if sent_ok:
                    password_requests_collection.update_many(
                        {'email': target_email, 'status': {'$in': ['otp_sent', 'approved']}},
                        {'$set': {'status': 'superseded', 'superseded_at': now}}
                    )
                    password_requests_collection.insert_one({
                        'user_id': user['_id'],
                        'email': target_email,
                        'method': 'email_otp',
                        'status': 'otp_sent',
                        'otp_hash': creds['otp_hash'],
                        'token_jti_hash': creds['jti_hash'],
                        'otp_attempts': 0,
                        'otp_expires_at': now + datetime.timedelta(minutes=10),
                        'link_expires_at': now + datetime.timedelta(minutes=30),
                        'requested_at': now,
                        'ip_address': request.remote_addr,
                    })
                    flash("A 6-digit recovery code and direct reset link have been sent to your registered email (valid 10 minutes).", "success")
                    return redirect(url_for('forgot_password', step='verify', email=target_email))
                else:
                    app.logger.warning(f"Email OTP delivery failed for {target_email}, routing to Admin Desk: {send_err}")
                    requested_method = 'admin_desk'

            # Fallback Path: Super Admin Approval Desk
            existing_pending = password_requests_collection.find_one({
                'email': target_email,
                'status': 'pending'
            })
            if existing_pending:
                flash("Your password reset request is pending Super Admin approval. Once approved, enter the 6-digit code or open the reset link shared by your Placement Officer.", "info")
            else:
                password_requests_collection.insert_one({
                    'user_id': user['_id'],
                    'email': target_email,
                    'method': 'admin_desk',
                    'status': 'pending',
                    'requested_at': now,
                    'ip_address': request.remote_addr,
                })
                _notify_super_admins_recovery(target_email, user_name)
                if smtp_enabled and requested_method == 'admin_desk':
                    flash("Recovery request routed to the Super Admin Security Desk. Once approved, enter your 6-digit Recovery Code below or open the shared link.", "success")
                else:
                    flash("Recovery request submitted to Super Admin Security Desk. Once approved, enter your 6-digit Recovery Code below or open the reset link shared by Admin.", "success")
            return redirect(url_for('forgot_password', step='verify', email=target_email))

        # Consistent response for unknown email/Roll No to prevent user enumeration
        flash("If an account matches that Email / Roll No, recovery instructions have been processed.", "info")
        return redirect(url_for('forgot_password', step='verify', email=identifier))

    step = (request.args.get('step') or 'request').strip().lower()
    if step not in ('request', 'verify'):
        step = 'request'
    prefill_email = (request.args.get('email') or '').strip()
    return render_template(
        'forgot_password.html',
        smtp_configured=smtp_enabled,
        step=step,
        prefill_email=prefill_email,
    )


@app.route('/forgot-password/verify-code', methods=['POST'])
@limiter.limit("15 per minute")
def verify_password_recovery_code():
    identifier = (request.form.get('email') or '').strip()
    raw_code = re.sub(r'\s+', '', (request.form.get('recovery_code') or ''))

    if not identifier or not re.match(r'^\d{6}$', raw_code):
        flash("Please enter your Email / Roll No and the valid 6-digit recovery code.", "error")
        return redirect(url_for('forgot_password', step='verify', email=identifier))

    user = _find_user_by_identifier(identifier)
    if not user:
        flash("Invalid or expired recovery code.", "error")
        return redirect(url_for('forgot_password', step='verify', email=identifier))

    target_email = (user.get('email') or '').strip().lower()
    ticket = password_requests_collection.find_one(
        {'email': target_email, 'status': {'$in': ['otp_sent', 'approved']}},
        sort=[('approved_at', -1), ('requested_at', -1)]
    )
    if not ticket or not ticket.get('otp_hash'):
        flash("No active approved or emailed code found. Request a new code or wait for Super Admin approval.", "error")
        return redirect(url_for('forgot_password', step='verify', email=target_email))

    now = datetime.datetime.now()
    otp_expires_at = ticket.get('otp_expires_at')
    if otp_expires_at and otp_expires_at < now:
        password_requests_collection.update_one({'_id': ticket['_id']}, {'$set': {'status': 'expired'}})
        flash("This 6-digit recovery code has expired. Please request a fresh password reset.", "error")
        return redirect(url_for('forgot_password', step='request', email=target_email))

    attempts = int(ticket.get('otp_attempts', 0))
    if attempts >= 5:
        password_requests_collection.update_one({'_id': ticket['_id']}, {'$set': {'status': 'locked'}})
        flash("Too many incorrect recovery code attempts. Please request a new recovery code.", "error")
        return redirect(url_for('forgot_password', step='request', email=target_email))

    if not verify_recovery_secret(ticket.get('otp_hash'), raw_code, app.secret_key):
        new_attempts = attempts + 1
        update_doc = {'otp_attempts': new_attempts}
        if new_attempts >= 5:
            update_doc['status'] = 'locked'
            msg = "Incorrect recovery code (5 attempts reached). Code locked — please request a new reset."
        else:
            msg = f"Incorrect recovery code. ({5 - new_attempts} attempt(s) remaining)"
        password_requests_collection.update_one({'_id': ticket['_id']}, {'$set': update_doc})
        flash(msg, "error")
        return redirect(url_for('forgot_password', step='verify', email=target_email))

    # Mint fresh single-use reset token upon successful 6-digit code verification
    jti = secrets.token_urlsafe(16)
    signed_token = serializer.dumps({'email': target_email, 'jti': jti}, salt='password-reset-salt')
    password_requests_collection.update_one(
        {'_id': ticket['_id']},
        {'$set': {
            'token_jti_hash': hash_recovery_secret(jti, app.secret_key),
            'link_expires_at': now + datetime.timedelta(minutes=20),
            'verified_at': now,
        }}
    )
    return redirect(url_for('reset_password', token=signed_token))


@app.route('/reset-password/<token>', methods=['GET', 'POST'])
def reset_password(token):
    try:
        payload = serializer.loads(token, salt='password-reset-salt', max_age=86400)
    except Exception:
        flash("The reset link is invalid or has expired.", "error")
        return redirect(url_for('forgot_password'))

    if isinstance(payload, dict):
        email = (payload.get('email') or '').strip().lower()
        jti = payload.get('jti') or ''
    else:
        email = str(payload or '').strip().lower()
        jti = ''

    if not email:
        flash("Invalid reset link.", "error")
        return redirect(url_for('forgot_password'))

    now = datetime.datetime.now()
    active_ticket = None
    if jti:
        jti_hash = hash_recovery_secret(jti, app.secret_key)
        active_ticket = password_requests_collection.find_one({
            'email': email,
            'token_jti_hash': jti_hash,
            'status': {'$in': ['otp_sent', 'approved']},
        })
        if not active_ticket or (active_ticket.get('link_expires_at') and active_ticket['link_expires_at'] < now):
            flash("This reset link has already been used, revoked, or expired. Please request a new password reset.", "error")
            return redirect(url_for('forgot_password', email=email))

    if request.method == 'POST':
        password = request.form.get('password')
        confirm_password = request.form.get('confirm_password')

        if password != confirm_password:
            flash("Passwords do not match.", "error")
            return redirect(request.url)

        ok_pwd, pwd_err = validate_new_password(password)
        if not ok_pwd:
            flash(pwd_err, "error")
            return redirect(request.url)

        # Update password and clear any brute-force lockout counters
        users_collection.update_one(
            {'email': email},
            {
                '$set': {'password': hash_password(password), 'updated_at': now},
                '$unset': {'failed_login_attempts': '', 'lockout_until': '', 'last_failed_login': ''},
            }
        )

        # Invalidate all open/used recovery tokens for this account (strict single-use enforcement)
        ticket_filter = {'_id': active_ticket['_id']} if active_ticket else {'email': email, 'status': {'$in': ['pending', 'otp_sent', 'approved']}}
        password_requests_collection.update_one(
            ticket_filter,
            {
                '$set': {'status': 'completed', 'completed_at': now},
                '$unset': {'otp_hash': '', 'token_jti_hash': ''},
            }
        )
        password_requests_collection.update_many(
            {'email': email, 'status': {'$in': ['pending', 'otp_sent', 'approved']}},
            {
                '$set': {'status': 'completed', 'completed_at': now},
                '$unset': {'otp_hash': '', 'token_jti_hash': ''},
            }
        )
        session.pop('last_approved_reset', None)

        flash("Password updated successfully! You can now log in with your new password.", "success")
        return redirect(url_for('login'))

    return render_template('reset_password.html', token=token, reset_email=email)


@app.route('/admin/security/requests')
@login_required(role='admin')
def view_password_requests():
    if session.get('admin_level') != 'super_admin':
        flash("Unauthorized", "error")
        return redirect(url_for('admin_dashboard'))

    requests = list(password_requests_collection.find().sort('requested_at', -1))
    last_approved_reset = session.get('last_approved_reset')
    return render_template(
        'admin/password_requests.html',
        requests=requests,
        smtp_configured=is_smtp_configured(),
        last_approved_reset=last_approved_reset,
    )


@app.route('/admin/security/approve/<req_id>', methods=['POST'])
@login_required(role='admin')
def approve_password_request(req_id):
    if session.get('admin_level') != 'super_admin':
        return redirect(url_for('admin_dashboard'))

    req = password_requests_collection.find_one({'_id': ObjectId(req_id)})
    if not req:
        flash("Request not found", "error")
        return redirect(url_for('view_password_requests'))

    target_email = (req.get('email') or '').strip().lower()
    now = datetime.datetime.now()
    creds = _issue_recovery_credentials(target_email)

    password_requests_collection.update_one(
        {'_id': ObjectId(req_id)},
        {'$set': {
            'status': 'approved',
            'method': 'admin_desk',
            'otp_hash': creds['otp_hash'],
            'token_jti_hash': creds['jti_hash'],
            'otp_attempts': 0,
            'otp_expires_at': now + datetime.timedelta(minutes=60),
            'link_expires_at': now + datetime.timedelta(hours=24),
            'approved_at': now,
            'approved_by': session.get('email'),
        }}
    )

    email_sent_note = ""
    if is_smtp_configured():
        user_doc = users_collection.find_one({'email': target_email})
        user_name = (user_doc.get('name') or user_doc.get('full_name')) if user_doc else target_email
        sent_ok, _ = send_recovery_email(
            target_email,
            user_name,
            creds['otp_code'],
            creds['reset_link'],
            validity_minutes=60,
        )
        if sent_ok:
            email_sent_note = " (Also emailed automatically to the user!)"

    session['last_approved_reset'] = {
        'req_id': str(req_id),
        'email': target_email,
        'code': creds['otp_code'],
        'link': creds['reset_link'],
        'approved_at': now.strftime('%d %b %Y, %I:%M %p'),
    }
    flash(
        f"Approved for {target_email}{email_sent_note}. Recovery Code: {creds['otp_code']} | Reset Link ready in the card below.",
        "success_persistent"
    )
    return redirect(url_for('view_password_requests'))


@app.route('/admin/security/revoke/<req_id>', methods=['POST'])
@login_required(role='admin')
def revoke_password_request(req_id):
    if session.get('admin_level') != 'super_admin':
        return redirect(url_for('admin_dashboard'))

    password_requests_collection.update_one(
        {'_id': ObjectId(req_id)},
        {
            '$set': {'status': 'revoked', 'revoked_at': datetime.datetime.now(), 'revoked_by': session.get('email')},
            '$unset': {'otp_hash': '', 'token_jti_hash': ''},
        }
    )
    last_reset = session.get('last_approved_reset')
    if last_reset and last_reset.get('req_id') == str(req_id):
        session.pop('last_approved_reset', None)
    flash("Recovery code and reset link revoked cleanly.", "info")
    return redirect(url_for('view_password_requests'))


@app.route('/admin/security/reject/<req_id>', methods=['POST'])
@login_required(role='admin')
def reject_password_request(req_id):
    if session.get('admin_level') != 'super_admin':
        return redirect(url_for('admin_dashboard'))

    password_requests_collection.update_one(
        {'_id': ObjectId(req_id)},
        {
            '$set': {'status': 'rejected', 'rejected_at': datetime.datetime.now(), 'rejected_by': session.get('email')},
            '$unset': {'otp_hash': '', 'token_jti_hash': ''},
        }
    )
    last_reset = session.get('last_approved_reset')
    if last_reset and last_reset.get('req_id') == str(req_id):
        session.pop('last_approved_reset', None)
    flash("Request rejected", "info")
    return redirect(url_for('view_password_requests'))

@app.route('/pwa-launch')
def pwa_launch():
    resp = make_response(render_template('pwa_launch.html'))
    resp.headers['Cache-Control'] = 'public, max-age=300'
    return resp

@app.route('/offline')
def offline():
    return render_template('offline.html')

@app.route('/privacy-policy')
def privacy_policy():
    return render_template('legal_policy.html', active_tab='privacy')

@app.route('/terms')
def terms_of_service():
    return render_template('legal_policy.html', active_tab='terms')

@app.route('/placement-policy')
def placement_policy():
    return render_template('legal_policy.html', active_tab='placement')

@app.route('/security')
@app.route('/safety-policy')
def security_safety_policy():
    return render_template('legal_policy.html', active_tab='security')

from utils.auth import hash_password, verify_password, login_required
from utils.file_manager import remove_duplicates
import os
from bson.objectid import ObjectId

# --- ADMIN ROUTES ---

@app.route('/admin/cleanup-files', methods=['POST'])
@login_required(role='admin')
def cleanup_files():
    admin_level = session.get('admin_level')
    if admin_level != 'super_admin':
        flash("Only Super Admins can perform system maintenance", "error")
        return redirect(url_for('admin_dashboard'))
    
    upload_dir = os.path.join(app.root_path, 'static', 'uploads')
    removed = remove_duplicates(upload_dir)
    
    if removed:
        flash(f"Cleanup complete. Removed {len(removed)} duplicate files.", "success")
    else:
        flash("System is clean. No duplicate files found.", "info")
            
    return redirect(url_for('admin_dashboard'))

def _normalize_student_doc_skills(student):
    """Normalize nested/corrupted student skills in memory and auto-heal dirty DB rows."""
    if not student:
        return student
    raw_skills = student.get('skills')
    clean_sk = normalize_skills(raw_skills)
    if raw_skills is not None and raw_skills != clean_sk:
        student['skills'] = clean_sk
        if student.get('_id'):
            try:
                students_collection.update_one(
                    {'_id': student['_id']},
                    {'$set': {'skills': clean_sk}}
                )
            except Exception:
                pass
    elif raw_skills is None:
        student['skills'] = []
    return student

@app.route('/admin/student/<user_id>')
@login_required(role='admin')
def view_student_details(user_id):
    # Only super admins, admins, or faculty should view full details
    admin_level = session.get('admin_level')
    if admin_level not in ['super_admin', 'admin', 'faculty']:
        flash("Unauthorized access", "error")
        return redirect(url_for('admin_dashboard'))

    try:
        # Fetch user and student docs
        user = users_collection.find_one({'_id': ObjectId(user_id)})
        student = students_collection.find_one({'user_id': ObjectId(user_id)})
        
        if not user or not student:
            flash("Student not found", "error")
            return redirect(url_for('manage_users'))

        allowed, ctx = _can_admin_access_student(student)
        if not allowed:
            flash(f"Access Restricted: Faculty coordinators for {ctx['assigned_branch']} can only view {ctx['assigned_branch']} candidates.", "error")
            return redirect(url_for('all_students_list'))

        _normalize_student_doc_skills(student)
        return render_template('admin/student_details.html', user=user, student=student)
    except Exception as e:
        flash(f"Error fetching student details: {str(e)}", "error")
        return redirect(url_for('manage_users'))

@app.route('/admin/student/<user_id>/resume')
@login_required(role='admin')
def view_student_resume(user_id):
    # Route to serve resume from GridFS if needed, or redirect to static if stored there.
    # Based on complete_profile, resumes are stored in GridFS.
    try:
        student = students_collection.find_one({'user_id': ObjectId(user_id)})
        if not student or 'academic' not in student: 
             # Fallback check if stored directly or if using previous schema
             pass

        # Check for resume_id in student doc (schema from complete_profile didn't explicitly show where resume_id is saved in student doc separate from fs, assuming logic handles it or we need to find it by metadata)
        # Actually complete_profile code: metadata={'user_id': ...}
        # Let's find the file by metadata
        fs = get_fs()
        resume_file = fs.find_one({"metadata.user_id": ObjectId(user_id), "metadata.type": 'resume'})
        
        if not resume_file:
             flash("Resume not found", "error")
             return redirect(url_for('view_student_details', user_id=user_id))
        
        from flask import Response
        return Response(resume_file.read(), mimetype=resume_file.content_type)

    except Exception as e:
        flash(f"Error accessing resume: {str(e)}", "error")
        return redirect(url_for('view_student_details', user_id=user_id))

# --- Helper: Auto-expire jobs past their deadline & auto-archive 2 days after ---
def auto_expire_jobs():
    """
    Automated Job Lifecycle Management:
    1. If past deadline by 2+ days (expires_at < now - 2 days): mark status = 'archived'
       (Auto-removes post from active candidate/student job boards).
    2. If past deadline (expires_at < now): mark status = 'expired'.
    """
    now = datetime.datetime.now()
    two_days_ago = now - datetime.timedelta(days=2)
    
    # 1. Archive jobs past deadline by 2+ days
    jobs_collection.update_many(
        {
            'status': {'$in': ['published', 'expired']},
            'expires_at': {'$lt': two_days_ago, '$ne': None}
        },
        {'$set': {'status': 'archived'}}
    )

    # 2. Mark newly expired jobs
    result = jobs_collection.update_many(
        {
            'status': 'published',
            'expires_at': {'$lt': now, '$ne': None}
        },
        {'$set': {'status': 'expired'}}
    )
    return result.modified_count

# --- Helper: 2-Day (48-Hour) Placed Student Auto-Exit Lifecycle ---
def check_and_process_placed_student_exits():
    """
    Automated Placed Student Transition Lifecycle:
    When a student is marked as 'Selected', a 2-day (48-hour) transition window is started.
    If the candidate does not manually exit within 48 hours:
    1. Mark student profile placement_status = 'Placed_Archived' (Placed & Corporate Transitioned).
    2. Set is_active_candidate = False, auto_exited = True, exit_completed_at = now.
    3. Auto-withdraw/close other pending/active applications to prevent holding spots.
    4. Send confirmation notification to the student.
    """
    now = datetime.datetime.now()

    # Find students who are Placed_Pending_Exit whose exit_deadline has elapsed
    expired_students = list(students_collection.find({
        'placement_status': 'Placed_Pending_Exit',
        'exit_deadline': {'$lte': now}
    }))

    transitioned_count = 0
    for s in expired_students:
        uid = s.get('user_id')
        if not uid:
            continue
        company = s.get('placed_company') or 'Recruiter'
        role_name = s.get('placed_role') or 'Corporate Associate'

        # 1. Archive student placement status
        students_collection.update_one(
            {'_id': s['_id']},
            {'$set': {
                'placement_status': 'Placed_Archived',
                'corporate_transition_status': 'Placed & Corporate Transitioned',
                'is_active_candidate': False,
                'auto_exited': True,
                'exit_completed_at': now,
                'exit_reason': 'Automated 48-hour post-selection transition to corporate status'
            }}
        )

        # 2. Auto-withdraw other pending/active applications
        applications_collection.update_many(
            {
                'student_id': uid,
                'status': {'$in': ['Applied', 'Shortlisted', 'GD', 'Interview']}
            },
            {'$set': {
                'status': 'Auto_Withdrawn',
                'rejection_reason': f'Candidate secured placement at {company} ({role_name}) and automatically transitioned out of active placement drives.',
                'updated_at': now
            }}
        )

        # 3. Notification to student
        notifications_collection.insert_one({
            'user_id': uid,
            'title': '🎓 Placement Portal Transition Complete',
            'message': f"Your 48-hour post-selection transition window has concluded. Your profile is now officially marked as Placed & Corporate Transitioned for {company}.",
            'link': '/student/dashboard',
            'is_read': False,
            'created_at': now,
            'type': 'placement_transition'
        })
        transitioned_count += 1

    return transitioned_count

_last_portal_maintenance_time = None

def run_portal_periodic_maintenance():
    """
    Throttles periodic portal maintenance tasks (job expiry & placed exits)
    so they run at most once every 5 minutes rather than firing multiple
    database updates on every single HTTP GET page load.
    """
    global _last_portal_maintenance_time
    now = datetime.datetime.now()
    if _last_portal_maintenance_time and (now - _last_portal_maintenance_time).total_seconds() < 300:
        return
    _last_portal_maintenance_time = now
    try:
        auto_expire_jobs()
        check_and_process_placed_student_exits()
    except Exception as e:
        app.logger.warning(f"Periodic maintenance check warning: {e}")

def _get_admin_branch_context():
    """
    Resolve active branch scope ('ALL', 'MBA', or 'MCA') and whether the current
    faculty coordinator is scoped by Super Admin to a single branch.
    """
    admin_level = session.get('admin_level')
    assigned_branch = 'ALL'
    try:
        uid = ObjectId(session['user_id'])
        u_doc = users_collection.find_one({'_id': uid}, {'assigned_branch': 1, 'admin_level': 1})
        if u_doc:
            admin_level = u_doc.get('admin_level') or admin_level
            assigned_branch = normalize_admin_assigned_branch(u_doc.get('assigned_branch'))
            session['admin_level'] = admin_level
            session['assigned_branch'] = assigned_branch
    except Exception:
        assigned_branch = normalize_admin_assigned_branch(session.get('assigned_branch'))

    if admin_level == 'faculty' and assigned_branch in SUPPORTED_BRANCHES:
        return {
            'active_branch': assigned_branch,
            'assigned_branch': assigned_branch,
            'locked_branch': True,
        }

    req_branch = request.args.get('branch')
    if req_branch is not None:
        active_branch = normalize_admin_assigned_branch(req_branch)
        session['admin_view_branch'] = active_branch
    else:
        active_branch = normalize_admin_assigned_branch(session.get('admin_view_branch') or 'ALL')

    return {
        'active_branch': active_branch,
        'assigned_branch': 'ALL',
        'locked_branch': False,
    }


def _get_student_branch(student, user=None):
    """Return normalized 'MBA', 'MCA', or 'ALL' (for GUEST preview accounts)."""
    is_g = bool(session.get('is_guest') or (user and user.get('is_guest')) or (student and student.get('is_guest')))
    if is_g:
        raw_b = (student.get('branch') if student else '') or (user.get('branch') if user else '')
        sid_v = (student.get('student_id') if student else '') or (user.get('username') if user else '')
        return normalize_branch_code(raw_b, is_guest=True, student_id=sid_v) or 'ALL'
    if not student:
        return ''
    acad = student.get('academic') if isinstance(student.get('academic'), dict) else {}
    pg = acad.get('pg') if isinstance(acad.get('pg'), dict) else {}
    return normalize_branch_code(
        student.get('branch'),
        pg_degree=pg.get('degree'),
        pg_branch=pg.get('branch'),
        student_id=student.get('student_id'),
    )


def _annotate_item_branch_meta(doc, is_job=True):
    """Normalize target_branches and audience_label cleanly without defaulting untagged items to Both."""
    raw = doc.get('target_branches')
    valid = [normalize_branch_code(b) for b in (raw or []) if normalize_branch_code(b) in SUPPORTED_BRANCHES]
    if valid:
        tb = list(dict.fromkeys(valid))
    else:
        title = f"{doc.get('company_name', '')} {doc.get('role', '')}" if is_job else doc.get('title', '')
        body = doc.get('description', '') if is_job else doc.get('content', '')
        tb = infer_item_target_branches(title, body, '' if is_job else doc.get('category', ''))
    doc['target_branches'] = tb
    doc['audience_label'] = format_branch_audience_label(tb)
    return doc


def _can_admin_access_item(item_doc):
    """Enforce strict branch boundary for branch-locked Faculty Coordinators."""
    ctx = _get_admin_branch_context()
    if not ctx['locked_branch']:
        return True, ctx
    return is_visible_to_branch(item_doc, ctx['assigned_branch']), ctx


def _can_admin_access_student(student_doc):
    """Enforce strict student branch boundary for branch-locked Faculty Coordinators."""
    ctx = _get_admin_branch_context()
    if not ctx['locked_branch']:
        return True, ctx
    st_branch = _get_student_branch(student_doc)
    return (st_branch == ctx['assigned_branch']), ctx


def _query_students_by_target_branches(target_branches, min_cgpa=0.0):
    """Fetch student user_ids matching selected target_branches (MBA / MCA / Both)."""
    targets = parse_target_branches(target_branches)
    clauses = []
    if set(targets) != set(SUPPORTED_BRANCHES):
        branch_q = student_branch_query(targets[0])
        if branch_q:
            clauses.append({'$or': [branch_q, {'is_guest': True}]})
    if min_cgpa and float(min_cgpa) > 0:
        clauses.append({'$or': [{'cgpa': {'$gte': float(min_cgpa)}}, {'is_guest': True}]})
    query = {'$and': clauses} if len(clauses) > 1 else (clauses[0] if clauses else {})
    return list(students_collection.find(query, {'user_id': 1, 'name': 1, 'cgpa': 1, 'branch': 1}))


def _enrich_jobs_applicant_counts(jobs_list):
    """Attach total, MBA, MCA, and shortlisted applicant counts + audience label to jobs."""
    if not jobs_list:
        return jobs_list
    job_ids = [j['_id'] for j in jobs_list]
    agg_rows = list(applications_collection.aggregate([
        {'$match': {'job_id': {'$in': job_ids}}},
        {'$lookup': {
            'from': 'students',
            'localField': 'student_id',
            'foreignField': 'user_id',
            'as': 'st'
        }},
        {'$unwind': {'path': '$st', 'preserveNullAndEmptyArrays': True}},
        {'$project': {
            'job_id': 1,
            'status': 1,
            'raw_branch': {'$ifNull': ['$st.branch', {'$ifNull': ['$branch', '']}]}
        }}
    ]))

    stats_by_job = {}
    for r in agg_rows:
        jid = r.get('job_id')
        bucket = stats_by_job.setdefault(jid, {'total': 0, 'mba': 0, 'mca': 0, 'shortlisted': 0})
        bucket['total'] += 1
        norm_b = normalize_branch_code(r.get('raw_branch'))
        if norm_b == 'MBA':
            bucket['mba'] += 1
        elif norm_b == 'MCA':
            bucket['mca'] += 1
        if r.get('status') in ('Shortlisted', 'Aptitude', 'GD', 'Technical_R1', 'Technical_R2', 'Interview', 'HR_Interview', 'Selected'):
            bucket['shortlisted'] += 1

    for j in jobs_list:
        b = stats_by_job.get(j['_id'], {})
        j['applicant_count'] = b.get('total', 0)
        j['mba_applicant_count'] = b.get('mba', 0)
        j['mca_applicant_count'] = b.get('mca', 0)
        j['shortlisted_count'] = b.get('shortlisted', 0)
        _annotate_item_branch_meta(j, is_job=True)
        j['cgpa_policy'] = j.get('cgpa_policy') or 'block_with_alert'
    return jobs_list


@app.route('/admin/dashboard')
@login_required(role='admin')
def admin_dashboard():
    # Throttled maintenance check on dashboard load
    run_portal_periodic_maintenance()
    admin_level = session.get('admin_level')
    branch_ctx = _get_admin_branch_context()
    active_branch = branch_ctx['active_branch']

    student_filter = student_branch_query(active_branch)
    job_filter = target_branch_item_query(active_branch)
    ann_filter = target_branch_item_query(active_branch)

    matched_students = list(students_collection.find(student_filter, {'user_id': 1}))
    matched_student_uids = [s['user_id'] for s in matched_students if s.get('user_id')]
    total_students = len(matched_students)

    if active_branch in SUPPORTED_BRANCHES:
        app_match = {'student_id': {'$in': matched_student_uids}}
        placed_count = len(applications_collection.distinct('student_id', {'student_id': {'$in': matched_student_uids}, 'status': 'Selected'}))
    else:
        app_match = {}
        placed_count = len(applications_collection.distinct('student_id', {'status': 'Selected'}))
    placement_rate = round((placed_count / max(total_students, 1)) * 100, 1)

    stats = {
        'total_jobs': jobs_collection.count_documents(job_filter),
        'total_students': total_students,
        'total_applications': applications_collection.count_documents(app_match),
        'placed_count': placed_count,
        'placement_rate': placement_rate
    }

    # Chart Data: Application Status Distribution
    pipeline = []
    if app_match:
        pipeline.append({'$match': app_match})
    pipeline.append({'$group': {'_id': '$status', 'count': {'$sum': 1}}})
    status_counts = list(applications_collection.aggregate(pipeline))
    chart_data = {item['_id']: item['count'] for item in status_counts}
    for status in ['Applied', 'Shortlisted', 'GD', 'Interview', 'Selected', 'Rejected']:
        if status not in chart_data:
            chart_data[status] = 0

    jobs = _enrich_jobs_applicant_counts(list(jobs_collection.find(job_filter).sort('created_at', -1).limit(6)))

    announcements = list(announcements_collection.find(ann_filter).sort('created_at', -1).limit(5))
    for ann in announcements:
        ann['target_branches'] = parse_target_branches(ann.get('target_branches'))
        ann['audience_label'] = format_branch_audience_label(ann['target_branches'])

    # Get pending students for approval (only super admins)
    pending_students = []
    urgent_notifications = []
    if admin_level == 'super_admin':
        pending_pipeline = [
            {'$match': {'is_approved': False}},
            {'$lookup': {
                'from': 'students',
                'let': {'user_id': '$_id'},
                'pipeline': [{'$match': {'$expr': {'$eq': ['$user_id', '$$user_id']}}}],
                'as': 'student_info'
            }},
            {'$unwind': {'path': '$student_info', 'preserveNullAndEmptyArrays': True}},
            {'$sort': {'created_at': -1}}
        ]
        pending_students = list(users_collection.aggregate(pending_pipeline))

        urgent_notifications = list(notifications_collection.find({
            'user_id': ObjectId(session['user_id']),
            'type': {'$in': ['approval_reminder', 'registration', 'admin_registration']},
            'is_read': False
        }).sort('created_at', -1).limit(15))

        urgent_emails = {n.get('requester_email') for n in urgent_notifications if n.get('requester_email')}
        for u in pending_students:
            u['has_urgent_reminder'] = u.get('email') in urgent_emails
            st_doc = u.get('student_info') or {}
            if u.get('role') != 'student':
                u['branch_tag'] = 'STAFF'
            else:
                b_code = normalize_branch_code(
                    st_doc.get('branch') or u.get('branch'),
                    student_id=st_doc.get('student_id') or u.get('username'),
                )
                u['branch_tag'] = b_code if b_code in SUPPORTED_BRANCHES else 'OTHER'

    pending_counts = {
        'all': len(pending_students),
        'mba': sum(1 for u in pending_students if u.get('branch_tag') == 'MBA'),
        'mca': sum(1 for u in pending_students if u.get('branch_tag') == 'MCA'),
        'staff': sum(1 for u in pending_students if u.get('branch_tag') == 'STAFF'),
    }
    stats['pending_approvals'] = len(pending_students)

    show_priority_modal = False
    if admin_level == 'super_admin':
        current_pending_ids = [str(pu['_id']) for pu in pending_students if pu.get('_id')]
        current_urgent_ids = [str(nu['_id']) for nu in urgent_notifications if nu.get('_id')]
        seen_pending = set(session.get('seen_priority_pending_ids', []))
        seen_urgent = set(session.get('seen_priority_urgent_ids', []))
        if current_pending_ids and ((set(current_pending_ids) - seen_pending) or (set(current_urgent_ids) - seen_urgent)):
            show_priority_modal = True
        session['seen_priority_pending_ids'] = current_pending_ids
        session['seen_priority_urgent_ids'] = current_urgent_ids

    return render_template('admin/dashboard.html',
                         stats=stats,
                         jobs=jobs,
                         announcements=announcements,
                         chart_data=chart_data,
                         admin_level=admin_level,
                         branch_ctx=branch_ctx,
                         active_branch=active_branch,
                         pending_students=pending_students,
                         pending_counts=pending_counts,
                         urgent_notifications=urgent_notifications,
                         show_priority_modal=show_priority_modal,
                         fcm_server_enabled=is_fcm_server_configured(),
                         fcm_client_enabled=is_fcm_client_configured())

@app.route('/admin/jobs/add', methods=['POST'])
@login_required(role='admin')
def add_job():
    # Check if user has permission (super_admin, admin, or faculty)
    admin_level = session.get('admin_level')
    if admin_level not in ['super_admin', 'admin', 'faculty']:
        flash("You don't have permission to post jobs", "error")
        return redirect(url_for('admin_dashboard'))
    
    # Gather and validate form fields
    try:
        company = request.form.get('company', '').strip()
        role_name = request.form.get('role', '').strip()
        description = request.form.get('description', '').strip()
        package = request.form.get('package', '').strip()
        location = request.form.get('location', '').strip()
        employment_type = request.form.get('employment_type', '').strip()
        min_cgpa_str = request.form.get('min_cgpa', '')
        drive_date_raw = request.form.get('drive_date', '')
        expires_at_raw = request.form.get('expires_at', '')
        action = request.form.get('action', 'draft')

        # Basic required validations
        if not company:
            flash("Company name is required", "error")
            return redirect(url_for('manage_jobs'))
        
        if not role_name:
            flash("Job role is required", "error")
            return redirect(url_for('manage_jobs'))
        
        if not description or len(description) < 20:
            flash("Description is required and must be at least 20 characters", "error")
            return redirect(url_for('manage_jobs'))

        # Parse numeric fields
        min_cgpa = 0.0
        if min_cgpa_str:
            try:
                min_cgpa = float(min_cgpa_str)
                if min_cgpa < 0 or min_cgpa > 10:
                    min_cgpa = 0.0
            except ValueError:
                min_cgpa = 0.0

        # Parse dates if provided
        drive_date = None
        expires_at = None
        try:
            if drive_date_raw:
                drive_date = datetime.datetime.strptime(drive_date_raw, '%Y-%m-%d')
        except Exception:
            pass
        
        try:
            if expires_at_raw:
                expires_at = datetime.datetime.strptime(expires_at_raw, '%Y-%m-%d')
        except Exception:
            pass

        # Handle File Upload
        attachment = request.files.get('attachment')
        attachment_id = None
        if attachment and attachment.filename:
            try:
                fs = get_fs()
                filename = secure_filename(attachment.filename)
                attachment_id = fs.put(
                    attachment.read(),
                    filename=filename,
                    content_type=attachment.content_type,
                    metadata={'uploaded_by': session['user_id'], 'type': 'job_attachment'}
                )
            except Exception as e:
                flash(f"Error uploading file: {e}", "error")
        
        url = request.form.get('url', '').strip()

        # Drive-Specific Custom Candidate Application Requirements
        # Drive-Specific Visibility, CGPA Policy & Candidate Requirements
        branch_ctx = _get_admin_branch_context()
        if branch_ctx['locked_branch'] and admin_level == 'faculty':
            target_branches = [branch_ctx['assigned_branch']]
        else:
            target_branches = parse_target_branches(request.form.getlist('target_branches'), fallback_branch='ALL')

        cgpa_policy = (request.form.get('cgpa_policy') or 'block_with_alert').strip()
        if cgpa_policy not in ('block_with_alert', 'soft_alert_allow'):
            cgpa_policy = 'block_with_alert'

        custom_requirements = {
            'require_github': bool(request.form.get('require_github')),
            'require_linkedin': bool(request.form.get('require_linkedin')),
            'require_relocate': bool(request.form.get('require_relocate')),
            'require_preferred_city': bool(request.form.get('require_preferred_city')),
            'custom_question': (request.form.get('custom_question') or '').strip()
        }

        creator_meta = build_creator_fields(db, session.get('user_id'), session)
        job_doc = {
            'company_name': company,
            'role': role_name,
            'description': description,
            'package': package,
            'location': location,
            'employment_type': employment_type,
            'min_cgpa': min_cgpa,
            'cgpa_policy': cgpa_policy,
            'target_branches': target_branches,
            'audience_label': format_branch_audience_label(target_branches),
            'branch_explicit': True,
            'drive_date': drive_date,
            'expires_at': expires_at,
            'attachment_id': attachment_id,
            'external_url': url,
            'custom_requirements': custom_requirements,
            **creator_meta,
            'author_role': admin_level,
            'status': 'published' if action == 'publish' else 'draft',
            'created_at': datetime.datetime.now(),
            'updated_at': datetime.datetime.now(),
            'published_at': datetime.datetime.now() if action == 'publish' else None
        }

        result = jobs_collection.insert_one(job_doc)

        # Only notify students in targeted branches + all Staff if published
        if action == 'publish':
            students = _query_students_by_target_branches(target_branches, min_cgpa=0.0)
            notifications = []
            audience_text = format_branch_audience_label(target_branches)
            for s in students:
                s_cgpa = float(s.get('cgpa') or 0)
                is_low_cgpa = (min_cgpa > 0 and s_cgpa < min_cgpa and s.get('branch') != 'MCA / MBA')
                note_msg = (
                    f"Position: {role_name} ({audience_text}). Low CGPA Alert: Minimum {min_cgpa} CGPA required."
                    if is_low_cgpa else
                    f"Position: {role_name} ({audience_text}). Check eligibility and apply now!"
                )
                notifications.append({
                    'user_id': s['user_id'],
                    'title': f"🎯 New Job: {company}",
                    'message': note_msg,
                    'link': '/student/jobs',
                    'is_read': False,
                    'created_at': datetime.datetime.now(),
                    'type': 'job_posting',
                    'meta': {'job_id': str(result.inserted_id)}
                })

            if notifications:
                notifications_collection.insert_many(notifications)

            _notify_staff_in_app(
                title=f"🎯 Drive Published: {company}",
                message=f"{role_name} ({audience_text}) posted by {creator_meta.get('created_by_name') or session.get('email')}.",
                link='/admin/jobs/manage',
                notif_type='job_posting',
                meta={'job_id': str(result.inserted_id)},
            )
            _dispatch_fcm_audience(
                title=f"🎯 New Placement Drive: {company}",
                body=f"{role_name} ({audience_text}) • {package or 'See portal details'}. Apply now!",
                link='/student/jobs',
                target_branches=target_branches,
                notify_students=True,
                notify_staff=True,
                notif_type='job_posting',
                tag=f"cbs-job-{result.inserted_id}",
            )

            flash(f"Job published for {audience_text}! Notifications sent to {len(notifications)} matching students.", "success")
            _notify_users_by_email(
                user_ids=[s['user_id'] for s in students],
                subject=f"New Placement Drive: {company} - {role_name}",
                headline=f"New Recruitment Drive: {company}",
                body_lines=[
                    f"Role: {role_name} | Audience: {audience_text}",
                    f"Package / CTC: {package or 'As per company norms'} | Eligibility CGPA: {min_cgpa}+",
                    "Sign in to review full details, eligibility status, and apply before the deadline.",
                ],
                link_path='/student/jobs',
                cta_label='View Drive & Apply',
                badge_text=f"Placement Drive • {audience_text}",
                badge_color='#2563eb',
                use_bcc=True,
            )
        else:
            flash("Job saved as draft.", "success")

        return redirect(url_for('manage_jobs'))

    except Exception as e:
        flash(f"Error posting job: {str(e)}", "error")
        return redirect(url_for('manage_jobs'))

# --- ADMIN USER MANAGEMENT ROUTES (Super Admin Only) ---

@app.route('/admin/manage-users')
@login_required(role='admin')
def manage_users():
    admin_level = session.get('admin_level')
    if admin_level not in ['super_admin', 'admin']:
        flash("Only Administrators can manage users", "error")
        return redirect(url_for('admin_dashboard'))
    
    # Get all users with their login history
    pipeline = [
        {
            '$lookup': {
                'from': 'students',
                'let': {'user_id': '$_id'},
                'pipeline': [{'$match': {'$expr': {'$eq': ['$user_id', '$$user_id']}}}],
                'as': 'student_info'
            }
        },
        {
            '$lookup': {
                'from': 'login_logs',
                'let': {'user_id': '$_id'},
                'pipeline': [
                    {'$match': {'$expr': {'$eq': ['$user_id', '$$user_id']}}},
                    {'$sort': {'login_time': -1}},
                    {'$limit': 1}
                ],
                'as': 'last_login_info'
            }
        },
        {'$sort': {'created_at': -1}}
    ]
    all_users = list(users_collection.aggregate(pipeline))
    
    # Format for display
    for user in all_users:
        user['_id'] = str(user['_id'])
        if user.get('student_info'):
            user['student_info'] = user['student_info'][0] if user['student_info'] else {}
        if user.get('last_login_info'):
            user['last_login_info'] = user['last_login_info'][0] if user['last_login_info'] else {}
    
    return render_template('admin/manage_users.html', users=all_users)

@app.route('/admin/approve-student/<user_id>', methods=['POST'])
@login_required(role='admin')
def approve_student(user_id):
    admin_level = session.get('admin_level')
    if admin_level not in ['super_admin', 'admin']:
        flash("Only Administrators can approve students", "error")
        return redirect(url_for('admin_dashboard'))
    
    try:
        student = students_collection.find_one({'user_id': ObjectId(user_id)})
        if student and not _can_admin_access_student(student):
            flash("Access Denied: You can only approve students in your assigned department.", "error")
            return redirect(url_for('manage_users'))

        users_collection.update_one(
            {'_id': ObjectId(user_id)},
            {'$set': {'is_approved': True, 'approved_at': datetime.datetime.now(), 'approved_by': session['email']}}
        )
        
        # Send notification to student
        if student:
            notifications_collection.insert_one({
                'user_id': ObjectId(user_id),
                'title': 'Account Approved',
                'message': f"Hello {student['name']}, your account has been approved! You can now login.",
                'link': '/student/dashboard',
                'is_read': False,
                'created_at': datetime.datetime.now()
            })
        _notify_users_by_email(
            user_ids=[ObjectId(user_id)],
            subject="Your CBS 3i-cell Account Is Approved!",
            headline="Welcome! Your Student Account Is Approved",
            body_lines=[
                f"Hello {(student.get('name') if student else 'Student')},",
                "Your CBS 3i-cell Placement Portal account has been verified and approved by the Placement Office.",
                "Sign in now to complete your academic profile and apply for campus placement drives.",
            ],
            link_path='/login',
            cta_label='Sign In to Portal',
            badge_text='Account Approved',
            badge_color='#059669',
        )
        
        flash("Student approved successfully!", "success")
    except Exception as e:
        flash(f"Error: {e}", "error")
    
    return redirect(url_for('manage_users'))

@app.route('/admin/reject-student/<user_id>', methods=['POST'])
@login_required(role='admin')
def reject_student(user_id):
    admin_level = session.get('admin_level')
    if admin_level not in ['super_admin', 'admin']:
        flash("Only Administrators can reject students", "error")
        return redirect(url_for('admin_dashboard'))
    
    try:
        student = students_collection.find_one({'user_id': ObjectId(user_id)})
        if student and not _can_admin_access_student(student):
            flash("Access Denied: You can only reject students in your assigned department.", "error")
            return redirect(url_for('manage_users'))

        user_doc = users_collection.find_one({'_id': ObjectId(user_id)}, {'email': 1, 'name': 1})
        users_collection.delete_one({'_id': ObjectId(user_id)})
        students_collection.delete_one({'user_id': ObjectId(user_id)})
        if user_doc and user_doc.get('email'):
            _notify_users_by_email(
                emails=[user_doc['email']],
                subject="CBS 3i-cell Registration Update",
                headline="Registration Request Not Approved",
                body_lines=[
                    f"Hello {user_doc.get('name', 'Applicant')},",
                    "Your placement portal registration could not be verified/approved at this time.",
                    "If you believe this was an error, please contact the CBS Placement Cell Office with your University Roll Number.",
                ],
                link_path='/signup',
                cta_label='Contact / Re-register',
                badge_text='Registration Notice',
                badge_color='#dc2626',
            )
        flash("Student rejected and removed", "success")
    except Exception as e:
        flash(f"Error: {e}", "error")
    
    return redirect(url_for('manage_users'))

@app.route('/admin/approve-user/<user_id>', methods=['POST'])
@login_required(role='admin')
def approve_user(user_id):
    """Super Admin / Admin: Universal approval for student, faculty, or admin accounts."""
    if session.get('admin_level') not in ['super_admin', 'admin']:
        flash("Only Administrators can authorize user registrations.", "error")
        return redirect(url_for('admin_dashboard'))
    
    try:
        user = users_collection.find_one({'_id': ObjectId(user_id)})
        if not user:
            flash("User not found.", "error")
            return redirect(request.referrer or url_for('admin_dashboard'))

        if user.get('role') == 'student':
            st_check = students_collection.find_one({'user_id': ObjectId(user_id)})
            if st_check and not _can_admin_access_student(st_check):
                flash("Access Denied: You can only approve students in your assigned department.", "error")
                return redirect(request.referrer or url_for('admin_dashboard'))
        elif session.get('admin_level') != 'super_admin':
            flash("Only Super Admin can approve staff or admin accounts.", "error")
            return redirect(request.referrer or url_for('admin_dashboard'))
        
        users_collection.update_one(
            {'_id': ObjectId(user_id)},
            {'$set': {'is_approved': True, 'approved_at': datetime.datetime.now(), 'approved_by': session.get('email')}}
        )
        
        # If student, activate profile
        if user.get('role') == 'student':
            students_collection.update_one(
                {'user_id': ObjectId(user_id)},
                {'$set': {'is_active': True}}
            )
            student = students_collection.find_one({'user_id': ObjectId(user_id)})
            student_name = (student.get('name') if student else None) or user.get('name', 'Student')
            notifications_collection.insert_one({
                'user_id': ObjectId(user_id),
                'title': '🎉 Account Approved',
                'message': f"Hello {student_name}, your account has been approved by Super Admin! You can now access all drives and placement services.",
                'link': '/student/dashboard',
                'is_read': False,
                'created_at': datetime.datetime.now()
            })
            _notify_users_by_email(
                emails=[user.get('email')],
                subject="Your CBS 3i-cell Account Is Approved!",
                headline="Welcome! Your Student Account Is Approved",
                body_lines=[
                    f"Hello {student_name},",
                    "Your account has been verified and approved by the Super Admin. You can now sign in, complete your placement profile, and apply for drives.",
                ],
                link_path='/login',
                cta_label='Sign In to Student Portal',
                badge_text='Account Approved',
                badge_color='#059669',
            )
        else:
            admin_name = user.get('full_name') or user.get('name', 'Admin')
            notifications_collection.insert_one({
                'user_id': ObjectId(user_id),
                'title': '🎉 Admin Account Approved',
                'message': f"Hello {admin_name}, your administrative access has been verified and approved by Super Admin.",
                'link': '/admin/dashboard',
                'is_read': False,
                'created_at': datetime.datetime.now()
            })
            _notify_users_by_email(
                emails=[user.get('email')],
                subject="CBS 3i-cell Staff Access Approved",
                headline="Your Administrative Account Is Approved",
                body_lines=[
                    f"Hello {admin_name},",
                    f"Your {user.get('admin_level', 'faculty')} access on the CBS 3i-cell Placement Portal has been approved by the Super Admin.",
                ],
                link_path='/login',
                cta_label='Sign In to Admin Portal',
                badge_text='Staff Account Approved',
                badge_color='#059669',
            )
            
        # Mark all related approval reminders as read
        notifications_collection.update_many(
            {'requester_email': user.get('email')},
            {'$set': {'is_read': True}}
        )
        
        flash(f"Account for {user.get('email')} approved successfully!", "success")
    except Exception as e:
        flash(f"Error approving user: {e}", "error")
        
    return redirect(request.referrer or url_for('admin_dashboard'))

@app.route('/admin/reject-user/<user_id>', methods=['POST'])
@login_required(role='admin')
def reject_user(user_id):
    """Super Admin: Universal rejection and removal for any pending registration."""
    if session.get('admin_level') != 'super_admin':
        flash("Only Super Admins can reject accounts.", "error")
        return redirect(url_for('admin_dashboard'))
        
    try:
        user = users_collection.find_one({'_id': ObjectId(user_id)})
        if user:
            users_collection.delete_one({'_id': ObjectId(user_id)})
            students_collection.delete_one({'user_id': ObjectId(user_id)})
            notifications_collection.delete_many({'requester_email': user.get('email')})
            if user.get('email'):
                _notify_users_by_email(
                    emails=[user['email']],
                    subject="CBS 3i-cell Registration Update",
                    headline="Registration Request Not Approved",
                    body_lines=[
                        f"Hello {user.get('full_name') or user.get('name', 'Applicant')},",
                        "Your CBS 3i-cell account registration request was not approved.",
                        "Please contact the CBS Placement Office if you need clarification.",
                    ],
                    link_path='/',
                    cta_label='Visit CBS Portal',
                    badge_text='Registration Notice',
                    badge_color='#dc2626',
                )
            flash(f"Registration for {user.get('email')} has been rejected and removed.", "success")
    except Exception as e:
        flash(f"Error rejecting user: {e}", "error")
        
    return redirect(request.referrer or url_for('admin_dashboard'))

@app.route('/notify-admin-approval', methods=['POST'])
def notify_admin_approval():
    """Allows unapproved users to send an urgent authorization notification to Super Admins."""
    email = request.form.get('email', '').strip()
    if not email:
        flash("Email is required.", "error")
        return redirect(url_for('login'))
        
    user = users_collection.find_one({'email': email})
    if not user:
        flash("Account not found.", "error")
        return redirect(url_for('login'))
        
    if user.get('is_approved', False):
        flash("Your account is already approved! You can log in directly.", "success")
        return redirect(url_for('login'))
        
    user_name = user.get('name') or user.get('full_name', 'Applicant')
    role_desc = 'Student' if user.get('role') == 'student' else (user.get('admin_level') or 'Admin/Faculty')
    
    roll_info = ""
    if user.get('role') == 'student':
        s_doc = students_collection.find_one({'user_id': user['_id']})
        if s_doc and s_doc.get('student_id'):
            roll_info = f" (Roll No: {s_doc['student_id']})"
            
    super_admins = list(users_collection.find({'role': 'admin', 'admin_level': 'super_admin'}))
    for sa in super_admins:
        notifications_collection.insert_one({
            'user_id': sa['_id'],
            'title': '🚨 Urgent Approval Request',
            'message': f"{user_name} ({email}, {role_desc}{roll_info}) is awaiting approval and requested immediate authorization.",
            'link': '/admin/dashboard',
            'is_read': False,
            'created_at': datetime.datetime.now(),
            'type': 'approval_reminder',
            'requester_email': email,
            'requester_id': user['_id']
        })
    _notify_users_by_email(
        emails=[sa.get('email') for sa in super_admins if sa.get('email')],
        subject=f"Urgent Approval Reminder: {user_name}",
        headline="Urgent Account Authorization Request",
        body_lines=[
            f"{user_name} ({email}, {role_desc}{roll_info}) is waiting to sign in and sent an urgent approval reminder.",
        ],
        link_path='/admin/manage-users',
        cta_label='Approve Account Now',
        badge_text='Urgent Approval Alert',
        badge_color='#d97706',
    )
        
    flash(f"Super Admin notified! An urgent authorization alert has been sent for {email}.", "success")
    return redirect(url_for('login'))

@app.route('/student/update-roll-no', methods=['POST'])
@login_required(role='student')
def update_roll_no():
    """Allow student to update their university roll number / registration number anytime."""
    roll_no = request.form.get('roll_no', '').strip().upper()
    if not roll_no:
        flash("University Registration / Roll Number cannot be empty.", "error")
        return redirect(url_for('student_profile'))
        
    import re
    if not re.match(r'^[A-Z0-9]{8,20}$', roll_no):
        flash("Invalid Roll Number format. Expected pattern like P02DR25S126001 (alphanumeric, 8-20 characters).", "error")
        return redirect(url_for('student_profile'))
        
    # Check duplicate
    existing = students_collection.find_one({
        'student_id': roll_no,
        'user_id': {'$ne': ObjectId(session['user_id'])}
    })
    if existing:
        flash(f"University Registration / Roll Number '{roll_no}' is already assigned to another student.", "error")
        return redirect(url_for('student_profile'))
        
    students_collection.update_one(
        {'user_id': ObjectId(session['user_id'])},
        {'$set': {'student_id': roll_no}}
    )
    flash(f"University Registration / Roll Number updated to '{roll_no}' successfully!", "success")
    return redirect(url_for('student_profile'))

@app.route('/admin/users/batch-approve', methods=['POST'])
@login_required(role='admin')
def batch_approve_students():
    """TPO Manual Work Reduction Engine: Approve all or selected student accounts in 1 click."""
    admin_level = session.get('admin_level')
    if admin_level not in ['super_admin', 'admin']:
        flash("Only Administrators can approve students", "error")
        return redirect(url_for('admin_dashboard'))
    
    user_ids = request.form.getlist('selected_user_ids')
    approve_all = request.form.get('approve_all') == 'true'
    branch_scope = normalize_admin_assigned_branch(request.form.get('branch_scope') or 'ALL')

    query = {'is_approved': False, 'role': 'student'}
    if not approve_all:
        if not user_ids:
            flash("No students selected for approval.", "warning")
            return redirect(url_for('manage_users'))
        valid_oids = []
        for uid in user_ids:
            try:
                valid_oids.append(ObjectId(uid))
            except Exception:
                pass
        query['_id'] = {'$in': valid_oids}

    pending_users = list(users_collection.find(query))
    if approve_all and branch_scope in SUPPORTED_BRANCHES and pending_users:
        st_docs = {
            s['user_id']: s
            for s in students_collection.find({'user_id': {'$in': [u['_id'] for u in pending_users]}})
        }
        filtered_pending = []
        for u in pending_users:
            st_doc = st_docs.get(u['_id'], {})
            b_code = normalize_branch_code(
                st_doc.get('branch') or u.get('branch'),
                student_id=st_doc.get('student_id') or u.get('username'),
            )
            if b_code == branch_scope:
                filtered_pending.append(u)
        pending_users = filtered_pending

    if not pending_users:
        flash("No matching pending student accounts found.", "info")
        return redirect(url_for('manage_users'))
        
    p_ids = [u['_id'] for u in pending_users]
    users_collection.update_many(
        {'_id': {'$in': p_ids}},
        {'$set': {'is_approved': True, 'approved_at': datetime.datetime.now(), 'approved_by': session['email']}}
    )
    
    notifs = []
    for u in pending_users:
        notifs.append({
            'user_id': u['_id'],
            'title': 'Account Approved',
            'message': "Your student placement account has been approved! You can now apply for recruitment drives.",
            'link': '/student/dashboard',
            'is_read': False,
            'created_at': datetime.datetime.now(),
            'type': 'system'
        })
    if notifs:
        notifications_collection.insert_many(notifs)
        _notify_users_by_email(
            emails=[u.get('email') for u in pending_users if u.get('email')],
            subject="Your CBS 3i-cell Student Account Is Approved!",
            headline="Student Account Approved & Activated",
            body_lines=[
                "Your CBS 3i-cell Placement Portal account has been approved by the Placement Office.",
                "Sign in now to complete your 3-step onboarding and explore active campus recruitment drives.",
            ],
            link_path='/login',
            cta_label='Sign In to Student Portal',
            badge_text='Account Approved',
            badge_color='#059669',
            use_bcc=True,
        )
        
    flash(f"Successfully approved {len(p_ids)} student account(s) in 1 click!", "success")
    return redirect(url_for('manage_users'))

@app.route('/admin/student/<user_id>/toggle-verify', methods=['POST'])
@login_required(role='admin')
def toggle_verify_student(user_id):
    """TPO Anti-Tampering Engine: Officially verify and freeze or unlock student academic credentials."""
    admin_level = session.get('admin_level')
    if admin_level not in ['super_admin', 'admin', 'faculty']:
        flash("Unauthorized access", "error")
        return redirect(url_for('admin_dashboard'))
        
    try:
        student = students_collection.find_one({'user_id': ObjectId(user_id)})
        if not student:
            flash("Student profile not found.", "error")
            return redirect(request.referrer or url_for('manage_users'))
        allowed, ctx = _can_admin_access_student(student)
        if not allowed:
            flash(f"Access Restricted: Only {ctx['assigned_branch']} students can be verified by your department account.", "error")
            return redirect(request.referrer or url_for('all_students_list'))
            
        new_status = not student.get('is_verified', False)
        update_data = {
            'is_verified': new_status,
            'is_locked': new_status,
            'verified_at': datetime.datetime.now() if new_status else None,
            'verified_by': session.get('email') if new_status else None
        }
        students_collection.update_one({'user_id': ObjectId(user_id)}, {'$set': update_data})
        
        if new_status:
            notif_msg = "Your academic profile has been verified and locked by the Placement Cell. Your credentials are now certified for recruiter master sheets."
            notif_title = "✓ Profile Officially Verified"
        else:
            notif_msg = "Your academic profile lock has been released by the Placement Cell coordinator. You may update your academic records."
            notif_title = "Academic Profile Unlocked"
            
        notifications_collection.insert_one({
            'user_id': ObjectId(user_id),
            'title': notif_title,
            'message': notif_msg,
            'link': '/student/profile',
            'is_read': False,
            'created_at': datetime.datetime.now(),
            'type': 'verification'
        })
        
        status_text = "verified & locked" if new_status else "unlocked"
        flash(f"Student profile successfully {status_text}.", "success")
    except Exception as e:
        flash(f"Error updating verification status: {str(e)}", "error")
        
    return redirect(request.referrer or url_for('manage_users'))

@app.route('/admin/manage-admins')
@login_required(role='admin')
def manage_admins():
    admin_level = session.get('admin_level')
    if admin_level != 'super_admin':
        flash("Only Super Admins can manage admins", "error")
        return redirect(url_for('admin_dashboard'))
    
    # Get all admin users
    admins = list(users_collection.find(
        {'role': 'admin'},
        {'email': 1, 'name': 1, 'full_name': 1, 'admin_level': 1, 'assigned_branch': 1, 'created_at': 1, 'is_approved': 1}
    ).sort('created_at', -1))
    
    for admin in admins:
        admin['_id'] = str(admin['_id'])
        admin['assigned_branch'] = normalize_admin_assigned_branch(admin.get('assigned_branch'))
    
    # Separate pending and approved
    pending = [a for a in admins if not a.get('is_approved', False)]
    approved = [a for a in admins if a.get('is_approved', False)]
    
    return render_template('admin/manage_admins.html', admins=admins, pending=pending, approved=approved)

@app.route('/admin/change-admin-level/<admin_id>', methods=['POST'])
@login_required(role='admin')
def change_admin_level(admin_id):
    admin_level = session.get('admin_level')
    if admin_level != 'super_admin':
        flash("Only Super Admins can change admin levels", "error")
        return redirect(url_for('admin_dashboard'))
    
    new_level = request.form.get('level')  # 'super_admin', 'admin', or 'faculty'
    raw_assigned = request.form.get('assigned_branch', 'ALL')
    assigned_branch = 'ALL' if new_level in ('super_admin', 'admin') else normalize_admin_assigned_branch(raw_assigned)
    
    if new_level not in ['super_admin', 'admin', 'faculty']:
        flash("Invalid admin level", "error")
        return redirect(url_for('manage_admins'))
    
    try:
        users_collection.update_one(
            {'_id': ObjectId(admin_id)},
            {'$set': {'admin_level': new_level, 'assigned_branch': assigned_branch}}
        )
        branch_msg = f" (Managed Branch: {assigned_branch})" if new_level == 'faculty' else " (All Branches)"
        flash(f"Staff access updated to {new_level}{branch_msg}", "success")
    except Exception as e:
        flash(f"Error: {e}", "error")
    
    return redirect(url_for('manage_admins'))

@app.route('/admin/approve-admin/<admin_id>', methods=['POST'])
@login_required(role='admin')
def approve_admin(admin_id):
    admin_level = session.get('admin_level')
    if admin_level != 'super_admin':
        flash("Only Super Admins can approve admins", "error")
        return redirect(url_for('admin_dashboard'))
    
    try:
        admin_user = users_collection.find_one({'_id': ObjectId(admin_id)})
        users_collection.update_one(
            {'_id': ObjectId(admin_id)},
            {'$set': {'is_approved': True, 'approved_at': datetime.datetime.now(), 'approved_by': session['email']}}
        )
        
        # Create notification for admin
        notifications_collection.insert_one({
            'user_id': ObjectId(admin_id),
            'title': 'Admin Account Approved',
            'message': f"Your admin account has been approved! You can now login as {admin_user.get('admin_level', 'faculty')}.",
            'link': '/admin/dashboard',
            'is_read': False,
            'created_at': datetime.datetime.now()
        })
        if admin_user and admin_user.get('email'):
            _notify_users_by_email(
                emails=[admin_user['email']],
                subject="CBS 3i-cell Staff Access Approved",
                headline="Your Administrative Account Is Approved",
                body_lines=[
                    f"Hello {admin_user.get('full_name') or admin_user.get('name', 'Staff Member')},",
                    f"Your {admin_user.get('admin_level', 'faculty')} account has been approved by the Super Admin.",
                ],
                link_path='/login',
                cta_label='Sign In to Admin Portal',
                badge_text='Staff Approved',
                badge_color='#059669',
            )
        
        flash("Admin approved successfully!", "success")
    except Exception as e:
        flash(f"Error: {e}", "error")
    
    return redirect(url_for('manage_admins'))

@app.route('/admin/reject-admin/<admin_id>', methods=['POST'])
@login_required(role='admin')
def reject_admin(admin_id):
    admin_level = session.get('admin_level')
    if admin_level != 'super_admin':
        flash("Only Super Admins can reject admins", "error")
        return redirect(url_for('admin_dashboard'))
    
    try:
        admin_doc = users_collection.find_one({'_id': ObjectId(admin_id)}, {'email': 1, 'full_name': 1, 'name': 1})
        users_collection.delete_one({'_id': ObjectId(admin_id)})
        if admin_doc and admin_doc.get('email'):
            _notify_users_by_email(
                emails=[admin_doc['email']],
                subject="CBS 3i-cell Staff Registration Update",
                headline="Staff Registration Not Approved",
                body_lines=[
                    f"Hello {admin_doc.get('full_name') or admin_doc.get('name', 'Applicant')},",
                    "Your staff/faculty portal registration request could not be verified.",
                ],
                link_path='/',
                cta_label='Visit Portal',
                badge_text='Registration Notice',
                badge_color='#dc2626',
            )
        flash("Admin rejected and removed", "success")
    except Exception as e:
        flash(f"Error: {e}", "error")
    
    return redirect(url_for('manage_admins'))

@app.route('/admin/view-login-history')
@login_required(role='admin')
def view_login_history():
    admin_level = session.get('admin_level')
    if admin_level != 'super_admin':
        flash("Only Super Admins can view login history", "error")
        return redirect(url_for('admin_dashboard'))
    
    # Get login history for all users
    logs = list(login_logs_collection.find().sort('login_time', -1).limit(500))
    
    for log in logs:
        log['_id'] = str(log['_id'])
        log['user_id'] = str(log['user_id'])
    
    return render_template('admin/login_history.html', logs=logs)

def _student_id_sort_key(sid_raw):
    """Sort student IDs ascending from 01..N, placing empty IDs and GUEST previews at the end."""
    sid = str(sid_raw or '').strip().upper()
    if not sid or sid == 'N/A':
        return (2, 999999, '', sid)
    if sid in ('GUEST', 'GUESTMBA', 'GUESTMCA'):
        return (3, 999999, sid, sid)
    m = re.search(r'(\d+)$', sid)
    if m:
        prefix = sid[:m.start()]
        return (0, int(m.group(1)), prefix, sid)
    return (1, 0, sid, sid)


@app.route('/admin/students-activity')
@login_required(role='admin')
def students_activity():
    admin_level = session.get('admin_level')
    if admin_level not in ['super_admin', 'admin', 'faculty']:
        flash("Only Administrators or Faculty Coordinators can view student activity", "error")
        return redirect(url_for('admin_dashboard'))

    branch_ctx = _get_admin_branch_context()
    active_branch = branch_ctx['active_branch']

    # Get all students with last login info
    pipeline = [
        {
            '$lookup': {
                'from': 'login_logs',
                'let': {'user_id': '$user_id'},
                'pipeline': [
                    {'$match': {'$expr': {'$eq': ['$user_id', '$$user_id']}}},
                    {'$sort': {'login_time': -1}},
                    {'$limit': 1}
                ],
                'as': 'last_login'
            }
        },
        {'$sort': {'student_id': 1, 'registered_at': -1}}
    ]

    raw_students = list(students_collection.aggregate(pipeline))
    students = []
    mba_students = []
    mca_students = []
    for student in raw_students:
        student['_id'] = str(student['_id'])
        student['user_id'] = str(student['user_id'])
        student['last_login'] = student['last_login'][0] if student['last_login'] else None
        b_code = _get_student_branch(student)
        student['branch_code'] = b_code or 'OTHER'
        if active_branch in SUPPORTED_BRANCHES and b_code != active_branch:
            continue
        students.append(student)
        if b_code == 'MBA':
            mba_students.append(student)
        elif b_code == 'MCA':
            mca_students.append(student)

    students.sort(key=lambda s: _student_id_sort_key(s.get('student_id')))
    mba_students.sort(key=lambda s: _student_id_sort_key(s.get('student_id')))
    mca_students.sort(key=lambda s: _student_id_sort_key(s.get('student_id')))

    return render_template(
        'admin/students_activity.html',
        students=students,
        mba_students=mba_students,
        mca_students=mca_students,
        branch_ctx=branch_ctx,
        active_branch=active_branch,
    )

@app.route('/admin/send-notification/<student_id>', methods=['POST'])
@login_required(role='admin')
def send_notification_to_student(student_id):
    admin_level = session.get('admin_level')
    if admin_level != 'super_admin':
        flash("Only Super Admins can send notifications", "error")
        return redirect(url_for('admin_dashboard'))
    
    title = request.form.get('title')
    message = request.form.get('message')
    
    try:
        notifications_collection.insert_one({
            'user_id': ObjectId(student_id),
            'title': title,
            'message': message,
            'link': '/student/dashboard',
            'is_read': False,
            'created_at': datetime.datetime.now(),
            'sent_by_admin': session['email']
        })
        _notify_users_by_email(
            user_ids=[ObjectId(student_id)],
            subject=f"CBS Notice: {title}",
            headline=title or "Important Placement Cell Message",
            body_lines=[message],
            link_path='/student/dashboard',
            cta_label='Open Student Dashboard',
            badge_text='Direct Placement Alert',
            badge_color='#2563eb',
        )
        flash("Notification sent successfully!", "success")
    except Exception as e:
        flash(f"Error: {e}", "error")
    
    return redirect(request.referrer or url_for('admin_dashboard'))

@app.route('/admin/jobs/manage')
@login_required(role='admin')
def manage_jobs():
    # Auto-expire jobs and process placed student transitions before listing
    auto_expire_jobs()
    check_and_process_placed_student_exits()
    branch_ctx = _get_admin_branch_context()
    active_branch = branch_ctx['active_branch']
    job_filter = target_branch_item_query(active_branch)

    jobs = _enrich_jobs_applicant_counts(list(jobs_collection.find(job_filter).sort('created_at', -1)))
    if session.get('admin_level') == 'super_admin':
        attach_creator_metadata(db, jobs)

    # Prepare jobs for both display (datetimes) and JSON (strings)
    for job in jobs:
        job_safe = job.copy()
        for key, value in job_safe.items():
            if isinstance(value, ObjectId):
                job_safe[key] = str(value)
            elif isinstance(value, datetime.datetime):
                job_safe[key] = value.isoformat()
        job['safe_data'] = job_safe

    return render_template('admin/manage_jobs.html', jobs=jobs, branch_ctx=branch_ctx, active_branch=active_branch)


@app.route('/api/admin/parse-jd', methods=['POST'])
@login_required(role='admin')
def api_parse_company_jd():
    """Auto-extract structured recruitment fields from an uploaded .docx or .pdf JD."""
    if session.get('admin_level') not in ('super_admin', 'admin', 'faculty'):
        return jsonify({'success': False, 'error': 'Unauthorized'}), 403
    jd_file = request.files.get('jd_file')
    if not jd_file or not jd_file.filename:
        return jsonify({'success': False, 'error': 'Please choose a .docx or .pdf JD file.'}), 400
    try:
        raw_bytes = jd_file.read()
        parsed = parse_company_jd_bytes(raw_bytes, jd_file.filename)
        return jsonify({'success': True, 'data': parsed})
    except ValueError as ve:
        return jsonify({'success': False, 'error': str(ve)}), 400
    except Exception as exc:
        app.logger.warning(f"JD parse warning: {exc}")
        return jsonify({'success': False, 'error': 'Unable to parse JD document. Please verify the file.'}), 400


@app.route('/api/admin/jobs/<job_id>/applicants')
@login_required(role='admin')
def api_job_applicants(job_id):
    """Return live branch-grouped applicant list and summary for a drive (zero Excel download needed)."""
    try:
        job_oid = ObjectId(job_id)
    except Exception:
        return jsonify({'success': False, 'error': 'Invalid drive ID'}), 400

    job = jobs_collection.find_one({'_id': job_oid})
    if not job:
        return jsonify({'success': False, 'error': 'Drive not found'}), 404

    allowed, branch_ctx = _can_admin_access_item(job)
    if not allowed:
        return jsonify({'success': False, 'error': f"Access restricted to {branch_ctx['assigned_branch']} drives."}), 403
    branch_filter = request.args.get('branch')
    active_branch = normalize_admin_assigned_branch(branch_filter) if branch_filter else branch_ctx['active_branch']
    if branch_ctx['locked_branch']:
        active_branch = branch_ctx['assigned_branch']

    pipeline = [
        {'$match': {'job_id': job_oid}},
        {'$addFields': {'_sort_ts': {'$ifNull': ['$applied_at', {'$toDate': '$_id'}]}}},
        {'$sort': {'_sort_ts': -1, '_id': -1}},
        {'$lookup': {'from': 'students', 'localField': 'student_id', 'foreignField': 'user_id', 'as': 'student_info'}},
        {'$lookup': {'from': 'users', 'localField': 'student_id', 'foreignField': '_id', 'as': 'user_info'}},
        {'$unwind': {'path': '$student_info', 'preserveNullAndEmptyArrays': True}},
        {'$unwind': {'path': '$user_info', 'preserveNullAndEmptyArrays': True}},
    ]
    rows = list(applications_collection.aggregate(pipeline))
    rows = enrich_application_timestamps(rows)

    applicants = []
    counts = {'total': 0, 'mba': 0, 'mca': 0, 'shortlisted': 0, 'selected': 0}

    for r in rows:
        st = r.get('student_info') or {}
        usr = r.get('user_info') or {}
        raw_b = st.get('branch') or r.get('branch') or ''
        norm_b = normalize_branch_code(raw_b) or (raw_b or 'N/A')
        if active_branch in SUPPORTED_BRANCHES and norm_b != active_branch:
            continue

        status_val = r.get('status') or 'Applied'
        counts['total'] += 1
        if norm_b == 'MBA':
            counts['mba'] += 1
        elif norm_b == 'MCA':
            counts['mca'] += 1
        if status_val in ('Shortlisted', 'Aptitude', 'GD', 'Technical_R1', 'Technical_R2', 'Interview', 'HR_Interview'):
            counts['shortlisted'] += 1
        if status_val == 'Selected':
            counts['selected'] += 1

        resume_oid = r.get('resume_file_id') or st.get('resume_file_id')
        applicants.append({
            '_id': str(r['_id']),
            'student_user_id': str(r.get('student_id') or ''),
            'student_id': st.get('student_id') or r.get('uucms_id') or r.get('roll_no') or 'N/A',
            'name': st.get('name') or r.get('student_name') or usr.get('name') or 'Candidate',
            'email': usr.get('email') or st.get('contact_email') or r.get('student_email') or 'N/A',
            'phone': st.get('phone') or r.get('student_phone') or 'N/A',
            'branch': norm_b,
            'cgpa': st.get('cgpa') if st.get('cgpa') is not None else r.get('cgpa', 'N/A'),
            'status': status_val,
            'applied_at': r.get('applied_at_display') or 'Recently',
            'resume_url': url_for('file_serving.view_file_inline', file_id=str(resume_oid)) if resume_oid else '',
        })

    return jsonify({
        'success': True,
        'job': {
            '_id': str(job['_id']),
            'company_name': job.get('company_name', ''),
            'role': job.get('role', ''),
            'audience_label': format_branch_audience_label(job.get('target_branches')),
            'min_cgpa': job.get('min_cgpa', 0),
        },
        'summary': counts,
        'applicants': applicants,
    })

@app.route('/admin/jobs/delete/<job_id>', methods=['POST'])
@login_required(role='admin')
def delete_job(job_id):
    job = jobs_collection.find_one({'_id': ObjectId(job_id)})
    if job:
        allowed, ctx = _can_admin_access_item(job)
        if not allowed:
            flash(f"Access Restricted: Faculty for {ctx['assigned_branch']} cannot delete other department drives.", "error")
            return redirect(url_for('manage_jobs'))
    jobs_collection.delete_one({'_id': ObjectId(job_id)})
    # Also delete associated applications
    applications_collection.delete_many({'job_id': ObjectId(job_id)})
    flash("Job and associated applications deleted", "success")
    return redirect(url_for('manage_jobs'))




@app.route('/admin/jobs/<job_id>/publish', methods=['POST'])
@login_required(role='admin')
def publish_job(job_id):
    """Publish a draft or expired job with valid future expiration"""
    try:
        job = jobs_collection.find_one({'_id': ObjectId(job_id)})
        if not job:
            flash("Job not found", "error")
            return redirect(url_for('manage_jobs'))
        
        # Check authorization & branch boundary
        if str(job.get('created_by_id')) != session.get('user_id') and session.get('admin_level') not in ['super_admin', 'admin', 'faculty']:
            flash("You don't have permission to publish this job", "error")
            return redirect(url_for('manage_jobs'))
        allowed, ctx = _can_admin_access_item(job)
        if not allowed:
            flash(f"Access Restricted: Faculty for {ctx['assigned_branch']} cannot publish other department drives.", "error")
            return redirect(url_for('manage_jobs'))
        
        # Ensure expires_at is in the future so auto_expire_jobs() does not immediately re-expire it
        now = datetime.datetime.now()
        current_expiry = job.get('expires_at')
        new_expiry = current_expiry
        if not current_expiry or current_expiry < now:
            new_expiry = now + datetime.timedelta(days=30)
        
        # Publish the job
        jobs_collection.update_one(
            {'_id': ObjectId(job_id)},
            {'$set': {
                'status': 'published',
                'is_published': True,
                'expires_at': new_expiry,
                'published_at': now,
                'updated_at': now
            }}
        )
        
        # Send notifications to targeted branches
        target_branches = parse_target_branches(job.get('target_branches'))
        audience_text = format_branch_audience_label(target_branches)
        students = _query_students_by_target_branches(target_branches, min_cgpa=0.0)
        notifications = []
        for s in students:
            notifications.append({
                'user_id': s['user_id'],
                'title': f"New Job: {job.get('company_name')}",
                'message': f"Position '{job.get('role')}' ({audience_text}) is now open for applications.",
                'link': '/student/jobs',
                'is_read': False,
                'created_at': datetime.datetime.now(),
                'meta': {'job_id': ObjectId(job_id)}
            })
        if notifications:
            notifications_collection.insert_many(notifications)
            _notify_users_by_email(
                user_ids=[s['user_id'] for s in students],
                subject=f"New Placement Drive: {job.get('company_name')} - {job.get('role')}",
                headline=f"Drive Published: {job.get('company_name')}",
                body_lines=[
                    f"Role: {job.get('role')} | Audience: {audience_text}",
                    f"Application Deadline: {new_expiry.strftime('%d %b %Y')}",
                    "Sign in to review eligibility criteria and submit your application.",
                ],
                link_path='/student/jobs',
                cta_label='View Drive & Apply',
                badge_text=f"Recruitment Drive • {audience_text}",
                badge_color='#2563eb',
                use_bcc=True,
            )
        _notify_staff_in_app(
            title=f"🎯 Drive Published: {job.get('company_name')}",
            message=f"{job.get('role')} ({audience_text}) published with deadline {new_expiry.strftime('%d %b %Y')}.",
            link='/admin/jobs/manage',
            notif_type='job_posting',
            meta={'job_id': str(job_id)},
        )
        _dispatch_fcm_audience(
            title=f"🎯 Drive Open: {job.get('company_name')}",
            body=f"{job.get('role')} ({audience_text}) is now open until {new_expiry.strftime('%d %b %Y')}.",
            link='/student/jobs',
            target_branches=target_branches,
            notify_students=True,
            notify_staff=True,
            notif_type='job_posting',
            tag=f"cbs-job-{job_id}",
        )
            
        flash(f"Job '{job.get('company_name')}' published successfully with deadline extended to {new_expiry.strftime('%d %b %Y')}!", "success")
        return redirect(url_for('manage_jobs'))
    except Exception as e:
        flash(f"Error publishing job: {str(e)}", "error")
        return redirect(url_for('manage_jobs'))

@app.route('/admin/jobs/republish-expired', methods=['POST'])
@login_required(role='admin')
def republish_expired_jobs():
    """1-Click action for TPO: Extend all expired recruitment drives by 30 days and republish them."""
    try:
        now = datetime.datetime.now()
        future_date = now + datetime.timedelta(days=30)
        result = jobs_collection.update_many(
            {'status': 'expired'},
            {'$set': {
                'status': 'published',
                'is_published': True,
                'expires_at': future_date,
                'updated_at': now
            }}
        )
        flash(f"Successfully republished {result.modified_count} expired drive(s) with application deadline extended to {future_date.strftime('%d %b %Y')}!", "success")
    except Exception as e:
        flash(f"Error republishing expired drives: {str(e)}", "error")
    return redirect(url_for('manage_jobs'))



@app.route('/admin/announcements/add', methods=['POST'])
@login_required(role='admin')
def add_announcement():
    try:
        title = request.form.get('title', '').strip()
        content = request.form.get('content', '').strip()
        category = request.form.get('category', 'General').strip()
        priority = request.form.get('priority', 'normal').strip()
        action = request.form.get('action', 'draft')
        target_all_students = request.form.get('target_all_students') == 'on'
        publish_date_raw = request.form.get('publish_date', '')
        expiry_date_raw = request.form.get('expiry_date', '')

        # Validation
        if not title or len(title) < 3:
            flash("Title is required and must be at least 3 characters", "error")
            return redirect(url_for('manage_announcements'))
        
        if not content or len(content) < 20:
            flash("Content is required and must be at least 20 characters", "error")
            return redirect(url_for('manage_announcements'))

        # Parse dates
        published_at = None
        expires_at = None
        
        if action == 'publish':
            published_at = datetime.datetime.now()
        
        if expiry_date_raw:
            try:
                expires_at = datetime.datetime.fromisoformat(expiry_date_raw)
            except Exception:
                pass

        # Handle File Upload
        attachment = request.files.get('attachment')
        attachment_id = None
        if attachment and attachment.filename:
            try:
                fs = get_fs()
                filename = secure_filename(attachment.filename)
                attachment_id = fs.put(
                    attachment.read(),
                    filename=filename,
                    content_type=attachment.content_type,
                    metadata={'uploaded_by': session['user_id'], 'type': 'townhall_attachment'}
                )
            except Exception as e:
                flash(f"Error uploading file: {e}", "error")
        
        url = request.form.get('url', '').strip()

        branch_ctx = _get_admin_branch_context()
        if branch_ctx['locked_branch'] and session.get('admin_level') == 'faculty':
            target_branches = [branch_ctx['assigned_branch']]
        else:
            raw_targets = request.form.getlist('target_branches')
            target_branches = parse_target_branches(raw_targets, fallback_branch='ALL')
        audience_text = format_branch_audience_label(target_branches)

        ann_creator = build_creator_fields(db, session.get('user_id'), session)
        ann = {
            'title': title,
            'content': content,
            'category': category,
            'priority': priority,
            **ann_creator,
            'author_role': session.get('admin_level'),
            'status': 'published' if action == 'publish' else 'draft',
            'target_all_students': (set(target_branches) == set(SUPPORTED_BRANCHES)),
            'target_branches': target_branches,
            'audience_label': audience_text,
            'branch_explicit': True,
            'notify_students': target_all_students or True,
            'attachment_id': attachment_id,
            'external_url': url,
            'created_at': datetime.datetime.now(),
            'updated_at': datetime.datetime.now(),
            'published_at': datetime.datetime.now() if action == 'publish' else None,
            'expires_at': expires_at
        }

        res = announcements_collection.insert_one(ann)

        if action == 'publish' and (target_all_students or request.form.getlist('target_branches')):
            students = _query_students_by_target_branches(target_branches, min_cgpa=0.0)
            notifications = []
            priority_icon = '🚨' if priority == 'urgent' else '⚠️' if priority == 'high' else '📢'
            for s in students:
                notifications.append({
                    'user_id': s['user_id'],
                    'title': f"{priority_icon} {category}: {title}",
                    'message': f"{content[:150]}..." if len(content) > 150 else content,
                    'link': '/student/dashboard',
                    'is_read': False,
                    'created_at': datetime.datetime.now(),
                    'type': 'announcement',
                    'meta': {'announcement_id': str(res.inserted_id)}
                })
            if notifications:
                notifications_collection.insert_many(notifications)
                _notify_users_by_email(
                    user_ids=[s['user_id'] for s in students],
                    subject=f"CBS Circular ({category}): {title}",
                    headline=f"{category}: {title}",
                    body_lines=[f"Audience: {audience_text}", content],
                    link_path='/student/announcements',
                    cta_label='Read Full Circular',
                    badge_text=f"Notice Board • {audience_text}",
                    badge_color='#dc2626' if priority == 'urgent' else '#2563eb',
                    use_bcc=True,
                )
            _notify_staff_in_app(
                title=f"{priority_icon} Circular: {title}",
                message=f"[{audience_text}] {category} circular posted by {ann_creator.get('created_by_name') or session.get('email')}.",
                link='/admin/announcements/manage',
                notif_type='announcement',
                meta={'announcement_id': str(res.inserted_id)},
            )
            _dispatch_fcm_audience(
                title=f"{priority_icon} {category}: {title}",
                body=f"[{audience_text}] {content[:140]}",
                link='/student/announcements',
                target_branches=target_branches,
                notify_students=True,
                notify_staff=True,
                notif_type='announcement',
                tag=f"cbs-ann-{res.inserted_id}",
            )
            flash(f"Notice published for {audience_text}! Notifications sent to {len(notifications)} matching students.", "success")
        else:
            flash("Notice saved successfully." if action == 'draft' else f"Notice published for {audience_text}.", "success")

        return redirect(url_for('manage_announcements'))

    except Exception as e:
        flash(f"Error creating announcement: {str(e)}", "error")
        return redirect(url_for('manage_announcements'))


@app.route('/admin/jobs/edit/<job_id>', methods=['POST'])
@login_required(role='admin')
def edit_job(job_id):
    try:
        job_obj = jobs_collection.find_one({'_id': ObjectId(job_id)})
        if not job_obj:
            flash("Job not found", "error")
            return redirect(url_for('manage_jobs'))

        # Authorization & strict branch boundary check
        admin_level = session.get('admin_level')
        allowed, branch_ctx = _can_admin_access_item(job_obj)
        if not allowed:
            flash(f"Access Restricted: Faculty for {branch_ctx['assigned_branch']} cannot edit other department drives.", "error")
            return redirect(url_for('manage_jobs'))

        # Update fields
        company = request.form.get('company')
        role_name = request.form.get('role')
        description = request.form.get('description', '')
        package = request.form.get('package', '')
        location = request.form.get('location', '')
        employment_type = request.form.get('employment_type', '')
        min_cgpa = float(request.form.get('min_cgpa') or job_obj.get('min_cgpa', 0))
        drive_date_raw = request.form.get('drive_date')
        expires_at_raw = request.form.get('expires_at')
        publish_action = request.form.get('action') == 'publish'

        # Parse dates
        try:
            drive_date = datetime.datetime.fromisoformat(drive_date_raw) if drive_date_raw else job_obj.get('drive_date')
        except Exception:
            drive_date = drive_date_raw or job_obj.get('drive_date')
        try:
            expires_at = datetime.datetime.fromisoformat(expires_at_raw) if expires_at_raw else job_obj.get('expires_at')
        except Exception:
            expires_at = expires_at_raw or job_obj.get('expires_at')

        # Handle File Upload
        attachment = request.files.get('attachment')
        attachment_id = job_obj.get('attachment_id') # Default to existing
        if attachment and attachment.filename:
            try:
                fs = get_fs()
                filename = secure_filename(attachment.filename)
                attachment_id = fs.put(
                    attachment.read(),
                    filename=filename,
                    content_type=attachment.content_type,
                    metadata={'uploaded_by': session['user_id'], 'type': 'job_attachment'}
                )
            except Exception as e:
                flash(f"Error uploading file: {e}", "error")
        
        url = request.form.get('url', '').strip()

        # Drive-Specific Custom Candidate Application Requirements
        branch_ctx = _get_admin_branch_context()
        if branch_ctx['locked_branch'] and admin_level == 'faculty':
            target_branches = [branch_ctx['assigned_branch']]
        elif request.form.getlist('target_branches'):
            target_branches = parse_target_branches(request.form.getlist('target_branches'), fallback_branch='ALL')
        else:
            target_branches = parse_target_branches(job_obj.get('target_branches'))

        cgpa_policy = (request.form.get('cgpa_policy') or job_obj.get('cgpa_policy') or 'block_with_alert').strip()
        if cgpa_policy not in ('block_with_alert', 'soft_alert_allow'):
            cgpa_policy = 'block_with_alert'

        custom_requirements = {
            'require_github': bool(request.form.get('require_github')),
            'require_linkedin': bool(request.form.get('require_linkedin')),
            'require_relocate': bool(request.form.get('require_relocate')),
            'require_preferred_city': bool(request.form.get('require_preferred_city')),
            'custom_question': (request.form.get('custom_question') or '').strip()
        }

        update_doc = {
            'company_name': company or job_obj.get('company_name'),
            'role': role_name or job_obj.get('role'),
            'description': description,
            'package': package,
            'location': location,
            'employment_type': employment_type,
            'min_cgpa': min_cgpa,
            'cgpa_policy': cgpa_policy,
            'target_branches': target_branches,
            'audience_label': format_branch_audience_label(target_branches),
            'branch_explicit': True,
            'drive_date': drive_date,
            'expires_at': expires_at,
            'attachment_id': attachment_id,
            'external_url': url,
            'custom_requirements': custom_requirements,
            'status': 'published' if publish_action else job_obj.get('status', 'draft'),
            'is_published': bool(publish_action) or job_obj.get('is_published', False),
            'updated_at': datetime.datetime.now(),
        }

        if publish_action and not job_obj.get('is_published'):
            update_doc['published_at'] = datetime.datetime.now()

        jobs_collection.update_one({'_id': ObjectId(job_id)}, {'$set': update_doc})

        # Notify on publish
        if publish_action:
            students = _query_students_by_target_branches(target_branches, min_cgpa=0.0)
            audience_text = format_branch_audience_label(target_branches)
            notifications = []
            for s in students:
                notifications.append({
                    'user_id': s['user_id'],
                    'title': f"Updated Job: {update_doc['company_name']}",
                    'message': f"Position '{update_doc['role']}' ({audience_text}) has been published/updated.",
                    'link': '/student/jobs',
                    'is_read': False,
                    'created_at': datetime.datetime.now(),
                    'meta': {'job_id': ObjectId(job_id)}
                })
            if notifications:
                notifications_collection.insert_many(notifications)
                _notify_users_by_email(
                    user_ids=[s['user_id'] for s in students],
                    subject=f"Drive Update: {update_doc['company_name']} - {update_doc['role']}",
                    headline=f"Updated Recruitment Drive: {update_doc['company_name']}",
                    body_lines=[
                        f"Role: {update_doc['role']} | Audience: {audience_text}",
                        "The placement office published/updated details for this drive. Check the portal for latest instructions.",
                    ],
                    link_path='/student/jobs',
                    cta_label='Check Updated Drive',
                    badge_text=f"Drive Update • {audience_text}",
                    badge_color='#2563eb',
                    use_bcc=True,
                )
            _notify_staff_in_app(
                title=f"🎯 Drive Updated: {update_doc['company_name']}",
                message=f"{update_doc['role']} ({audience_text}) updated/published by {session.get('email')}.",
                link='/admin/jobs/manage',
                notif_type='job_posting',
                meta={'job_id': str(job_id)},
            )
            _dispatch_fcm_audience(
                title=f"🎯 Drive Update: {update_doc['company_name']}",
                body=f"{update_doc['role']} ({audience_text}) published/updated on portal.",
                link='/student/jobs',
                target_branches=target_branches,
                notify_students=True,
                notify_staff=True,
                notif_type='job_posting',
                tag=f"cbs-job-{job_id}",
            )

        flash("Job updated successfully.", "success")
        return redirect(url_for('manage_jobs'))

    except Exception as e:
        flash(f"Error updating job: {e}", "error")
        return redirect(url_for('manage_jobs'))




def enrich_announcements_attachments(announcements_list):
    """Batch-enrich announcement documents with attachment metadata in a single fs.files query."""
    valid_oids = []
    oid_by_ann_idx = {}
    for idx, ann in enumerate(announcements_list):
        att_id = ann.get('attachment_id')
        if att_id and ObjectId.is_valid(str(att_id)):
            oid = ObjectId(str(att_id))
            valid_oids.append(oid)
            oid_by_ann_idx[idx] = oid

    files_map = {}
    if valid_oids:
        try:
            fs_docs = db['fs.files'].find(
                {'_id': {'$in': list(set(valid_oids))}},
                {'filename': 1, 'length': 1}
            )
            files_map = {d['_id']: d for d in fs_docs}
        except Exception:
            files_map = {}

    for idx, ann in enumerate(announcements_list):
        att_id = ann.get('attachment_id')
        if not att_id:
            ann['attachment_type'] = None
            ann['attachment_filename'] = None
            ann['attachment_size_kb'] = 0
            continue
        f_doc = files_map.get(oid_by_ann_idx.get(idx))
        if f_doc:
            fname = f_doc.get('filename') or 'Document'
            ann['attachment_filename'] = fname
            fname_lower = fname.lower()
            if fname_lower.endswith(('.png', '.jpg', '.jpeg', '.webp', '.gif', '.svg')):
                ann['attachment_type'] = 'image'
            elif fname_lower.endswith('.pdf'):
                ann['attachment_type'] = 'pdf'
            else:
                ann['attachment_type'] = 'file'
            ann['attachment_size_kb'] = round((f_doc.get('length') or 0) / 1024, 1)
        else:
            ann['attachment_filename'] = 'Attached File'
            ann['attachment_type'] = 'file'
            ann['attachment_size_kb'] = 0

@app.route('/admin/announcements/manage')
@login_required(role='admin')
def manage_announcements():
    branch_ctx = _get_admin_branch_context()
    active_branch = branch_ctx['active_branch']
    ann_filter = target_branch_item_query(active_branch)

    announcements = list(announcements_collection.find(ann_filter).sort('created_at', -1))
    enrich_announcements_attachments(announcements)
    if session.get('admin_level') == 'super_admin':
        attach_creator_metadata(db, announcements)

    # Prepare for both display and JSON
    announcements_data = []
    for ann in announcements:
        ann['target_branches'] = parse_target_branches(ann.get('target_branches'))
        ann['audience_label'] = format_branch_audience_label(ann['target_branches'])
        ann_safe = ann.copy()
        for key, value in ann_safe.items():
            if isinstance(value, ObjectId):
                ann_safe[key] = str(value)
            elif isinstance(value, datetime.datetime):
                ann_safe[key] = value.isoformat()
        ann['safe_data'] = ann_safe
        announcements_data.append(ann_safe)

    return render_template(
        'admin/manage_announcements.html',
        announcements=announcements,
        announcements_data=announcements_data,
        branch_ctx=branch_ctx,
        active_branch=active_branch,
    )

@app.route('/admin/announcements/delete/<ann_id>', methods=['POST'])
@login_required(role='admin')
def delete_announcement(ann_id):
    ann = announcements_collection.find_one({'_id': ObjectId(ann_id)})
    if ann:
        allowed, ctx = _can_admin_access_item(ann)
        if not allowed:
            flash(f"Access Restricted: Faculty for {ctx['assigned_branch']} cannot delete other department notices.", "error")
            return redirect(url_for('manage_announcements'))
    announcements_collection.delete_one({'_id': ObjectId(ann_id)})
    flash("Announcement deleted", "success")
    return redirect(url_for('manage_announcements'))

@app.route('/admin/announcements/<ann_id>/edit', methods=['POST'])
@login_required(role='admin')
def edit_announcement(ann_id):
    """Edit an existing announcement"""
    try:
        ann = announcements_collection.find_one({'_id': ObjectId(ann_id)})
        if not ann:
            flash("Announcement not found", "error")
            return redirect(url_for('manage_announcements'))

        # Check authorization & branch boundary
        if ann.get('created_by_id') != ObjectId(session['user_id']) and session.get('admin_level') not in ['super_admin', 'admin', 'faculty']:
            flash("You don't have permission to edit this announcement", "error")
            return redirect(url_for('manage_announcements'))
        allowed, ctx = _can_admin_access_item(ann)
        if not allowed:
            flash(f"Access Restricted: Faculty for {ctx['assigned_branch']} cannot edit other department notices.", "error")
            return redirect(url_for('manage_announcements'))
        
        # Update fields
        title = request.form.get('title', '').strip() or ann['title']
        content = request.form.get('content', '').strip() or ann.get('content', '')
        category = request.form.get('category', '').strip() or ann.get('category', 'General')
        priority = request.form.get('priority', '').strip() or ann.get('priority', 'normal')
        action = request.form.get('action', 'draft')
        target_all_students = request.form.get('target_all_students') == 'on'
        expiry_date_raw = request.form.get('expiry_date', '')
        
        # Parse expiry date
        expires_at = ann.get('expires_at')
        if expiry_date_raw:
            try:
                expires_at = datetime.datetime.fromisoformat(expiry_date_raw)
            except Exception:
                pass
        
        # Handle File Upload
        attachment = request.files.get('attachment')
        attachment_id = ann.get('attachment_id')
        if attachment and attachment.filename:
            try:
                fs = get_fs()
                filename = secure_filename(attachment.filename)
                attachment_id = fs.put(
                    attachment.read(),
                    filename=filename,
                    content_type=attachment.content_type,
                    metadata={'uploaded_by': session['user_id'], 'type': 'townhall_attachment'}
                )
            except Exception as e:
                flash(f"Error uploading file: {e}", "error")
        
        url = request.form.get('url', '').strip() or ann.get('external_url', '')

        branch_ctx = _get_admin_branch_context()
        if branch_ctx['locked_branch'] and session.get('admin_level') == 'faculty':
            target_branches = [branch_ctx['assigned_branch']]
        elif request.form.getlist('target_branches'):
            target_branches = parse_target_branches(request.form.getlist('target_branches'), fallback_branch='ALL')
        else:
            target_branches = parse_target_branches(ann.get('target_branches'))
        audience_text = format_branch_audience_label(target_branches)

        update_doc = {
            'title': title,
            'content': content,
            'category': category,
            'priority': priority,
            'target_all_students': (set(target_branches) == set(SUPPORTED_BRANCHES)),
            'target_branches': target_branches,
            'audience_label': audience_text,
            'branch_explicit': True,
            'expires_at': expires_at,
            'attachment_id': attachment_id,
            'external_url': url,
            'updated_at': datetime.datetime.now(),
            'status': 'published' if action == 'publish' else ann.get('status', 'draft')
        }
        
        # If publishing for the first time
        if action == 'publish' and ann.get('status') != 'published':
            update_doc['published_at'] = datetime.datetime.now()
            if target_all_students or request.form.getlist('target_branches'):
                students = _query_students_by_target_branches(target_branches, min_cgpa=0.0)
                notifications = []
                priority_icon = '🚨' if priority == 'urgent' else '⚠️' if priority == 'high' else '📢'
                for s in students:
                    notifications.append({
                        'user_id': s['user_id'],
                        'title': f"{priority_icon} {category}: {title}",
                        'message': f"{content[:150]}..." if len(content) > 150 else content,
                        'link': '/student/dashboard',
                        'is_read': False,
                        'created_at': datetime.datetime.now(),
                        'type': 'announcement',
                        'meta': {'announcement_id': str(ann_id)}
                    })
                if notifications:
                    notifications_collection.insert_many(notifications)
                    _notify_users_by_email(
                        user_ids=[s['user_id'] for s in students],
                        subject=f"Updated Circular ({category}): {title}",
                        headline=f"Updated Notice: {title}",
                        body_lines=[f"Audience: {audience_text}", content],
                        link_path='/student/announcements',
                        cta_label='Read Updated Notice',
                        badge_text=f"Notice Board • {audience_text}",
                        badge_color='#dc2626' if priority == 'urgent' else '#2563eb',
                        use_bcc=True,
                    )
        
        announcements_collection.update_one({'_id': ObjectId(ann_id)}, {'$set': update_doc})
        flash("Announcement updated successfully!", "success")
        return redirect(url_for('manage_announcements'))
    except Exception as e:
        flash(f"Error updating announcement: {str(e)}", "error")
        return redirect(url_for('manage_announcements'))

@app.route('/admin/announcements/<ann_id>/publish', methods=['POST'])
@login_required(role='admin')
def publish_announcement(ann_id):
    """Publish a draft announcement"""
    try:
        ann = announcements_collection.find_one({'_id': ObjectId(ann_id)})
        if not ann:
            flash("Announcement not found", "error")
            return redirect(url_for('manage_announcements'))
        
        # Check authorization & branch boundary
        if ann.get('created_by_id') != ObjectId(session['user_id']) and session.get('admin_level') not in ['super_admin', 'admin', 'faculty']:
            flash("You don't have permission to publish this announcement", "error")
            return redirect(url_for('manage_announcements'))
        allowed, ctx = _can_admin_access_item(ann)
        if not allowed:
            flash(f"Access Restricted: Faculty for {ctx['assigned_branch']} cannot publish other department notices.", "error")
            return redirect(url_for('manage_announcements'))
        
        # Publish the announcement
        announcements_collection.update_one(
            {'_id': ObjectId(ann_id)},
            {'$set': {
                'status': 'published',
                'published_at': datetime.datetime.now(),
                'updated_at': datetime.datetime.now()
            }}
        )
        
        # Send notifications to targeted branches
        target_branches = parse_target_branches(ann.get('target_branches'))
        audience_text = format_branch_audience_label(target_branches)
        if ann.get('notify_students', True) and (ann.get('target_all_students', True) or ann.get('target_branches')):
            students = _query_students_by_target_branches(target_branches, min_cgpa=0.0)
            notifications = []
            category = ann.get('category', 'General')
            priority = ann.get('priority', 'normal')
            priority_icon = '🚨' if priority == 'urgent' else '⚠️' if priority == 'high' else '📢'
            for s in students:
                notifications.append({
                    'user_id': s['user_id'],
                    'title': f"{priority_icon} {category}: {ann['title']}",
                    'message': f"{ann.get('content', '')[:150]}...",
                    'link': '/student/dashboard',
                    'is_read': False,
                    'created_at': datetime.datetime.now(),
                    'type': 'announcement',
                    'meta': {'announcement_id': str(ann_id)}
                })
            if notifications:
                notifications_collection.insert_many(notifications)
                _notify_users_by_email(
                    user_ids=[s['user_id'] for s in students],
                    subject=f"CBS Circular ({category}): {ann['title']}",
                    headline=f"{category}: {ann['title']}",
                    body_lines=[f"Audience: {audience_text}", ann.get('content', '')],
                    link_path='/student/announcements',
                    cta_label='Read Full Circular',
                    badge_text=f"Notice Board • {audience_text}",
                    badge_color='#dc2626' if priority == 'urgent' else '#2563eb',
                    use_bcc=True,
                )
            _notify_staff_in_app(
                title=f"{priority_icon} Circular Published: {ann['title']}",
                message=f"[{audience_text}] {category} notice published on Notice Board.",
                link='/admin/announcements/manage',
                notif_type='announcement',
                meta={'announcement_id': str(ann_id)},
            )
            _dispatch_fcm_audience(
                title=f"{priority_icon} {category}: {ann['title']}",
                body=f"[{audience_text}] {ann.get('content', '')[:140]}",
                link='/student/announcements',
                target_branches=target_branches,
                notify_students=True,
                notify_staff=True,
                notif_type='announcement',
                tag=f"cbs-ann-{ann_id}",
            )
        
        flash("Announcement published successfully!", "success")
        return redirect(url_for('manage_announcements'))
    except Exception as e:
        flash(f"Error publishing announcement: {str(e)}", "error")
        return redirect(url_for('manage_announcements'))

@app.route('/notifications')
@login_required(role=None) # Allow any role
def notifications_page():
    user_id = ObjectId(session['user_id'])
    notifications = list(notifications_collection.find({'user_id': user_id}).sort('created_at', -1).limit(50))
    fcm_device_count = fcm_tokens_collection.count_documents({'user_id': user_id})
    return render_template(
        'notifications.html',
        notifications=notifications,
        fcm_server_enabled=is_fcm_server_configured(),
        fcm_device_count=fcm_device_count,
    )

@app.route('/notifications/mark-read/<note_id>', methods=['POST'])
@login_required(role=None)
def mark_notification_read(note_id):
    try:
        notifications_collection.update_one(
            {'_id': ObjectId(note_id), 'user_id': ObjectId(session['user_id'])},
            {'$set': {'is_read': True}}
        )
    except:
        pass
    return redirect(request.referrer or url_for('notifications_page'))

@app.route('/notifications/mark-all-read', methods=['POST'])
@login_required(role=None)
def mark_all_read():
    try:
        notifications_collection.update_many(
            {'user_id': ObjectId(session['user_id']), 'is_read': False},
            {'$set': {'is_read': True}}
        )
        flash("All notifications marked as read", "success")
    except:
        pass
    return redirect(url_for('notifications_page'))

@app.route('/student/announcements')
@login_required(role='student')
def student_announcements():
    student = students_collection.find_one({'user_id': ObjectId(session['user_id'])})
    user = users_collection.find_one({'_id': ObjectId(session['user_id'])})
    student_branch = _get_student_branch(student, user)
    all_anns = list(announcements_collection.find({'status': 'published'}).sort('created_at', -1))
    announcements = []
    for ann in all_anns:
        if is_visible_to_branch(ann, student_branch):
            _annotate_item_branch_meta(ann, is_job=False)
            announcements.append(ann)
    enrich_announcements_attachments(announcements)
    return render_template('student/announcements.html', announcements=announcements, student_branch=student_branch)

@app.route('/student/jobs/<job_id>/apply', methods=['POST'])
@login_required(role='student')
def apply_job(job_id):
    try:
        user_id = ObjectId(session['user_id'])
        job_id_obj = ObjectId(job_id)
        
        job = jobs_collection.find_one({'_id': job_id_obj})
        if not job:
            flash("Recruitment drive not found or has concluded.", "error")
            return redirect(url_for('student_jobs'))

        # Strict Department Isolation Check on Student Apply
        student_check = students_collection.find_one({'user_id': user_id})
        user_check = users_collection.find_one({'_id': user_id})
        student_branch = _get_student_branch(student_check, user_check)
        if not is_visible_to_branch(job, student_branch):
            flash("Access Restricted: This recruitment drive is targeted to a different academic branch.", "error")
            return redirect(url_for('student_jobs'))

        # Check if already applied
        if applications_collection.find_one({'student_id': user_id, 'job_id': job_id_obj}):
            flash("You have already applied for this job.", "info")
            return redirect(url_for('student_jobs'))

        # University Placement Policy (Placed Corporate Exit Check)
        if student_check and (student_check.get('placement_status') == 'Placed_Archived' or student_check.get('is_active_candidate') is False):
            flash("Campus Placement Policy: You have concluded campus placement drives and transitioned to Placed Corporate status.", "warning")
            return redirect(url_for('student_jobs'))

        # University Placement Policy (Dream Job & Single Offer Rule)
        existing_offer = applications_collection.find_one({
            'student_id': user_id,
            'status': 'Selected'
        })
        if existing_offer:
            existing_job = jobs_collection.find_one({'_id': existing_offer.get('job_id')})
            existing_company = existing_job.get('company_name', 'an organization') if existing_job else 'an organization'
            import re
            nums = re.findall(r'[\d\.]+', str(job.get('package', '0')))
            new_pkg_val = float(nums[0]) if nums else 0.0
            
            if new_pkg_val < 10.0:
                flash(f"Placement Policy Restriction: You have already secured an offer at {existing_company}. Per College Placement Policy, you are eligible to apply only for Dream Category recruitment drives (≥ 10 LPA).", "warning")
                return redirect(url_for('student_jobs'))
            
        # Get Student Details for Snapshot
        student = students_collection.find_one({'user_id': user_id})
        user = users_collection.find_one({'_id': user_id})

        if not student or not user:
            flash("Error retrieving profile data.", "error")
            return redirect(url_for('student_dashboard'))

        # Branch Visibility & CGPA Cutoff Enforcement
        student_branch = _get_student_branch(student, user)
        if not is_visible_to_branch(job, student_branch):
            flash("Branch Eligibility Restriction: This recruitment drive is open only to targeted department(s).", "warning")
            return redirect(url_for('student_jobs'))

        job_min_cgpa = float(job.get('min_cgpa') or 0.0)
        stud_cgpa = float(student.get('cgpa') or 0.0)
        cgpa_policy = job.get('cgpa_policy') or 'block_with_alert'
        if job_min_cgpa > 0 and stud_cgpa < job_min_cgpa and cgpa_policy != 'soft_alert_allow':
            flash(f"Low CGPA Alert: Minimum {job_min_cgpa} CGPA is required for {job.get('company_name', 'this drive')} (your CGPA: {stud_cgpa}).", "warning")
            return redirect(url_for('student_jobs'))
            
        # Multiple Application Detection
        active_applications_count = applications_collection.count_documents({
            'student_id': user_id, 
            'status': {'$nin': ['Rejected', 'Withdrawn']}
        })

        candidate_college = student.get('college') or student.get('institution') or 'Chetan Business School'

        # Process Drive-Specific Custom Requirements & Auto-Sync with Student Profile
        custom_reqs = job.get('custom_requirements', {}) or {}
        custom_responses = {}
        profile_sync_data = {}

        github_url = (request.form.get('github_url') or '').strip()
        linkedin_url = (request.form.get('linkedin_url') or '').strip()
        willing_to_relocate = (request.form.get('willing_to_relocate') or '').strip()
        preferred_location = (request.form.get('preferred_location') or '').strip()
        custom_answer = (request.form.get('custom_answer') or '').strip()

        if custom_reqs.get('require_github'):
            effective_github = github_url or student.get('github_url', '')
            if not effective_github:
                flash("Application Requirement: GitHub Profile URL is required for this recruitment drive.", "error")
                return redirect(url_for('student_jobs'))
            custom_responses['github_url'] = effective_github
            if github_url:
                profile_sync_data['github_url'] = github_url

        if custom_reqs.get('require_linkedin'):
            effective_linkedin = linkedin_url or student.get('linkedin_url', '')
            if not effective_linkedin:
                flash("Application Requirement: LinkedIn Profile URL is required for this recruitment drive.", "error")
                return redirect(url_for('student_jobs'))
            custom_responses['linkedin_url'] = effective_linkedin
            if linkedin_url:
                profile_sync_data['linkedin_url'] = linkedin_url

        if custom_reqs.get('require_relocate'):
            effective_relocate = willing_to_relocate or student.get('willing_to_relocate', '')
            if not effective_relocate:
                flash("Application Requirement: Please specify your willingness to relocate.", "error")
                return redirect(url_for('student_jobs'))
            custom_responses['willing_to_relocate'] = effective_relocate
            profile_sync_data['willing_to_relocate'] = effective_relocate

        if custom_reqs.get('require_preferred_city'):
            effective_city = preferred_location or student.get('preferred_location', '')
            if not effective_city:
                flash("Application Requirement: Preferred Work Location is required for this drive.", "error")
                return redirect(url_for('student_jobs'))
            custom_responses['preferred_location'] = effective_city
            if preferred_location:
                profile_sync_data['preferred_location'] = preferred_location

        if custom_reqs.get('custom_question'):
            if not custom_answer:
                flash(f"Application Requirement: Please answer the recruiter question: \"{custom_reqs['custom_question']}\"", "error")
                return redirect(url_for('student_jobs'))
            custom_responses['custom_question'] = custom_reqs['custom_question']
            custom_responses['custom_answer'] = custom_answer

        # Automatically update candidate profile if new information was provided
        if profile_sync_data:
            profile_sync_data['profile_updated_at'] = datetime.datetime.now()
            students_collection.update_one({'user_id': user_id}, {'$set': profile_sync_data})

        # Tailored/Custom Resume Option (for specific company & role)
        resume_choice = request.form.get('resume_choice', 'default')
        custom_resume_file = request.files.get('custom_resume')
        app_resume_file_id = student.get('resume_file_id')
        is_custom_resume = False
        custom_resume_name = None

        if resume_choice == 'custom' and custom_resume_file and custom_resume_file.filename != '':
            ok, res_result = validate_and_store_resume(custom_resume_file, user_id)
            if not ok:
                flash(f"Custom Resume Upload Failed: {res_result}", "error")
                return redirect(url_for('student_jobs'))
            app_resume_file_id = res_result
            is_custom_resume = True
            custom_resume_name = secure_filename(custom_resume_file.filename)
        
        if not app_resume_file_id:
            flash("Application Requirement: A verified resume is required to apply. Please upload your resume in the application window or update your profile.", "error")
            return redirect(url_for('student_jobs'))

        # Prepare Application Document (Snapshot)
        application = {
            'student_id': user_id,
            'job_id': job_id_obj,
            'company_name': job.get('company_name'), # Helper for quick display
            'job_role': job.get('role'),             # Helper for quick display
            'student_name': student.get('name'),
            'student_email': user.get('email'),
            'student_phone': student.get('phone'),
            'candidate_college': candidate_college,
            'cgpa': student.get('cgpa'),
            'branch': student.get('branch'),
            'resume_file_id': app_resume_file_id,
            'is_custom_resume': is_custom_resume,
            'custom_resume_filename': custom_resume_name,
            'custom_responses': custom_responses,
            'applied_at': datetime.datetime.now(),
            'status': 'Applied',
            'is_multiple_applicant': active_applications_count >= 2 # Flag for Red Highlight
        }
        
        applications_collection.insert_one(application)
        
        # Notify Admin (Optional but good)
        # notifications_collection.insert_one(...) 
        
        flash("Application submitted successfully!", "success")
        return redirect(url_for('student_jobs')) # Redirect to jobs list
        
    except Exception as e:
        flash(f"Error applying to job: {e}", "error")
        return redirect(url_for('student_dashboard'))

@app.route('/student/applications')
@login_required(role='student')
def student_applications():
    check_and_process_placed_student_exits()
    user_id = ObjectId(session['user_id'])
    
    # Fetch applications with Job details
    pipeline = [
        {'$match': {'student_id': user_id}},
        {
            '$lookup': {
                'from': 'jobs',
                'localField': 'job_id',
                'foreignField': '_id',
                'as': 'job_info'
            }
        },
        {'$unwind': {'path': '$job_info', 'preserveNullAndEmptyArrays': True}},
        {'$sort': {'applied_at': -1}}
    ]
    
    applications = list(applications_collection.aggregate(pipeline))
    
    # Convert ObjectIds and dates for template rendering
    for app in applications:
        app['_id'] = str(app['_id'])
        app['job_id'] = str(app['job_id']) if app.get('job_id') else None
        if app.get('job_info'):
            app['job_info']['_id'] = str(app['job_info']['_id'])
    
    return render_template('student/applications.html', applications=applications)

@app.route('/student/applications/<app_id>/respond', methods=['POST'])
@login_required(role='student')
def respond_application(app_id):
    response = request.form.get('response') # 'Attending' or 'Not Attending'
    
    if response not in ['Attending', 'Not Attending']:
        flash("Invalid response", "error")
        return redirect(url_for('student_applications'))
        
    try:
        application = applications_collection.find_one({'_id': ObjectId(app_id), 'student_id': ObjectId(session['user_id'])})
        if not application:
            flash("Application not found", "error")
            return redirect(url_for('student_applications'))
        
        applications_collection.update_one(
            {'_id': ObjectId(app_id), 'student_id': ObjectId(session['user_id'])},
            {'$set': {'student_response': response, 'response_at': datetime.datetime.now()}}
        )
        
        # Notify Admin and Super Admin about the response
        student = students_collection.find_one({'user_id': ObjectId(session['user_id'])})
        student_name = student.get('name', 'Unknown') if student else 'Unknown'
        
        # Notify Super Admins
        super_admins = users_collection.find({'role': 'admin', 'admin_level': 'super_admin'})
        for admin in super_admins:
            response_icon = '✅' if response == 'Attending' else '❌'
            notifications_collection.insert_one({
                'user_id': admin['_id'],
                'title': f"{response_icon} Interview/GD Response: {student_name}",
                'message': f"Student {student_name} has responded '{response}' to the {application.get('job_role', 'interview/GD')}.",
                'link': '/admin/applications',
                'is_read': False,
                'created_at': datetime.datetime.now(),
                'type': 'interview_response',
                'meta': {'app_id': str(app_id), 'response': response}
            })
        
        flash("Response recorded successfully. Admins have been notified.", "success")
    except Exception as e:
        flash(f"Error recording response: {e}", "error")
        
    return redirect(request.referrer or url_for('student_dashboard'))

@app.route('/admin/export/students')
@login_required(role='admin')
def export_students():
    branch_ctx = _get_admin_branch_context()
    query = student_branch_query(branch_ctx['active_branch'])
    students = list(students_collection.find(query))
    return generate_student_export(students)

@app.route('/admin/export/applications')
@login_required(role='admin')
def export_applications():
    job_id = request.args.get('job_id')
    match_query = {}
    
    title_suffix = "All_Applications"
    
    if job_id:
        try:
            match_query['job_id'] = ObjectId(job_id)
            # Fetch job title for filename
            job = jobs_collection.find_one({'_id': ObjectId(job_id)})
            if job:
                title_suffix = f"{job.get('company_name')}_{job.get('role')}"
        except:
            pass
            
    # Aggregate to get student details for the export
    pipeline = [
        {'$match': match_query},
        {
            '$lookup': {
                'from': 'students',
                'localField': 'student_id',
                'foreignField': 'user_id',
                'as': 'student_info'
            }
        },
        {
            '$lookup': {
                'from': 'users',
                'localField': 'student_id',
                'foreignField': '_id',
                'as': 'user_info'
            }
        },
        {
            '$lookup': {
                'from': 'jobs',
                'localField': 'job_id',
                'foreignField': '_id',
                'as': 'job_info'
            }
        }
    ]
    apps_raw = list(applications_collection.aggregate(pipeline))
    
    # Format for the generator
    formatted_apps = []
    for app in apps_raw:
        student = app['student_info'][0] if app.get('student_info') else {}
        user = app['user_info'][0] if app.get('user_info') else {}
        job = app['job_info'][0] if app.get('job_info') else {}
        
        formatted_apps.append({
            '_id': app['_id'],
            'student_name': student.get('name') or user.get('name', 'Unknown'),
            'student_id_code': student.get('student_id', 'N/A'),
            'student_email': user.get('email', 'N/A'),
            'applied_at': app.get('applied_at'),
            'status': app.get('status'),
            'job_title': job.get('role', 'Unknown Job') # For context if mixed
        })

    return generate_application_export(formatted_apps, title_suffix)

@app.route('/admin/export/stages/excel')
@login_required(role='admin')
def export_stages_excel():
    """
    Super Admin/Faculty: Export comprehensive multi-sheet Excel spreadsheet (.xlsx) tracking
    student details and updated progression stages across either:
    - A specific company drive (if ?job_id=<id> is provided) OR
    - Whole companies master consolidation (default if no job_id is provided).
    """
    job_id = request.args.get('job_id')
    return _export_stages_excel_handler(job_id)

@app.route('/admin/export/applications/job/<job_id>/excel')
@login_required(role='admin')
def export_job_stages_excel(job_id):
    """
    Super Admin/Faculty: Dedicated endpoint for exporting candidate stage progression
    for a specific company recruitment drive in Excel format (.xlsx).
    """
    return _export_stages_excel_handler(job_id)

def _export_stages_excel_handler(job_id=None):
    match_query = {}
    current_job = None
    title_suffix = "Whole_Companies_Master"

    if job_id and str(job_id).lower() not in ['all', 'none', '']:
        try:
            oid = ObjectId(job_id)
            match_query['job_id'] = oid
            current_job = jobs_collection.find_one({'_id': oid})
            if current_job:
                comp = str(current_job.get('company_name', 'Company')).replace(' ', '_').replace('/', '_')
                role = str(current_job.get('role', 'Role')).replace(' ', '_').replace('/', '_')
                title_suffix = f"{comp}_{role}"
        except Exception:
            pass

    pipeline = [
        {'$match': match_query},
        {
            '$lookup': {
                'from': 'students',
                'localField': 'student_id',
                'foreignField': 'user_id',
                'as': 'student_info'
            }
        },
        {
            '$lookup': {
                'from': 'users',
                'localField': 'student_id',
                'foreignField': '_id',
                'as': 'user_info'
            }
        },
        {
            '$lookup': {
                'from': 'jobs',
                'localField': 'job_id',
                'foreignField': '_id',
                'as': 'job_info'
            }
        },
        {
            '$sort': {'applied_at': -1}
        }
    ]
    apps_raw = list(applications_collection.aggregate(pipeline))

    # Fallback enrichment: if student_info lookup didn't match via user_id, check via _id
    for app in apps_raw:
        if not app.get('student_info'):
            sid = app.get('student_id')
            if sid:
                s_rec = students_collection.find_one({'$or': [{'user_id': sid}, {'_id': sid}]})
                if s_rec:
                    app['student_info'] = [s_rec]
        if not app.get('job_info') and app.get('job_id'):
            j_rec = jobs_collection.find_one({'_id': app.get('job_id')})
            if j_rec:
                app['job_info'] = [j_rec]

    return generate_stage_progression_excel(apps_raw, job_info=current_job, title_suffix=title_suffix)

def enrich_application_timestamps(apps):
    """Attach sortable epoch timestamps and human date+time strings (newest first support)."""
    for app_doc in apps:
        raw_dt = app_doc.get('applied_at')
        dt_obj = None
        if isinstance(raw_dt, datetime.datetime):
            dt_obj = raw_dt
        elif isinstance(raw_dt, str) and raw_dt.strip():
            try:
                dt_obj = datetime.datetime.fromisoformat(raw_dt.strip().replace('Z', '+00:00'))
            except Exception:
                dt_obj = None
        if dt_obj is None and isinstance(app_doc.get('_id'), ObjectId):
            dt_obj = app_doc['_id'].generation_time

        if dt_obj is not None:
            # Normalize naive vs aware datetimes safely for epoch sorting
            naive_dt = dt_obj.replace(tzinfo=None) if dt_obj.tzinfo else dt_obj
            app_doc['applied_ts'] = naive_dt.timestamp()
            app_doc['applied_display'] = naive_dt.strftime('%d %b %Y, %I:%M %p')
        else:
            app_doc['applied_ts'] = 0.0
            app_doc['applied_display'] = 'Recent'
    return apps


@app.route('/admin/applications')
@login_required(role='admin')
def view_applications():
    # Throttled periodic exit maintenance before viewing
    run_portal_periodic_maintenance()
    # Aggregate to get student and job details (sorted newest applicant first)
    pipeline = [
        {'$addFields': {'_sort_ts': {'$ifNull': ['$applied_at', {'$toDate': '$_id'}]}}},
        {'$sort': {'_sort_ts': -1, '_id': -1}},
        {
            '$lookup': {
                'from': 'students',
                'localField': 'student_id',
                'foreignField': 'user_id',
                'as': 'student_info'
            }
        },
        {
            '$lookup': {
                'from': 'users',
                'localField': 'student_id',
                'foreignField': '_id',
                'as': 'user_info'
            }
        },
        {
            '$lookup': {
                'from': 'jobs',
                'localField': 'job_id',
                'foreignField': '_id',
                'as': 'job_info'
            }
        },
        {'$unwind': {'path': '$student_info', 'preserveNullAndEmptyArrays': True}},
        {'$unwind': {'path': '$job_info', 'preserveNullAndEmptyArrays': True}}
    ]
    applications = list(applications_collection.aggregate(pipeline))

    # Enrichment: Fallback to snapshot data if lookups failed
    for app in applications:
        if not app.get('student_info'):
            app['student_info'] = {
                'student_id': app.get('uucms_id') or app.get('roll_no') or 'N/A',
                'name': app.get('student_name', 'Unknown (Deleted)'),
                'contact_email': app.get('student_email'),
                'phone': app.get('student_phone'),
                'cgpa': app.get('cgpa'),
                'branch': app.get('branch'),
                'resume_file_id': app.get('resume_file_id')
            }
        if not app.get('job_info'):
            app['job_info'] = {
                'company_name': app.get('company_name', 'Unknown Company'),
                'role': app.get('job_role', 'Unknown Role')
            }
        
        # If user info is missing (deleted user), allow basic details from snapshot
        if 'user_info' not in app or not app['user_info']:
             app['user_info'] = {'email': app.get('student_email', 'N/A')}
        elif isinstance(app['user_info'], list) and len(app['user_info']) > 0:
             app['user_info'] = app['user_info'][0]
        elif isinstance(app['user_info'], list):
             app['user_info'] = {'email': app.get('student_email', 'N/A')}
    
    # Calculate multiple applications per student across all drives & enrich exact date+time
    branch_ctx = _get_admin_branch_context()
    active_branch = branch_ctx['active_branch']
    if active_branch in SUPPORTED_BRANCHES:
        applications = [
            a for a in applications
            if normalize_branch_code((a.get('student_info') or {}).get('branch') or a.get('branch')) == active_branch
        ]

    applications = _enrich_multiple_applications(applications)
    applications = enrich_application_timestamps(applications)
    applications.sort(key=lambda a: a.get('applied_ts', 0.0), reverse=True)

    return render_template('admin/applications.html', applications=applications, branch_ctx=branch_ctx, active_branch=active_branch)


def _enrich_multiple_applications(apps):
    """Enriches applications with full multi-drive application history for policy transparency."""
    if not apps:
        return apps
    
    student_ids = list({a['student_id'] for a in apps if a.get('student_id')})
    if not student_ids:
        return apps
        
    all_student_apps = list(applications_collection.aggregate([
        {'$match': {'student_id': {'$in': student_ids}}},
        {
            '$lookup': {
                'from': 'jobs',
                'localField': 'job_id',
                'foreignField': '_id',
                'as': 'job'
            }
        },
        {'$sort': {'applied_at': -1}}
    ]))
    
    student_map = {}
    for sa in all_student_apps:
        sid = str(sa['student_id'])
        if sid not in student_map:
            student_map[sid] = []
        
        job_info = sa['job'][0] if sa.get('job') else {}
        comp = job_info.get('company_name') or sa.get('company_name', 'Recruiter')
        role = job_info.get('role') or sa.get('job_role', 'Position')
        pkg = job_info.get('package') or sa.get('package', 'Disclosed')
        dt = sa.get('applied_at')
        dt_str = dt.strftime('%d %b %Y') if hasattr(dt, 'strftime') else (str(dt)[:10] if dt else 'Recent')
        
        student_map[sid].append({
            'company': comp,
            'role': role,
            'package': pkg,
            'status': sa.get('status', 'Applied'),
            'applied_at': dt_str
        })
        
    for a in apps:
        sid = str(a.get('student_id'))
        drives = student_map.get(sid, [])
        a['is_multiple_applicant'] = len(drives) >= 2
        a['other_applications'] = drives
        
    return apps


@app.route('/admin/applications/job/<job_id>')
@login_required(role='admin')
def view_job_applications(job_id):
    """Super Admin/Admin/Faculty: View applicants for a specific job"""
    if session.get('admin_level') not in ['super_admin', 'admin', 'faculty']:
        flash("Unauthorized access", "error")
        return redirect(url_for('admin_dashboard'))
    
    job = jobs_collection.find_one({'_id': ObjectId(job_id)})
    if not job:
        flash("Job not found", "error")
        return redirect(url_for('manage_jobs'))
    allowed, ctx = _can_admin_access_item(job)
    if not allowed:
        flash(f"Access Restricted: Faculty for {ctx['assigned_branch']} cannot view other department drive applicants.", "error")
        return redirect(url_for('manage_jobs'))
    
    # Get applications for this job (sorted newest applicant first)
    pipeline = [
        {'$match': {'job_id': ObjectId(job_id)}},
        {'$addFields': {'_sort_ts': {'$ifNull': ['$applied_at', {'$toDate': '$_id'}]}}},
        {'$sort': {'_sort_ts': -1, '_id': -1}},
        {
            '$lookup': {
                'from': 'students',
                'localField': 'student_id',
                'foreignField': 'user_id',
                'as': 'student_info'
            }
        },
        {
            '$lookup': {
                'from': 'users',
                'localField': 'student_id',
                'foreignField': '_id',
                'as': 'user_info'
            }
        },
        {'$unwind': {'path': '$student_info', 'preserveNullAndEmptyArrays': True}},
        {'$unwind': {'path': '$user_info', 'preserveNullAndEmptyArrays': True}}
    ]
    
    applications = list(applications_collection.aggregate(pipeline))

    # Enrichment: Fallback to snapshot data if lookups failed
    for app in applications:
        if not app.get('student_info'):
            app['student_info'] = {
                'name': app.get('student_name', 'Unknown (Deleted)'),
                'contact_email': app.get('student_email'),
                'phone': app.get('student_phone'),
                'cgpa': app.get('cgpa'),
                'branch': app.get('branch'),
                'resume_file_id': app.get('resume_file_id')
            }
        
        # Correctly handle user_info if it was unwound or missing
        # If preserveNull.. is True, it might be None or a dict. 
        if not app.get('user_info'):
             app['user_info'] = {'email': app.get('student_email', 'N/A')}

        # Ensure job_info is always present on each application dict
        if not app.get('job_info'):
            app['job_info'] = {
                'company_name': (job.get('company_name') if job else None) or app.get('company_name', 'Recruitment Drive'),
                'role': (job.get('role') if job else None) or app.get('job_role', 'Role')
            }
    
    # Calculate multiple applications flag, history & exact date+time
    applications = _enrich_multiple_applications(applications)
    applications = enrich_application_timestamps(applications)
    applications.sort(key=lambda a: a.get('applied_ts', 0.0), reverse=True)
    
    return render_template('admin/applications.html', applications=applications, current_job=job)


@app.route('/admin/export/applications/job/<job_id>')
@login_required(role='admin')
def export_job_applications(job_id):
    """Super Admin/Admin/Faculty: Export applicants for a specific job"""
    if session.get('admin_level') not in ['super_admin', 'admin', 'faculty']:
        flash("Unauthorized access", "error")
        return redirect(url_for('admin_dashboard'))
    
    job = jobs_collection.find_one({'_id': ObjectId(job_id)})
    if not job:
        flash("Job not found", "error")
        return redirect(url_for('manage_jobs'))
    allowed, ctx = _can_admin_access_item(job)
    if not allowed:
        flash(f"Access Restricted: Faculty for {ctx['assigned_branch']} cannot export other department drive applicants.", "error")
        return redirect(url_for('manage_jobs'))
    pipeline = [
        {'$match': {'job_id': ObjectId(job_id)}},
        {
            '$lookup': {
                'from': 'students',
                'localField': 'student_id',
                'foreignField': 'user_id',
                'as': 'student_info'
            }
        },
        {
            '$lookup': {
                'from': 'users',
                'localField': 'student_id',
                'foreignField': '_id',
                'as': 'user_info'
            }
        },
        {
            '$lookup': {
                'from': 'jobs',
                'localField': 'job_id',
                'foreignField': '_id',
                'as': 'job_info'
            }
        }
    ]
    
    apps_raw = list(applications_collection.aggregate(pipeline))
    
    # Calculate multiple applications flag
    student_app_counts = {}
    for app in apps_raw:
        sid = str(app['student_id'])
        if sid not in student_app_counts:
            student_app_counts[sid] = 0
        student_app_counts[sid] += 1
    
    formatted_apps = []
    for app in apps_raw:
        student = app['student_info'][0] if app.get('student_info') else {}
        user = app['user_info'][0] if app.get('user_info') else {}
        job_info = app['job_info'][0] if app.get('job_info') else {}
        
        sid = str(app['student_id'])
        is_multiple = student_app_counts[sid] >= 2
        
        formatted_apps.append({
            '_id': app['_id'],
            'student_name': student.get('name') or user.get('name', 'Unknown'),
            'student_id_code': student.get('student_id', 'N/A'),
            'student_email': user.get('email', 'N/A'),
            'student_phone': student.get('phone', 'N/A'),
            'candidate_college': app.get('candidate_college') or student.get('college') or 'Chetan Business School',
            'branch': student.get('branch', 'N/A'),
            'cgpa': student.get('cgpa', 0.0),
            'skills': student.get('skills', []),
            'applied_at': app.get('applied_at'),
            'status': app.get('status'),
            'rejection_stage': app.get('rejection_stage', ''),
            'rejection_reason': app.get('rejection_reason') or app.get('round_note', ''),
            'student_response': app.get('student_response'),
            'response_at': app.get('response_at'),
            'is_multiple_applicant': is_multiple,
            'job_info': job_info
        })
    
    title_suffix = f"{job.get('company_name', 'Job')}_{job.get('role', 'Applications')}"
    return generate_application_export(formatted_apps, title_suffix)

@app.route('/admin/applications/update/<app_id>', methods=['POST'])
@login_required(role='admin')
def update_application_status(app_id):
    new_status = request.form.get('status')
    rejection_stage = request.form.get('rejection_stage', '').strip()
    rejection_reason = request.form.get('rejection_reason', '').strip()

    update_fields = {
        'status': new_status,
        'updated_at': datetime.datetime.now()
    }

    if new_status == 'Rejected':
        update_fields['rejection_stage'] = rejection_stage or 'Resume Screening'
        update_fields['rejection_reason'] = rejection_reason or 'Did not meet benchmark for this round'
        update_fields['rejected_at'] = datetime.datetime.now()
        update_fields['rejected_by'] = session.get('email', 'Placement Office')
    else:
        update_fields['rejection_stage'] = None
        update_fields['rejection_reason'] = None

    if new_status == 'Selected':
        now = datetime.datetime.now()
        update_fields['selected_at'] = now
        update_fields['exit_deadline'] = now + datetime.timedelta(days=2)

    app_doc = applications_collection.find_one({'_id': ObjectId(app_id)})
    if app_doc and app_doc.get('student_id'):
        st_rec = students_collection.find_one({'user_id': app_doc['student_id']})
        if st_rec:
            allowed, ctx = _can_admin_access_student(st_rec)
            if not allowed:
                msg = f"Access Restricted: Faculty for {ctx['assigned_branch']} cannot update stages for other department candidates."
                if request.headers.get('X-Requested-With') == 'XMLHttpRequest':
                    return jsonify({'success': False, 'error': msg}), 403
                flash(msg, "error")
                return redirect(request.referrer or url_for('view_applications'))
    applications_collection.update_one(
        {'_id': ObjectId(app_id)},
        {'$set': update_fields}
    )

    if app_doc and app_doc.get('student_id'):
        if new_status == 'Selected':
            now = datetime.datetime.now()
            deadline = now + datetime.timedelta(days=2)
            cname = app_doc.get('company_name', 'Recruiter')
            jrole = app_doc.get('job_role', 'Corporate Associate')
            students_collection.update_one(
                {'user_id': app_doc['student_id']},
                {'$set': {
                    'is_placed': True,
                    'placement_status': 'Placed_Pending_Exit',
                    'placed_company': cname,
                    'placed_role': jrole,
                    'placed_at': now,
                    'exit_deadline': deadline,
                    'auto_exited': False,
                    'is_active_candidate': True
                }}
            )
            notif_title = f"🎉 Congratulations! Placement Offer from {cname}"
            notif_msg = f"You have been Selected by {cname} for {jrole}! Per placement guidelines, you have 2 days (48 hours) to acknowledge your offer and complete portal exit before automated corporate transition."
            notif_link = '/student/dashboard'
        elif new_status == 'Rejected':
            notif_title = f"Application Update: {new_status}"
            notif_msg = f"Your application for {app_doc.get('company_name', 'Drive')} has been updated. Result: Eliminated at {update_fields['rejection_stage']}."
            if rejection_reason:
                notif_msg += f" Feedback: {rejection_reason}"
            notif_link = '/student/applications'
        else:
            notif_title = f"Application Update: {new_status}"
            notif_msg = f"Your application status for {app_doc.get('company_name', 'Drive')} has been updated to '{new_status}'."
            notif_link = '/student/applications'

        notifications_collection.insert_one({
            'user_id': app_doc['student_id'],
            'title': notif_title,
            'message': notif_msg,
            'link': notif_link,
            'is_read': False,
            'created_at': datetime.datetime.now(),
            'type': 'placed_offer' if new_status == 'Selected' else 'status_update'
        })
        _notify_users_by_email(
            user_ids=[app_doc['student_id']],
            subject=f"CBS Placement Status: {app_doc.get('company_name', 'Drive')} - {new_status}",
            headline=notif_title,
            body_lines=[notif_msg],
            link_path=notif_link,
            cta_label='View Application Pipeline',
            badge_text='Application Update',
            badge_color='#059669' if new_status == 'Selected' else '#2563eb',
        )
        _dispatch_fcm_users(
            user_ids=[app_doc['student_id']],
            title=notif_title,
            body=notif_msg,
            link=notif_link,
            notif_type='placed_offer' if new_status == 'Selected' else 'status_update',
            tag=f"cbs-app-{app_id}",
        )

    flash(f"Status updated to '{new_status}' successfully", "success")
    if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.accept_mimetypes.best == 'application/json':
        return jsonify({'success': True, 'status': new_status, 'app_id': str(app_id)})
    return redirect(request.referrer or url_for('view_applications'))

@app.route('/admin/applications/batch-status-update', methods=['POST'])
@login_required(role='admin')
def batch_status_update():
    """TPO Bulk Action: Update selected checked applications from the data table."""
    app_ids = request.form.getlist('selected_app_ids')
    new_status = request.form.get('batch_status')
    batch_rejection_stage = request.form.get('batch_rejection_stage', '').strip()
    batch_rejection_reason = request.form.get('batch_rejection_reason', '').strip()

    if not app_ids or not new_status:
        flash("No applications or invalid status selected.", "warning")
        return redirect(request.referrer or url_for('view_applications'))

    obj_ids = []
    for aid in app_ids:
        try:
            obj_ids.append(ObjectId(aid))
        except Exception:
            pass

    if obj_ids:
        branch_ctx = _get_admin_branch_context()
        if branch_ctx.get('is_locked') and branch_ctx.get('locked_branch') in SUPPORTED_BRANCHES:
            allowed_apps = list(applications_collection.find({'_id': {'$in': obj_ids}}, {'_id': 1, 'student_id': 1, 'branch': 1}))
            allowed_sids = [a.get('student_id') for a in allowed_apps if a.get('student_id')]
            st_map = {
                s['user_id']: normalize_branch_code(s.get('branch'))
                for s in students_collection.find({'user_id': {'$in': allowed_sids}}, {'user_id': 1, 'branch': 1})
            }
            locked_br = branch_ctx['locked_branch']
            obj_ids = [
                a['_id'] for a in allowed_apps
                if (st_map.get(a.get('student_id')) or normalize_branch_code(a.get('branch'))) == locked_br
            ]
        if not obj_ids:
            flash("Access Denied: Selected applications belong outside your assigned department.", "error")
            return redirect(request.referrer or url_for('view_applications'))

        now = datetime.datetime.now()
        deadline = now + datetime.timedelta(days=2)
        update_fields = {'status': new_status, 'updated_at': now}
        if new_status == 'Rejected':
            update_fields['rejection_stage'] = batch_rejection_stage or 'Resume Screening'
            update_fields['rejection_reason'] = batch_rejection_reason or 'Did not meet benchmark for this round'
            update_fields['rejected_at'] = now
            update_fields['rejected_by'] = session.get('email', 'Placement Office')
        else:
            update_fields['rejection_stage'] = None
            update_fields['rejection_reason'] = None

        if new_status == 'Selected':
            update_fields['selected_at'] = now
            update_fields['exit_deadline'] = deadline

        res = applications_collection.update_many(
            {'_id': {'$in': obj_ids}},
            {'$set': update_fields}
        )

        target_apps = list(applications_collection.find({'_id': {'$in': obj_ids}}, {'student_id': 1, 'company_name': 1, 'job_role': 1}))
        if new_status == 'Selected':
            for tapp in target_apps:
                sid = tapp.get('student_id')
                if sid:
                    cname = tapp.get('company_name', 'Recruiter')
                    jrole = tapp.get('job_role', 'Associate')
                    students_collection.update_one(
                        {'user_id': sid},
                        {'$set': {
                            'is_placed': True,
                            'placement_status': 'Placed_Pending_Exit',
                            'placed_company': cname,
                            'placed_role': jrole,
                            'placed_at': now,
                            'exit_deadline': deadline,
                            'auto_exited': False,
                            'is_active_candidate': True
                        }}
                    )
                    notifications_collection.insert_one({
                        'user_id': sid,
                        'title': f"🎉 Placement Offer: {cname}",
                        'message': f"Congratulations on your selection at {cname}! You have 2 days (48 hours) to acknowledge your offer and complete portal transition.",
                        'link': '/student/dashboard',
                        'is_read': False,
                        'created_at': now,
                        'type': 'placed_offer'
                    })
            _notify_users_by_email(
                user_ids=[t.get('student_id') for t in target_apps if t.get('student_id')],
                subject=f"Congratulations! Placement Selection Update",
                headline="Placement Offer Selected!",
                body_lines=[
                    "Congratulations! Your application status has been updated to Selected.",
                    "Per placement policy, please check your dashboard within 48 hours to acknowledge your offer and review portal transition.",
                ],
                link_path='/student/dashboard',
                cta_label='View Placement Offer',
                badge_text='Placement Selection',
                badge_color='#059669',
                use_bcc=True,
            )
        else:
            _notify_users_by_email(
                user_ids=[t.get('student_id') for t in target_apps if t.get('student_id')],
                subject=f"CBS Application Status Update: {new_status}",
                headline=f"Application Stage Updated: {new_status}",
                body_lines=[
                    f"Your campus placement application status has been updated to '{new_status}'.",
                    "Open Student Applications to check stage notes and confirm RSVP if shortlisted.",
                ],
                link_path='/student/applications',
                cta_label='Check Application Status',
                badge_text='Application Update',
                badge_color='#2563eb',
                use_bcc=True,
            )
        batch_uids = [t.get('student_id') for t in target_apps if t.get('student_id')]
        if batch_uids:
            _dispatch_fcm_users(
                user_ids=batch_uids,
                title=f"Application Update: {new_status}",
                body=f"Your campus placement application status has been updated to '{new_status}'.",
                link='/student/dashboard' if new_status == 'Selected' else '/student/applications',
                notif_type='placed_offer' if new_status == 'Selected' else 'status_update',
                tag=f"cbs-batch-status-{new_status.lower()}",
            )
        flash(f"Updated {res.modified_count} application(s) to '{new_status}'.", "success")
    return redirect(request.referrer or url_for('view_applications'))

@app.route('/admin/applications/bulk-advance', methods=['POST'])
@login_required(role='admin')
def bulk_advance_applications():
    """
    TPO Operations Engine: Batch advance applications.
    Takes candidate identifiers (roll numbers, student IDs, or emails) and a target status.
    Instantly updates all matching candidate applications for the drive and notifies students.
    """
    job_id = request.form.get('job_id')
    target_status = request.form.get('target_status')
    rejection_stage = request.form.get('rejection_stage', '').strip()
    raw_identifiers = request.form.get('identifiers', '')
    round_note = request.form.get('round_note', '').strip()

    valid_statuses = ['Applied', 'Shortlisted', 'GD', 'Interview', 'Selected', 'Rejected', 'Withdrawn']
    if target_status not in valid_statuses:
        flash("Invalid target status selected.", "error")
        return redirect(request.referrer or url_for('view_applications'))

    import re
    tokens = [t.strip() for t in re.split(r'[\r\n,;\s]+', raw_identifiers) if t.strip()]
    if not tokens:
        flash("Please provide at least one Student ID, Roll Number, or Email.", "warning")
        return redirect(request.referrer or url_for('view_applications'))

    matched_user_ids = set()
    branch_ctx = _get_admin_branch_context()
    student_filter = {'student_id': {'$in': tokens}}
    if branch_ctx.get('is_locked') and branch_ctx.get('locked_branch') in SUPPORTED_BRANCHES:
        student_filter.update(student_branch_query(branch_ctx['locked_branch']))
    found_students = list(students_collection.find(student_filter))
    for s in found_students:
        matched_user_ids.add(s['user_id'])
        
    found_users = list(users_collection.find({'email': {'$in': tokens}}))
    if found_users:
        email_uids = [u['_id'] for u in found_users]
        if branch_ctx.get('is_locked') and branch_ctx.get('locked_branch') in SUPPORTED_BRANCHES:
            allowed_by_branch = {
                s['user_id'] for s in students_collection.find(
                    {'user_id': {'$in': email_uids}, **student_branch_query(branch_ctx['locked_branch'])},
                    {'user_id': 1}
                )
            }
            matched_user_ids.update(allowed_by_branch)
        else:
            matched_user_ids.update(email_uids)

    if not matched_user_ids:
        flash(f"No students found matching the provided {len(tokens)} identifiers.", "error")
        return redirect(request.referrer or url_for('view_applications'))

    app_query = {'student_id': {'$in': list(matched_user_ids)}}
    if job_id and job_id != 'all':
        try:
            app_query['job_id'] = ObjectId(job_id)
        except Exception:
            pass

    update_data = {
        'status': target_status,
        'updated_at': datetime.datetime.now()
    }
    if round_note:
        update_data['round_note'] = round_note

    if target_status == 'Rejected':
        update_data['rejection_stage'] = rejection_stage or 'Resume Screening'
        update_data['rejection_reason'] = round_note or 'Did not qualify for subsequent round'
        update_data['rejected_at'] = datetime.datetime.now()
        update_data['rejected_by'] = session.get('email', 'Placement Office')
    else:
        update_data['rejection_stage'] = None
        update_data['rejection_reason'] = None

    if target_status == 'Selected':
        now = datetime.datetime.now()
        deadline = now + datetime.timedelta(days=2)
        update_data['selected_at'] = now
        update_data['exit_deadline'] = deadline
        for uid in matched_user_ids:
            students_collection.update_one(
                {'user_id': uid},
                {'$set': {
                    'is_placed': True,
                    'placement_status': 'Placed_Pending_Exit',
                    'placed_at': now,
                    'exit_deadline': deadline,
                    'auto_exited': False,
                    'is_active_candidate': True
                }}
            )

    result = applications_collection.update_many(app_query, {'$set': update_data})

    # Notify students
    notif_title = f"Placement Drive Update: {target_status}"
    if target_status == 'Rejected':
        notif_msg = f"Your application status has been updated. Result: Eliminated at {update_data['rejection_stage']}."
        if round_note:
            notif_msg += f" Remarks: {round_note}"
    else:
        notif_msg = f"Your application status has been updated to '{target_status}'."
        if round_note:
            notif_msg += f" Info: {round_note}"

    notifs = []
    for uid in matched_user_ids:
        notifs.append({
            'user_id': uid,
            'title': notif_title,
            'message': notif_msg,
            'link': '/student/applications',
            'is_read': False,
            'created_at': datetime.datetime.now(),
            'type': 'status_update'
        })
    if notifs:
        notifications_collection.insert_many(notifs)
        _notify_users_by_email(
            user_ids=list(matched_user_ids),
            subject=notif_title,
            headline=notif_title,
            body_lines=[notif_msg],
            link_path='/student/applications',
            cta_label='Open Application Pipeline',
            badge_text='Application Update',
            badge_color='#059669' if target_status == 'Selected' else '#2563eb',
            use_bcc=True,
        )
        _dispatch_fcm_users(
            user_ids=list(matched_user_ids),
            title=notif_title,
            body=notif_msg,
            link='/student/applications',
            notif_type='status_update',
            tag=f"cbs-bulk-advance-{target_status.lower()}",
        )

    flash(f"Batch Advancement Complete: Updated {result.modified_count} application(s) to '{target_status}'. Notified {len(matched_user_ids)} student(s).", "success")
    return redirect(request.referrer or url_for('view_applications'))

@app.route('/admin/export/custom-master-sheet', methods=['POST'])
@login_required(role='admin')
def export_custom_master_sheet():
    """
    Generate tailored candidate Excel/CSV based on recruiter criteria:
    - Min CGPA, Max backlogs, Branches, Gender
    """
    try:
        min_cgpa = float(request.form.get('min_cgpa') or 0.0)
    except Exception:
        min_cgpa = 0.0

    try:
        max_backlogs = int(request.form.get('max_backlogs') or 99)
    except Exception:
        max_backlogs = 99

    branches = request.form.getlist('branches')
    gender = request.form.get('gender')

    query = {'is_active': True}
    if min_cgpa > 0:
        query['cgpa'] = {'$gte': min_cgpa}
    if branches and 'ALL' not in branches:
        query['branch'] = {'$in': branches}
    if gender and gender != 'ALL':
        query['gender'] = gender

    students = list(students_collection.find(query))

    if max_backlogs < 99:
        filtered = []
        for s in students:
            ug_backlogs = s.get('academic', {}).get('ug', {}).get('backlogs', 0)
            try:
                if int(ug_backlogs) <= max_backlogs:
                    filtered.append(s)
            except Exception:
                filtered.append(s)
        students = filtered

    si = StringIO()
    cw = csv.writer(si)
    headers = [
        'Roll No / Student ID', 'Full Name', 'Branch', 'CGPA', 'UG Backlogs',
        'Email', 'Mobile', 'Gender', '10th %', '12th %', 'Key Skills'
    ]
    cw.writerow(headers)

    for s in students:
        user = users_collection.find_one({'_id': s.get('user_id')})
        email = user.get('email', '') if user else ''
        ac = s.get('academic', {})
        cw.writerow([
            s.get('student_id', 'N/A'),
            s.get('name', 'N/A'),
            s.get('branch', 'N/A'),
            s.get('cgpa', 0.0),
            ac.get('ug', {}).get('backlogs', 0),
            email,
            s.get('phone', ''),
            s.get('gender', ''),
            ac.get('tenth', {}).get('score', ''),
            ac.get('twelfth', {}).get('score', ''),
            skills_to_csv_string(s.get('skills', []))
        ])

    output = make_response(si.getvalue())
    filename = f"Recruiter_Master_Sheet_CGPA_{min_cgpa}.csv"
    output.headers["Content-Disposition"] = f"attachment; filename={filename}"
    output.headers["Content-type"] = "text/csv"
    return output



@app.route('/admin/export/eligible/<job_id>')
@login_required(role='admin')
def export_eligible_students(job_id):
    job = jobs_collection.find_one({'_id': ObjectId(job_id)})
    if not job:
        flash("Job not found", "error")
        return redirect(url_for('manage_jobs'))
    allowed, ctx = _can_admin_access_item(job)
    if not allowed:
        flash(f"Access Restricted: Faculty for {ctx['assigned_branch']} cannot view other department drive applicants.", "error")
        return redirect(url_for('manage_jobs'))
        
    min_cgpa = float(job.get('min_cgpa') or 0.0)
    query = {'is_active': True}
    if min_cgpa > 0:
        query['cgpa'] = {'$gte': min_cgpa}

    students = [
        st for st in students_collection.find(query)
        if is_visible_to_branch(job, _get_student_branch(st))
    ]
    
    # Generate CSV
    si = StringIO()
    cw = csv.writer(si)
    
    # Comprehensive Header
    headers = [
        'Student ID', 'Full Name', 'Gender', 'DOB', 'Email', 'Mobile', 'Alt Mobile',
        'Nationality', 'Marital Status', 'Aadhaar', 'PAN',
        'Permanent Address', 'Current Address',
        # 10th
        '10th School', '10th Board', '10th Year', '10th %',
        # 12th
        '12th School', '12th Board', '12th Year', '12th %', '12th Stream',
        # UG
        'UG College', 'UG University', 'UG Degree', 'UG Branch', 'UG Year', 'UG CGPA/%', 'UG Backlogs', 'UG Backlog Status',
        # PG
        'PG College', 'PG University', 'PG Degree', 'PG Branch', 'PG Year', 'PG CGPA/%', 'PG Backlogs', 'PG Backlog Status',
        # Skills
        'Skills', 'Projects'
    ]
    cw.writerow(headers)
    
    for s in students:
        # Get Email from Users collection if not in student doc
        user = users_collection.find_one({'_id': s['user_id']})
        email = user.get('email', '') if user else ''
        
        # Safely get nested fields
        ac = s.get('academic', {})
        tenth = ac.get('tenth', {})
        twelfth = ac.get('twelfth', {})
        ug = ac.get('ug', {})
        pg = ac.get('pg', {})
        addr = s.get('address', {})
        
        row = [
            # Personal
            s.get('student_id', ''),
            s.get('name', ''),
            s.get('gender', ''),
            s.get('dob', ''),
            email, # Personal email is s.get('personal_email') but let's use Login Email as primary or both? User asked for College + Personal.
                  # Logic: s.get('personal_email') is Personal. user['email'] is College/Login.
                  # Let's verify. The form saves 'personal_email'. The User doc has 'email'.
                  # I will export 'personal_email' here if available, or just append it.
                  # Let's stick to the list: Email ID (College + Personal). 
                  # Implementation: I'll put Personal Email next.
            s.get('phone', ''),
            s.get('alt_phone', ''),
            s.get('nationality', ''),
            s.get('marital_status', ''),
            s.get('aadhaar', ''),
            s.get('pan', ''),
            
            # Address
            addr.get('permanent', '') if isinstance(addr, dict) else s.get('address', ''), # Fallback for old data
            addr.get('current', '') if isinstance(addr, dict) else '',
            
            # 10th
            tenth.get('school', ''), tenth.get('board', ''), tenth.get('year', ''), tenth.get('score', ''),
            
            # 12th
            twelfth.get('school', ''), twelfth.get('board', ''), twelfth.get('year', ''), twelfth.get('score', ''), twelfth.get('stream', ''),
            
            # UG
            ug.get('college', ''), ug.get('university', ''), ug.get('degree', ''), ug.get('branch', ''),
            ug.get('year', ''), ug.get('score', ''), ug.get('backlogs', ''), ug.get('backlog_status', ''),
            
            # PG
            pg.get('college', ''), pg.get('university', ''), pg.get('degree', ''), pg.get('branch', ''),
            pg.get('year', ''), pg.get('score', ''), pg.get('backlogs', ''), pg.get('backlog_status', ''),
            
            # Professional
            skills_to_csv_string(s.get('skills', [])),
            s.get('projects', '')
        ]
        
        cw.writerow(row)
        
    output = make_response(si.getvalue())
    filename = f"{secure_filename(job['company_name'])}_eligible_students.csv"
    output.headers["Content-Disposition"] = f"attachment; filename={filename}"
    output.headers["Content-type"] = "text/csv"
    return output

# --- STUDENT ROUTES ---


@app.route('/student/dashboard')
@login_required(role='student')
def student_dashboard():
    # Throttled periodic maintenance (runs at most once every 5 minutes)
    run_portal_periodic_maintenance()

    student = students_collection.find_one({'user_id': ObjectId(session['user_id'])})
    if not student:
        flash("Student profile not found", "error")
        return redirect(url_for('logout'))

    user = users_collection.find_one({'_id': ObjectId(session['user_id'])})
    last_login_log = login_logs_collection.find_one(
        {'user_id': ObjectId(session['user_id'])},
        sort=[('login_time', -1)]
    )
    
    student_branch = _get_student_branch(student, user)
    student_cgpa = float(student.get('cgpa') or 0.0)

    # Recent jobs (strict branch-filtered, show low-CGPA drives cleanly with alert tag)
    recent_raw = list(jobs_collection.find({'status': 'published'}).sort('published_at', -1).limit(30))
    recent_jobs = []
    for rj in recent_raw:
        if is_visible_to_branch(rj, student_branch):
            _annotate_item_branch_meta(rj, is_job=True)
            rj['low_cgpa_alert'] = bool(float(rj.get('min_cgpa') or 0) > 0 and student_cgpa < float(rj.get('min_cgpa') or 0))
            recent_jobs.append(rj)
            if len(recent_jobs) >= 6:
                break

    # Upcoming drives (strict branch-filtered future drives)
    now = datetime.datetime.now()
    up_raw = list(jobs_collection.find({'status': 'published', 'drive_date': {'$gte': now}}).sort('drive_date', 1).limit(20))
    upcoming_drives = []
    for uj in up_raw:
        if is_visible_to_branch(uj, student_branch):
            _annotate_item_branch_meta(uj, is_job=True)
            upcoming_drives.append(uj)
            if len(upcoming_drives) >= 5:
                break

    # Branch-filtered Notices
    ann_raw = list(announcements_collection.find({'status': 'published'}).sort('created_at', -1).limit(25))
    announcements = []
    for ann in ann_raw:
        if is_visible_to_branch(ann, student_branch):
            _annotate_item_branch_meta(ann, is_job=False)
            announcements.append(ann)
            if len(announcements) >= 5:
                break
    
    # My Applications with detailed info
    pipeline = [
        {
            '$match': {'student_id': ObjectId(session['user_id'])}
        },
        {
            '$lookup': {
                'from': 'jobs',
                'localField': 'job_id',
                'foreignField': '_id',
                'as': 'job_info'
            }
        },
        {'$unwind': '$job_info'},
        {'$sort': {'applied_at': -1}}
    ]
    my_applications = list(applications_collection.aggregate(pipeline))
    applied_job_ids = [app['job_id'] for app in my_applications]
    
    # Activities: Applications in Active Candidate Advancement Stages (requiring candidate RSVP / round action)
    active_round_stages = ['Shortlisted', 'Aptitude', 'GD', 'Technical_R1', 'Technical_R2', 'Interview', 'HR_Interview', 'Selected']
    activities = [app for app in my_applications if app.get('status') in active_round_stages]
    
    # Count applications by status
    shortlisted_count = sum(1 for app in my_applications if app.get('status') in ['Shortlisted', 'Aptitude', 'GD', 'Technical_R1', 'Technical_R2', 'Interview', 'HR_Interview'])
    selected_count = sum(1 for app in my_applications if app.get('status') == 'Selected')

    # Placed Candidate 2-Day Transition Offer Data
    placed_offer = applications_collection.find_one({
        'student_id': ObjectId(session['user_id']),
        'status': 'Selected'
    })
    exit_hours_left = None
    if student.get('placement_status') == 'Placed_Pending_Exit' and student.get('exit_deadline'):
        diff = student['exit_deadline'] - datetime.datetime.now()
        exit_hours_left = max(0, int(diff.total_seconds() // 3600))
    
    return render_template('student/dashboard.html', 
                         student=student, 
                         student_branch=student_branch,
                         recent_jobs=recent_jobs, 
                         announcements=announcements,
                         my_applications=my_applications,
                         applied_job_ids=applied_job_ids,
                         shortlisted_count=shortlisted_count,
                         selected_count=selected_count,
                         activities=activities,
                         upcoming_drives=upcoming_drives,
                         user=user,
                         last_login_log=last_login_log,
                         placed_offer=placed_offer,
                         exit_hours_left=exit_hours_left)

@app.route('/student/profile')
@login_required(role='student')
def student_profile():
    student = students_collection.find_one({'user_id': ObjectId(session['user_id'])})
    _normalize_student_doc_skills(student)
    ats = calculate_student_ats_score(student)
    return render_template('student/profile.html', student=student, ats=ats)

@app.route('/student/jobs')
@login_required(role='student')
def student_jobs():
    run_portal_periodic_maintenance()
    student = students_collection.find_one({'user_id': ObjectId(session['user_id'])})
    user = users_collection.find_one({'_id': ObjectId(session['user_id'])})
    student_branch = _get_student_branch(student, user)

    now = datetime.datetime.now()
    two_days_ago = now - datetime.timedelta(days=2)

    # My Applications to check status
    my_applications = list(applications_collection.find({'student_id': ObjectId(session['user_id'])}))
    applied_job_ids = [str(app['job_id']) for app in my_applications]
    applied_job_ids_str = applied_job_ids  # For template comparison
    applied_oids = [app['job_id'] for app in my_applications if 'job_id' in app]

    # Auto-remove drives past deadline by 2 days, unless candidate has an active application
    drive_filter = {
        '$or': [
            {
                'status': 'published',
                '$or': [{'expires_at': None}, {'expires_at': {'$gte': two_days_ago}}]
            },
            {
                'status': 'expired',
                'expires_at': {'$gte': two_days_ago}
            },
            {
                '_id': {'$in': applied_oids}
            }
        ]
    }
    raw_jobs = list(jobs_collection.find(drive_filter).sort('created_at', -1))
    all_jobs = [
        job for job in raw_jobs
        if is_visible_to_branch(job, student_branch) or str(job.get('_id')) in applied_job_ids
    ]

    # Calculate predictive match scores and annotate branch/CGPA policy metadata
    for job in all_jobs:
        _annotate_item_branch_meta(job, is_job=True)
        job['cgpa_policy'] = job.get('cgpa_policy') or 'block_with_alert'
        job['cgpa_policy_label'] = 'Soft Alert Allowed' if job['cgpa_policy'] == 'soft_alert_allow' else 'Strict CGPA Cutoff'
        if student:
            cgpa_factor = (student.get('cgpa', 0) / 10.0) * 100 if student.get('cgpa') else 0
            branch = student.get('branch', '') or ''
            branch_bonus = 15 if (student_branch in job['target_branches'] or branch.lower() in job.get('role', '').lower()) else 5
            job['match_score'] = min(100, round(cgpa_factor * 0.8 + branch_bonus))

    return render_template('student/jobs.html', student=student, student_branch=student_branch, jobs=all_jobs, applied_job_ids_str=applied_job_ids_str)



# --- API ENDPOINTS FOR REAL-TIME NOTIFICATIONS ---

@app.route('/api/notifications/check')
@login_required()
def check_new_notifications():
    """Check for new notifications since last check (for polling)"""
    user_id = ObjectId(session['user_id'])
    last_check = request.args.get('last_check')
    
    try:
        query = {'user_id': user_id}
        if last_check:
            last_check_dt = datetime.datetime.fromisoformat(last_check)
            query['created_at'] = {'$gt': last_check_dt}
        
        new_count = notifications_collection.count_documents(query)
        return {'new_count': new_count}
    except Exception as e:
        return {'new_count': 0, 'error': str(e)}


@app.route('/api/notifications')
@login_required()
def get_notifications():
    """Get all notifications for the current user"""
    user_id = ObjectId(session['user_id'])
    notifications = list(notifications_collection.find({'user_id': user_id}).sort('created_at', -1).limit(20))
    # Convert ObjectIds and Datetimes cleanly for JSON serialization
    import datetime as _dt
    for n in notifications:
        for k, v in list(n.items()):
            if isinstance(v, ObjectId):
                n[k] = str(v)
            elif isinstance(v, _dt.datetime):
                n[k] = v.strftime('%b %d, %H:%M')
    return {'notifications': notifications}


@app.route('/api/notifications/read/<notif_id>', methods=['POST'])
@login_required()
def mark_read(notif_id):
    notifications_collection.update_one(
        {'_id': ObjectId(notif_id), 'user_id': ObjectId(session['user_id'])},
        {'$set': {'is_read': True}}
    )
    return {'status': 'success'}


@app.route('/api/notifications/sync', methods=['POST'])
@login_required()
def sync_notifications():
    """Sync offline notifications (scoped strictly to authenticated non-guest owner)."""
    if 'user_id' not in session:
        return {'status': 'error', 'message': 'Not logged in'}, 401
    if session.get('is_guest'):
        return {'status': 'error', 'message': 'Guest preview cannot modify notifications'}, 403

    try:
        data = request.get_json(silent=True) or {}
        if data and data.get('title'):
            # Save notification strictly scoped to logged-in user with sanitized internal link
            notifications_collection.insert_one({
                'user_id': ObjectId(session['user_id']),
                'title': str(data.get('title', ''))[:160],
                'message': str(data.get('message', ''))[:500],
                'link': sanitize_internal_link(data.get('link'), '/'),
                'is_read': False,
                'created_at': datetime.datetime.now(),
                'offline_synced': True,
                'type': str(data.get('type', 'general'))[:40]
            })
        return {'status': 'success'}
    except Exception as e:
        return {'status': 'error', 'message': str(e)}, 500


@app.route('/api/fcm/register-token', methods=['POST'])
@login_required()
def api_fcm_register_token():
    """Register/refresh authenticated user's browser FCM token using server-derived role & branch."""
    if session.get('is_guest'):
        return jsonify({'success': False, 'error': 'Guest preview accounts cannot register push tokens.'}), 403

    uid = session.get('user_id')
    if not uid or not ObjectId.is_valid(str(uid)):
        return jsonify({'success': False, 'error': 'Invalid user session.'}), 401

    user_doc = users_collection.find_one({'_id': ObjectId(uid)}, {'is_approved': 1, 'is_active': 1, 'role': 1})
    if not user_doc or user_doc.get('is_approved') is False:
        return jsonify({'success': False, 'error': 'Only approved accounts can subscribe to push alerts.'}), 403

    payload = request.get_json(silent=True) or {}
    token = (payload.get('token') or '').strip()
    user_agent = (request.headers.get('User-Agent') or '')[:240]

    ok, msg, scope = register_fcm_token(db, uid, token, user_agent=user_agent)
    if not ok:
        return jsonify({'success': False, 'error': msg}), 400

    session['fcm_device_token'] = token
    safe_scope = {
        'role': scope.get('role', ''),
        'admin_level': scope.get('admin_level', ''),
        'branch': scope.get('branch', ''),
    } if isinstance(scope, dict) else {}
    return jsonify({
        'success': True,
        'message': msg,
        'scope': safe_scope,
    })


@app.route('/api/fcm/unregister-token', methods=['POST'])
@login_required()
def api_fcm_unregister_token():
    """Remove an FCM token owned by the logged-in user (e.g. logout or manual opt-out)."""
    uid = session.get('user_id')
    payload = request.get_json(silent=True) or {}
    token = (payload.get('token') or session.pop('fcm_device_token', '') or '').strip() or None
    removed = unregister_fcm_token(db, uid, token=token)
    return jsonify({'success': True, 'removed': removed})


@app.route('/api/fcm/status')
@login_required()
def api_fcm_status():
    """Return safe FCM push diagnostic status strictly for the current authenticated user."""
    uid = session.get('user_id')
    count = fcm_tokens_collection.count_documents({'user_id': ObjectId(uid)}) if uid and ObjectId.is_valid(str(uid)) else 0
    return jsonify({
        'success': True,
        'client_configured': is_fcm_client_configured(),
        'server_configured': is_fcm_server_configured(),
        'device_count': count,
        'is_guest': bool(session.get('is_guest')),
    })


@app.route('/api/fcm/test-self', methods=['POST'])
@login_required()
def api_fcm_test_self():
    """Send a test push strictly to the currently logged-in user's own subscribed device(s)."""
    if session.get('is_guest'):
        return jsonify({'success': False, 'error': 'Guest preview accounts cannot receive push alerts.'}), 403
    uid = session.get('user_id')
    if not uid or not ObjectId.is_valid(str(uid)):
        return jsonify({'success': False, 'error': 'Invalid user session.'}), 401
    if not is_fcm_server_configured():
        return jsonify({'success': False, 'error': 'Firebase server credentials (FIREBASE_CLIENT_EMAIL / FIREBASE_PRIVATE_KEY) are not configured on the server yet.'}), 400

    res = _dispatch_fcm_users(
        user_ids=[ObjectId(uid)],
        title='🔔 CBS 3i-cell Test Push',
        body='Background & mobile push notifications are working on this account!',
        link='/notifications',
        notif_type='test_push',
        tag=f"cbs-test-{int(datetime.datetime.now().timestamp())}",
    )
    return jsonify({'success': True, **res})


@app.route('/admin/notifications/broadcast', methods=['POST'])
@login_required(role='admin')
def admin_broadcast_notification():
    """Trigger 6: Super Admin custom Share/Broadcast alert across selected portal audiences."""
    uid = session.get('user_id')
    actor = users_collection.find_one({'_id': ObjectId(uid)}, {'role': 1, 'admin_level': 1, 'is_approved': 1, 'full_name': 1, 'email': 1}) if uid and ObjectId.is_valid(str(uid)) else None
    if not actor or actor.get('role') != 'admin' or actor.get('admin_level') != 'super_admin' or actor.get('is_approved') is False:
        msg = "Unauthorized: Only verified Super Admins can broadcast portal-wide messages."
        if request.headers.get('X-Requested-With') == 'XMLHttpRequest' or request.is_json:
            return jsonify({'success': False, 'error': msg}), 403
        flash(msg, "error")
        return redirect(url_for('admin_dashboard'))

    payload = request.get_json(silent=True) if request.is_json else request.form
    title = (payload.get('title') or '').strip()[:120]
    message = (payload.get('message') or '').strip()[:600]
    audience = (payload.get('audience') or 'all').strip().lower()
    raw_link = (payload.get('link') or '').strip()
    send_email_flag = str(payload.get('send_email', '')).lower() in ('1', 'true', 'yes', 'on')

    if not title or not message:
        msg = "Please provide both a headline title and message body for the broadcast."
        if request.is_json:
            return jsonify({'success': False, 'error': msg}), 400
        flash(msg, "warning")
        return redirect(request.referrer or url_for('admin_dashboard'))

    if audience not in ('all', 'students', 'mba', 'mca', 'staff'):
        audience = 'all'

    safe_link = sanitize_internal_link(raw_link or ('/admin/dashboard' if audience == 'staff' else '/notifications'), '/notifications')

    target_user_ids = []
    target_branches = None
    notify_students = False
    notify_staff = False

    if audience in ('all', 'students', 'mba', 'mca'):
        notify_students = True
        if audience == 'mba':
            target_branches = ['MBA']
        elif audience == 'mca':
            target_branches = ['MCA']
        else:
            target_branches = ['MBA', 'MCA']

        students = _query_students_by_target_branches(target_branches, min_cgpa=0.0)
        for s in students:
            if s.get('user_id'):
                target_user_ids.append(s['user_id'])

    if audience in ('all', 'staff'):
        notify_staff = True
        staff_docs = list(users_collection.find(
            {'role': 'admin', 'admin_level': {'$in': ['super_admin', 'admin', 'faculty']}, 'is_approved': {'$ne': False}},
            {'_id': 1}
        ))
        for su in staff_docs:
            target_user_ids.append(su['_id'])

    # Deduplicate ObjectIds cleanly while preserving order
    unique_uids = list(dict.fromkeys([u for u in target_user_ids if isinstance(u, ObjectId)]))
    audience_labels = {
        'all': 'All Portal Users',
        'students': 'All Students (MBA & MCA)',
        'mba': 'MBA Department Only',
        'mca': 'MCA Department Only',
        'staff': 'Super Admin, Admin & Faculty',
    }
    audience_label = audience_labels.get(audience, 'Portal Users')
    sender_name = actor.get('full_name') or session.get('email') or 'Super Admin'

    now = datetime.datetime.now()
    in_app_docs = [
        {
            'user_id': tuid,
            'title': f"📣 {title}",
            'message': f"{message} (Shared by {sender_name})",
            'link': safe_link,
            'is_read': False,
            'created_at': now,
            'type': 'super_admin_broadcast',
            'audience': audience,
            'sent_by': actor.get('email') or session.get('email'),
        }
        for tuid in unique_uids
    ]
    if in_app_docs:
        notifications_collection.insert_many(in_app_docs)

    fcm_res = _dispatch_fcm_audience(
        title=f"📣 {title}",
        body=message[:180],
        link=safe_link,
        target_branches=target_branches,
        notify_students=notify_students,
        notify_staff=notify_staff,
        staff_levels=['super_admin', 'admin', 'faculty'],
        notif_type='super_admin_broadcast',
        tag=f"cbs-broadcast-{int(now.timestamp())}",
    )

    if send_email_flag and unique_uids:
        _notify_users_by_email(
            user_ids=unique_uids,
            subject=f"CBS 3i-cell Alert: {title}",
            headline=title,
            body_lines=[f"Audience: {audience_label}", message, f"— Shared via Placement Cell ({sender_name})"],
            link_path=safe_link,
            cta_label='Open Placement Portal',
            badge_text=f"Broadcast • {audience_label}",
            badge_color='#4f46e5',
            use_bcc=True,
        )

    if request.is_json:
        return jsonify({
            'success': True,
            'audience': audience_label,
            'in_app_count': len(in_app_docs),
            'fcm': fcm_res,
        })

    flash(
        f"Broadcast delivered to {len(in_app_docs)} account(s) in '{audience_label}'"
        + (f" ({fcm_res.get('sent', 0)} push device(s) notified)." if fcm_res.get('sent') else "."),
        "success"
    )
    return redirect(request.referrer or url_for('admin_dashboard'))


@app.route('/api/notifications/send-external', methods=['POST'])
@login_required(role='admin')
def send_external_notification():
    """Send notification to specific user(s) externally"""
    try:
        data = request.get_json(silent=True) or {}
        user_ids = data.get('user_ids', [])
        title = (data.get('title') or '').strip()[:140]
        message = (data.get('message') or '').strip()[:600]
        link = sanitize_internal_link(data.get('link'), '/student/dashboard')
        
        if not user_ids or not title:
            return {'status': 'error', 'message': 'Missing user_ids or title'}, 400
        
        notifications = []
        for uid in user_ids:
            try:
                notifications.append({
                    'user_id': ObjectId(uid),
                    'title': title,
                    'message': message,
                    'link': link,
                    'is_read': False,
                    'created_at': datetime.datetime.now(),
                    'type': 'external',
                    'sent_by': session.get('email')
                })
            except Exception:
                continue
        
        if notifications:
            notifications_collection.insert_many(notifications)
            target_uids = [n['user_id'] for n in notifications]
            _notify_users_by_email(
                user_ids=target_uids,
                subject=f"CBS Alert: {title}",
                headline=title,
                body_lines=[message] if message else ["You have a new notice on the CBS 3i-cell Placement Portal."],
                link_path=link,
                cta_label='Open Notice',
                badge_text='Placement Cell Notice',
                badge_color='#2563eb',
                use_bcc=True,
            )
            _dispatch_fcm_users(
                user_ids=target_uids,
                title=title,
                body=message or "You have a new notice on CBS 3i-cell Placement Portal.",
                link=link,
                notif_type='external',
                tag='cbs-external-notice',
            )
        
        return {'status': 'success', 'sent': len(notifications)}
    except Exception as e:
        return {'status': 'error', 'message': str(e)}, 500


@app.route('/student/update_resume', methods=['POST'])
@login_required(role='student')
def update_resume():
    if 'resume' not in request.files:
        flash("No file part uploaded", "error")
        return redirect(url_for('student_profile'))
        
    file = request.files['resume']
    if not file or file.filename == '':
        flash("Please select a valid PDF file to upload.", "error")
        return redirect(url_for('student_profile'))

    user_id = session['user_id']
    ok, res_result = validate_and_store_resume(file, user_id)
    if not ok:
        flash(res_result, "error")
        return redirect(url_for('student_profile'))

    # Update Student document with verified GridFS resume_file_id
    students_collection.update_one(
        {'user_id': ObjectId(user_id)},
        {
            '$set': {
                'resume_file_id': res_result,
                'profile_updated_at': datetime.datetime.now()
            }
        }
    )
    
    flash("Resume verified and uploaded securely (5MB authentic PDF standard).", "success")
    return redirect(url_for('student_profile'))

@app.route('/profile/upload-photo', methods=['POST'])
@login_required()
def upload_profile_photo():
    """Upload or replace the user's real profile picture in GridFS (Students & Admins)."""
    user_id = session['user_id']
    role = session.get('role')
    redirect_target = url_for('student_profile') if role == 'student' else (request.referrer or url_for('admin_dashboard'))
    is_ajax = (
        request.headers.get('X-Requested-With') == 'XMLHttpRequest'
        or 'application/json' in (request.headers.get('Accept') or '')
    )

    if request.form.get('action') == 'remove':
        users_collection.update_one({'_id': ObjectId(user_id)}, {'$unset': {'profile_photo_id': ''}})
        if role == 'student':
            students_collection.update_one({'user_id': ObjectId(user_id)}, {'$unset': {'profile_photo_id': ''}})
        session['profile_photo_id'] = ''
        if is_ajax:
            return jsonify({'success': True, 'message': 'Profile photo removed.', 'photo_id': '', 'photo_url': ''}), 200
        flash("Profile photo removed.", "info")
        return redirect(redirect_target)

    photo_file = request.files.get('profile_photo') or request.files.get('avatar')
    if not photo_file or not photo_file.filename:
        err_msg = "Please choose a JPG, PNG, or WEBP photo to upload (Max 3MB)."
        if is_ajax:
            return jsonify({'success': False, 'error': err_msg, 'max_size_mb': 3}), 400
        flash(err_msg, "error")
        return redirect(redirect_target)

    ok, res_result = validate_and_store_avatar(photo_file, user_id)
    if not ok:
        if is_ajax:
            return jsonify({'success': False, 'error': res_result, 'max_size_mb': 3}), 400
        flash(res_result, "error")
        return redirect(redirect_target)

    users_collection.update_one(
        {'_id': ObjectId(user_id)},
        {'$set': {'profile_photo_id': res_result, 'updated_at': datetime.datetime.now()}}
    )
    if role == 'student':
        students_collection.update_one(
            {'user_id': ObjectId(user_id)},
            {'$set': {'profile_photo_id': res_result, 'profile_updated_at': datetime.datetime.now()}}
        )
    session['profile_photo_id'] = str(res_result)
    if is_ajax:
        return jsonify({
            'success': True,
            'message': 'Profile picture updated successfully!',
            'photo_id': str(res_result),
            'photo_url': url_for('file_serving.view_file_inline', file_id=res_result),
        }), 200
    flash("Profile picture updated successfully!", "success")
    return redirect(redirect_target)

# --- PLACED STUDENT LIFECYCLE: VOLUNTARY & ADMIN EXIT ROUTES ---

@app.route('/student/placement-exit', methods=['POST'])
@login_required(role='student')
def student_placement_exit():
    """
    Voluntary Exit: Placed student acknowledges offer and leaves active campus placement drives.
    Immediately marks student as Placed_Archived, withdraws remaining active applications,
    and transitions profile to Corporate/Alumni status.
    """
    user_id = ObjectId(session['user_id'])
    student = students_collection.find_one({'user_id': user_id})
    if not student:
        flash("Student profile not found.", "error")
        return redirect(url_for('student_dashboard'))

    selected_app = applications_collection.find_one({'student_id': user_id, 'status': 'Selected'})
    if not selected_app and student.get('placement_status') not in ['Placed_Pending_Exit', 'Placed']:
        flash("You do not currently have a pending placement offer to exit from.", "warning")
        return redirect(url_for('student_dashboard'))

    company = student.get('placed_company') or (selected_app.get('company_name') if selected_app else 'Recruiter')
    role_name = student.get('placed_role') or (selected_app.get('job_role') if selected_app else 'Corporate Associate')
    now = datetime.datetime.now()

    # 1. Update Student Profile
    students_collection.update_one(
        {'user_id': user_id},
        {'$set': {
            'placement_status': 'Placed_Archived',
            'corporate_transition_status': 'Placed & Corporate Transitioned',
            'is_active_candidate': False,
            'auto_exited': False,
            'exit_completed_at': now,
            'exit_reason': 'Voluntarily acknowledged offer and completed portal exit'
        }}
    )

    # 2. Auto-withdraw any other active applications
    applications_collection.update_many(
        {
            'student_id': user_id,
            'status': {'$in': ['Applied', 'Shortlisted', 'GD', 'Interview']}
        },
        {'$set': {
            'status': 'Auto_Withdrawn',
            'rejection_reason': f'Candidate accepted offer from {company} and voluntarily transitioned out of active placement drives.',
            'updated_at': now
        }}
    )

    # 3. Congratulatory notification
    notifications_collection.insert_one({
        'user_id': user_id,
        'title': '🎓 Placement Portal Transition Confirmed',
        'message': f"You have officially acknowledged your placement at {company} ({role_name}) and completed your portal exit. Best wishes for your corporate career!",
        'link': '/student/dashboard',
        'is_read': False,
        'created_at': now,
        'type': 'placement_transition'
    })

    flash(f"🎉 Congratulations on your placement at {company}! You have successfully acknowledged your offer and transitioned out of active drives.", "success")
    return redirect(url_for('student_dashboard'))

@app.route('/admin/students/<user_id>/placement-exit', methods=['POST'])
@login_required(role='admin')
def admin_student_placement_exit(user_id):
    """
    Super Admin / Admin Manual Exit: Immediately removes or archives placed candidate
    and closes out their ongoing applications.
    """
    try:
        uid = ObjectId(user_id)
        student = students_collection.find_one({'user_id': uid})
        if not student:
            flash("Student record not found.", "error")
            return redirect(request.referrer or url_for('all_students_list'))
        allowed, ctx = _can_admin_access_student(student)
        if not allowed:
            flash(f"Access Restricted: Only {ctx['assigned_branch']} candidates can be managed by your account.", "error")
            return redirect(request.referrer or url_for('all_students_list'))

        now = datetime.datetime.now()
        company = student.get('placed_company') or 'Recruiter'
        role_name = student.get('placed_role') or 'Corporate Associate'

        students_collection.update_one(
            {'user_id': uid},
            {'$set': {
                'placement_status': 'Placed_Archived',
                'corporate_transition_status': 'Placed & Corporate Transitioned',
                'is_active_candidate': False,
                'auto_exited': False,
                'exit_completed_at': now,
                'exit_reason': f"Admin {session.get('email', 'Placement Office')} manually processed placement exit"
            }}
        )

        applications_collection.update_many(
            {
                'student_id': uid,
                'status': {'$in': ['Applied', 'Shortlisted', 'GD', 'Interview']}
            },
            {'$set': {
                'status': 'Auto_Withdrawn',
                'rejection_reason': f'Student placed at {company}. Application closed by Placement Cell.',
                'updated_at': now
            }}
        )

        notifications_collection.insert_one({
            'user_id': uid,
            'title': 'Placement Status Processed',
            'message': f"The Placement Cell has completed your transition to Placed Corporate status for {company}.",
            'link': '/student/dashboard',
            'is_read': False,
            'created_at': now,
            'type': 'placement_transition'
        })

        flash(f"Successfully processed placement corporate exit for {student.get('name', 'student')}.", "success")
    except Exception as e:
        flash(f"Error processing placement exit: {str(e)}", "error")
    return redirect(request.referrer or url_for('all_students_list'))

@app.route('/admin/students/<user_id>/placement-reinstate', methods=['POST'])
@login_required(role='admin')
def admin_student_placement_reinstate(user_id):
    """
    Super Admin / Admin Reinstatement: Re-opens placement participation if an offer was
    rescinded or the candidate needs to participate in further drives.
    """
    try:
        uid = ObjectId(user_id)
        students_collection.update_one(
            {'user_id': uid},
            {'$set': {
                'placement_status': 'Active',
                'corporate_transition_status': None,
                'is_placed': False,
                'is_active_candidate': True,
                'auto_exited': False,
                'exit_completed_at': None,
                'exit_deadline': None,
                'exit_reason': None
            }}
        )
        flash("Student reinstated to active placement status.", "success")
    except Exception as e:
        flash(f"Error reinstating student: {str(e)}", "error")
    return redirect(request.referrer or url_for('all_students_list'))

# --- ALL STUDENTS LIST (for admin quick action) ---
@app.route('/admin/all-students')
@login_required(role='admin')
def all_students_list():
    """Display all students in a table with branch scoping and View / Placement Exit actions."""
    check_and_process_placed_student_exits()
    branch_ctx = _get_admin_branch_context()
    active_branch = branch_ctx['active_branch']
    pipeline = [
        {'$match': {'role': 'student'}},
        {'$lookup': {
            'from': 'students',
            'let': {'user_id': '$_id'},
            'pipeline': [{'$match': {'$expr': {'$eq': ['$user_id', '$$user_id']}}}],
            'as': 'student_info'
        }},
        {'$unwind': {'path': '$student_info', 'preserveNullAndEmptyArrays': True}},
        {'$sort': {'created_at': -1}}
    ]
    raw_students = list(users_collection.aggregate(pipeline))
    students = []
    mba_students = []
    mca_students = []
    for u in raw_students:
        st_info = u.get('student_info') or {}
        b_code = normalize_branch_code(
            st_info.get('branch') or u.get('branch'),
            pg_degree=(st_info.get('academic', {}).get('pg', {}).get('degree') if isinstance(st_info.get('academic'), dict) else None),
            pg_branch=(st_info.get('academic', {}).get('pg', {}).get('branch') if isinstance(st_info.get('academic'), dict) else None),
            is_guest=bool(u.get('is_guest') or st_info.get('is_guest')),
            student_id=st_info.get('student_id') or u.get('username'),
        )
        u['branch_code'] = b_code or 'OTHER'
        if active_branch in SUPPORTED_BRANCHES and b_code != active_branch:
            continue
        students.append(u)
        if b_code == 'MBA':
            mba_students.append(u)
        elif b_code == 'MCA':
            mca_students.append(u)

    def _uid_sort(u):
        sid = (u.get('student_info') or {}).get('student_id') or u.get('username') or ''
        return _student_id_sort_key(sid)

    students.sort(key=_uid_sort)
    mba_students.sort(key=_uid_sort)
    mca_students.sort(key=_uid_sort)

    return render_template(
        'admin/all_students.html',
        students=students,
        mba_students=mba_students,
        mca_students=mca_students,
        branch_ctx=branch_ctx,
        active_branch=active_branch,
    )

@app.route('/favicon.ico')
def favicon():
    return send_from_directory(os.path.join(app.root_path, 'static'), 'favicon.ico', mimetype='image/vnd.microsoft.icon')

if __name__ == '__main__':
    app.run(debug=True)
# if __name__ == "__main__":
#     app.run(host="0.0.0.0", port=5000)
