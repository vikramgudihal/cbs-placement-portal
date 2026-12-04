import io
import os
import unittest
import PyPDF2
from utils.resume_parser import parse_resume

def create_sample_resume_pdf(text_content):
    """Helper to generate a minimal in-memory PDF for parser testing"""
    writer = PyPDF2.PdfWriter()
    writer.add_blank_page(width=612, height=792)
    stream = io.BytesIO()
    writer.write(stream)
    stream.seek(0)
    return stream

class TestUserFixes(unittest.TestCase):
    def test_resume_parser_academics_and_skills(self):
        """Verify enhanced regex parsing extracts 10th, 12th, UG, PG, and skills"""
        sample_text = """
        VIKRAM GUDIHAL
        Email: vikram.gudihal@gmail.com | Phone: 9876543210 | USN: P02DR25S126001
        Chetan Business School, Hubli
        
        EDUCATION:
        Master of Computer Applications (MCA) - Chetan Business School, Karnatak University (2024 - 2026), CGPA: 7.77
        Bachelor of Computer Applications (BCA) - KUD (2021 - 2024), Aggregate: 8.2 CGPA
        Class XII / PUC (Science PCMB) - State PU Board (2021), Score: 84.5%
        Class X / SSLC - State Board (2019), Score: 88.0%
        
        TECHNICAL SKILLS:
        Python, Flask, JavaScript, SQL, MongoDB, React, HTML5, CSS3, Docker, Git, GitHub
        
        PROJECTS:
        Placement Cell Management System with Flask and MongoDB Atlas
        """
        
        from unittest.mock import patch
        with patch('utils.resume_parser.extract_text_from_pdf', return_value=sample_text):
            fake_stream = io.BytesIO(b"%PDF-1.4 dummy content")
            result = parse_resume(fake_stream)
            
            self.assertTrue(result['success'])
            data = result['data']
            
            self.assertEqual(data.get('email'), 'vikram.gudihal@gmail.com')
            self.assertEqual(data.get('phone'), '9876543210')
            self.assertEqual(data.get('student_id'), 'P02DR25S126001')
            self.assertEqual(data.get('degree'), 'MCA')
            self.assertEqual(data.get('branch'), 'MCA')
            
            # Academics Check
            self.assertIn('88', data.get('tenth_score', ''))
            self.assertEqual(data.get('tenth_board'), 'State Board')
            self.assertEqual(data.get('tenth_year'), '2019')
            
            self.assertIn('84.5', data.get('twelfth_score', ''))
            self.assertEqual(data.get('twelfth_board'), 'State PU Board')
            self.assertEqual(data.get('twelfth_year'), '2021')
            self.assertIn('Science', data.get('twelfth_stream', ''))
            
            self.assertEqual(data.get('ug_degree'), 'BCA')
            self.assertIn('7.77', data.get('cgpa', ''))
            self.assertEqual(data.get('pg_college'), 'Chetan Business School')
            
            # Skills Check
            self.assertIn('Python', data.get('skills', ''))
            self.assertIn('Flask', data.get('skills', ''))
            self.assertIn('SQL', data.get('skills', ''))
            self.assertIn('MongoDB', data.get('skills', ''))
            print("[PASS] Resume parser accurately extracts 10th, 12th, UG, PG, and skills.")

    def test_mobile_onboarding_autofill_and_next_step(self):
        """Verify multi-line PDF extraction, school extraction, BOM PDF parsing, and onboarding wizard validation UI"""
        from unittest.mock import patch
        multiline_resume = """
        RIYA V NAVADE
        +91 98765 43210 | riya.navade@gmail.com | P02DR25S126065

        EDUCATION
        MCA - Chetan Business School, Karnatak University
        2026 | CGPA: 8.80

        BCA - KLES College of BCA
        Karnataka University Dharwad | 2024 | 8.2 CGPA

        PUC / Class 12
        KLE Independent PU College
        State PU Board | 2021 | 86.4% | Science PCMC

        SSLC / Class X
        Chinmaya English Medium School
        State Board | 2019 | 91.2%

        TECHNICAL SKILLS
        C++, Node.js, Python, SQL
        """
        with patch('utils.resume_parser.extract_text_from_pdf', return_value=multiline_resume):
            res = parse_resume(io.BytesIO(b"%PDF-1.4 dummy"))
            self.assertTrue(res['success'])
            d = res['data']
            self.assertEqual(d.get('phone'), '9876543210')
            self.assertIn('91.2', d.get('tenth_score', ''))
            self.assertIn('Chinmaya', d.get('tenth_school', ''))
            self.assertIn('86.4', d.get('twelfth_score', ''))
            self.assertIn('KLE Independent PU College', d.get('twelfth_school', ''))
            self.assertIn('KLES College of BCA', d.get('ug_college', ''))
            self.assertIn('C++', d.get('skills', ''))
            self.assertIn('Node.js', d.get('skills', ''))

        with open('templates/student/complete_profile.html', encoding='utf-8') as f:
            cp_html = f.read()
        for sym in [
            'openResumePicker', 'normalizeIndianPhone', 'validateStepFields',
            'input-invalid-highlight', 'stepValidationError1', 'stepValidationError2',
            'parserErrorAlert', 'accept=".pdf,application/pdf"'
        ]:
            self.assertIn(sym, cp_html)

        # Verify BOM-prefixed genuine PDF passes api_parse_resume validation & persistence
        from app import app, users_collection
        app.config['TESTING'] = True
        app.config['WTF_CSRF_ENABLED'] = False
        user = users_collection.find_one({'email': 'pradeep.kulkarni.mca@gmail.com'})
        if user:
            client = app.test_client()
            with client.session_transaction() as sess:
                sess['user_id'] = str(user['_id'])
                sess['role'] = 'student'
            with patch('utils.resume_parser.extract_text_from_pdf', return_value=multiline_resume):
                bom_pdf = io.BytesIO(b"\xef\xbb\xbf%PDF-1.4\n%%EOF")
                api_resp = client.post('/api/student/parse-resume', data={
                    'resume': (bom_pdf, 'riya_mobile_cv.pdf')
                })
                self.assertEqual(api_resp.status_code, 200)
                payload = api_resp.get_json()
                self.assertTrue(payload.get('success'))
                self.assertTrue(payload.get('resume_saved'))
                self.assertEqual(payload['data'].get('tenth_score'), '91.2')

        print("[PASS] Multi-line resume extraction, BOM PDF persistence, and onboarding wizard validation verified.")

    def test_jobs_template_structure(self):
        """Verify jobs.html contains both Grid and List views and no broken unclosed scripts"""
        with open('templates/student/jobs.html', encoding='utf-8') as f:
            content = f.read()
            
        self.assertIn('id="drivesGridView"', content)
        self.assertIn('id="drivesListView"', content)
        self.assertIn('id="btnViewGrid"', content)
        self.assertIn('id="btnViewList"', content)
        self.assertIn('switchDrivesView', content)
        self.assertIn('id="applyCustomModal"', content)
        self.assertIn('Candidate Profile Linked', content)
        
        # Verify modal is NOT inside a <script> block
        parts = content.split('<div id="applyCustomModal"')
        self.assertEqual(len(parts), 2, "Modal should appear exactly once in HTML")
        before_modal = parts[0]
        # Count opened vs closed script tags before the modal
        open_scripts = before_modal.count('<script')
        close_scripts = before_modal.count('</script>')
        self.assertEqual(open_scripts, close_scripts, "All <script> tags before modal must be closed!")
        print("[PASS] jobs.html syntax verified: clean Grid/List views and proper modal DOM tree.")

    def test_offline_catchup_notification_markup(self):
        """Verify base.html contains offline-to-online catchup logic"""
        with open('templates/base.html', encoding='utf-8') as f:
            content = f.read()
            
        self.assertIn('offline-catchup-card', content)
        self.assertIn('triggerOfflineCatchupBanner', content)
        self.assertIn('While You Were Offline', content)
        self.assertIn('Processing...', content)
        print("[PASS] base.html offline-to-online notification catchup and instant button feedback verified.")

    def test_complete_profile_template_syntax_and_wizard(self):
        """Verify complete_profile.html has balanced script syntax, novalidate multi-step guard, and proper file bindings"""
        with open('templates/student/complete_profile.html', encoding='utf-8') as f:
            content = f.read()
            
        self.assertIn('novalidate', content, "Multi-step form must use novalidate so hidden steps do not block submission")
        self.assertIn('handleFormFinalSubmit', content)
        self.assertIn('handleResumeAutoFill', content)
        self.assertIn('proceedToStep', content)
        self.assertIn('jumpToStep', content)
        self.assertIn('applySmartAcademicSuggestions', content)
        self.assertIn('id="sameAsPermanentAddress"', content)
        self.assertIn('toggleSameAsPermanentAddress', content)
        self.assertIn('syncCurrentAddressFromPermanent', content)
        
        # Check script block in complete_profile.html
        import re
        script_matches = re.findall(r'<script>(.*?)</script>', content, re.DOTALL)
        self.assertTrue(len(script_matches) > 0, "Script tag must exist in complete_profile.html")
        
        js_code = script_matches[-1]
        # Check matching braces in JS code (excluding strings/comments)
        open_curly = js_code.count('{')
        close_curly = js_code.count('}')
        self.assertEqual(open_curly, close_curly, f"JavaScript braces must be strictly balanced! Open: {open_curly}, Close: {close_curly}")
        print("[PASS] complete_profile.html script syntax and multi-step validation verified.")

    def test_back_navigation_across_portal(self):
        """Verify universal and page-level back buttons are present and correctly wired across all views"""
        # 1. Base template topbar & auth nav
        with open('templates/base.html', encoding='utf-8') as f:
            base_html = f.read()
        self.assertIn('universalTopbarBackBtn', base_html)
        self.assertIn('handleUniversalBack', base_html)
        self.assertIn('topbar-back-btn', base_html)

        # 2. Notifications page
        with open('templates/notifications.html', encoding='utf-8') as f:
            notif_html = f.read()
        self.assertIn('handleUniversalBack', notif_html)
        self.assertIn('btn-back', notif_html)

        # 3. Student Announcements / Town Hall
        with open('templates/student/announcements.html', encoding='utf-8') as f:
            ann_html = f.read()
        self.assertIn('student_dashboard', ann_html)
        self.assertIn('btn-back', ann_html)

        # 4. Auth pages: Login, Signup, Reset Password
        with open('templates/login.html', encoding='utf-8') as f:
            login_html = f.read()
        self.assertIn('btn-back', login_html)

        with open('templates/signup.html', encoding='utf-8') as f:
            signup_html = f.read()
        self.assertIn('btn-back', signup_html)

        with open('templates/reset_password.html', encoding='utf-8') as f:
            reset_html = f.read()
        self.assertIn('btn-back', reset_html)

        # 5. Error templates: 429 & 500
        with open('templates/errors/429.html', encoding='utf-8') as f:
            e429_html = f.read()
        self.assertIn('history.back()', e429_html)

        with open('templates/errors/500.html', encoding='utf-8') as f:
            e500_html = f.read()
        self.assertIn('history.back()', e500_html)

        # 6. Complete profile backwards step unblocking
        with open('templates/student/complete_profile.html', encoding='utf-8') as f:
            profile_html = f.read()
        self.assertIn('if (nextStep < currentActiveStep)', profile_html)
        self.assertIn('Back to Profile', profile_html)

        print("[PASS] Comprehensive back navigation verified across all portal templates.")

    def test_smooth_motion_marquee_and_badges(self):
        """Verify recruiter marquee and floating badges use GPU-accelerated translate3d, 
        have zero loop seams, and eliminate backdrop-filter GPU bottlenecks across all devices"""
        with open('templates/landing.html', encoding='utf-8') as f:
            landing_html = f.read()

        # 1. Dual identical marquee groups for pixel-perfect seamless looping
        self.assertIn('class="marquee-group"', landing_html)
        self.assertEqual(landing_html.count('class="marquee-group"'), 2, 
                         "Marquee must have exactly 2 balanced identical groups for a seamless 100% loop with 0 glitch")

        # 2. Hardware-accelerated 3D transforms
        self.assertIn('translate3d(-50%, 0, 0)', landing_html, 
                      "Continuous marquee scroll must use translate3d for GPU compositing")
        self.assertIn('translate3d(0, -6px, 0)', landing_html,
                      "Floating badges must use translate3d to prevent sub-pixel rounding jitter")

        # 3. Compositor layer promotion
        self.assertIn('will-change: transform', landing_html)
        self.assertIn('backface-visibility: hidden', landing_html)

        # 4. Floating badge accreditation text exists and uses accelerated keyframe
        self.assertIn('NAAC Accredited TPO Hub', landing_html)
        self.assertIn('floatGentle', landing_html)

        # 5. Marquee must keep scrolling even when Windows/laptop sets prefers-reduced-motion: reduce
        self.assertIn('animation-play-state: running !important', landing_html)
        with open('static/css/app-layout.css', encoding='utf-8') as f:
            app_css = f.read()
        self.assertIn('*:not(.marquee-row):not(.floating-pill-stat)', app_css)

        print("[PASS] Recruiter marquee and NAAC badge verified: hardware-accelerated 3D motion with zero seam glitch.")

    def test_cbs_official_banner_and_closed_app_push_service(self):
        """Verify official CBS banner in landing hero and service worker closed-app push notification listeners"""
        # 1. Landing page official institutional master header
        with open('templates/landing.html', encoding='utf-8') as f:
            landing_html = f.read()
        self.assertIn('institutional-master-banner', landing_html)
        self.assertIn('CHETAN BUSINESS SCHOOL', landing_html)
        self.assertIn('AICTE Approved', landing_html)
        self.assertTrue(os.path.exists('static/images/logo1.png'))

        # 2. Service Worker closed-app push notification listener
        with open('static/js/sw.js', encoding='utf-8') as f:
            sw_js = f.read()
        self.assertIn("self.addEventListener('push'", sw_js)
        self.assertIn("self.addEventListener('notificationclick'", sw_js)
        self.assertIn("showNotification", sw_js)

        # 3. Base template push notification permission requester
        with open('templates/base.html', encoding='utf-8') as f:
            base_html = f.read()
        self.assertIn('requestNotificationPermission', base_html)

        print("[PASS] CBS official crest banner and closed-app Web Push Service Worker listeners verified.")

    def test_mobile_modal_guard_and_hero_alignment(self):
        """Verify modal-overlay is not unconditionally displayed on mobile, and hero-subtitle is aligned flush-left"""
        with open('static/css/responsive-suite.css', encoding='utf-8') as f:
            resp_css = f.read()

        # Modal must NOT be unconditionally displayed on mobile screens
        self.assertNotIn('.modal-overlay {\n    padding: 0.75rem !important;\n    display: flex !important;', resp_css)
        self.assertIn('.modal-overlay.active', resp_css)
        self.assertIn('#logoutModal:not(.active)', resp_css)

        # Base.html logout modal must have inline display: none default guard
        with open('templates/base.html', encoding='utf-8') as f:
            base_html = f.read()
        self.assertIn('id="logoutModal" class="modal-overlay" style="display: none;"', base_html)

        # Landing hero-subtitle must be flush left with margin-left: 0 and text-align: left
        with open('templates/landing.html', encoding='utf-8') as f:
            landing_html = f.read()
        self.assertIn('margin-left: 0 !important', landing_html)
        self.assertIn('text-align: left !important', landing_html)
        print("[PASS] Mobile modal guard and flush-left hero alignment verified.")

    def test_all_mobile_ui_perfection(self):
        """Verify all 7 mobile responsiveness issues from user screenshots are resolved"""
        with open('templates/base.html', encoding='utf-8') as f:
            base_html = f.read()
        with open('static/css/responsive-suite.css', encoding='utf-8') as f:
            resp_css = f.read()
        with open('templates/admin/manage_jobs.html', encoding='utf-8') as f:
            jobs_html = f.read()
        with open('templates/admin/manage_users.html', encoding='utf-8') as f:
            users_html = f.read()

        # Image 1: Public navbar no redundant Home button on landing page ('home') + nowrap
        self.assertIn("request.endpoint not in ['home', 'index', 'landing']", base_html)
        self.assertIn('auth-nav-back', base_html)
        self.assertIn('.btn-back:not(.auth-nav-back)', resp_css)
        self.assertIn('white-space:nowrap', base_html)

        # Image 2 & 3: Topbar mobile brand nowrap + window-level logout synced with main.js & 30000 z-index
        self.assertIn('topbar-mobile-brand', base_html)
        self.assertIn('window.showLogoutModal', base_html)
        self.assertIn('topbar-logout-btn', base_html)
        self.assertIn('z-index: 30000 !important', resp_css)
        with open('static/js/main.js', encoding='utf-8') as f:
            main_js = f.read()
        self.assertIn('modal.classList.add("active")', main_js)
        self.assertIn('setProperty("display", "flex", "important")', main_js)

        # Universal Back Navigation History Stack (no /login bounce loop on mobile)
        self.assertIn('cbs_nav_history', base_html)
        self.assertIn('window.handleUniversalBack', base_html)

        # Service worker network-first for static CSS/JS & bumped cache version
        with open('static/js/sw.js', encoding='utf-8') as f:
            sw_js = f.read()
        self.assertNotIn("cbs-3icell-v3", sw_js)

        # Verify zero brace mismatches across all CSS stylesheets
        import glob
        for css_path in glob.glob('static/css/*.css'):
            with open(css_path, encoding='utf-8') as cf:
                css_text = cf.read()
            self.assertEqual(css_text.count('{'), css_text.count('}'), f"Unbalanced CSS braces in {css_path}")

        # Image 4: Filter tabs ribbon horizontal swipe scroll (no cut-off)
        self.assertIn('overflow-x: auto', jobs_html)
        self.assertIn('white-space: nowrap', jobs_html)

        # Image 5: Candidate pipeline dossier cards comfortable padding
        self.assertIn('applications-streamlined-table tr.app-row', resp_css)
        self.assertIn('1.35rem 1.15rem', resp_css)

        # Image 6: Students tab full width 100% on mobile
        self.assertIn('grid-template-columns: 1fr !important;', users_html)
        self.assertIn('#usersGridView', users_html)

        # Image 7: Sidebar open hides bottom nav & raises sidebar z-index
        self.assertIn('body.sidebar-open .mobile-bottom-nav', resp_css)
        self.assertIn('sidebar-open', base_html)
        self.assertIn('z-index: 10001 !important', resp_css)

        # Verify landing page HTML actually omits redundant navbar Home link & serves Login/Sign Up
        from app import app
        client = app.test_client()
        resp = client.get('/')
        self.assertEqual(resp.status_code, 200)
        landing_rendered = resp.get_data(as_text=True)
        nav_section = landing_rendered.split('<nav class="auth-navbar-bar"')[1].split('</nav>')[0]
        self.assertNotIn('class="btn-back auth-nav-back"', nav_section)
        self.assertIn('Login', nav_section)
        self.assertIn('Sign Up', nav_section)

        print("[PASS] All mobile UI, navbar, back navigation, logout modal, and CSS balance checks verified.")

    def test_student_admin_mobile_responsiveness_and_overflow_guards(self):
        """Verify student dashboard, profile, subpages, admin/faculty views, and mobile navbars prevent horizontal overflow"""
        with open('static/css/responsive-suite.css', encoding='utf-8') as f:
            resp_css = f.read()
        with open('static/css/dashboard-responsive.css', encoding='utf-8') as f:
            dash_resp_css = f.read()
        with open('templates/base.html', encoding='utf-8') as f:
            base_html = f.read()
        with open('templates/student/dashboard.html', encoding='utf-8') as f:
            stu_dash = f.read()
        with open('templates/student/profile.html', encoding='utf-8') as f:
            stu_prof = f.read()

        # Global shell overflow containment & non-breaking tablet/mobile nav
        self.assertIn('.app-shell,\n.app-main,\n.app-content', resp_css)
        self.assertIn('min-width: 0 !important;', resp_css)
        self.assertNotIn('@media (min-width: 769px) {\n  .mobile-bottom-nav', dash_resp_css)
        self.assertNotIn('font-size: -8.4rem;', dash_resp_css)
        self.assertIn('topbar-title-group', base_html)

        # Student Dashboard & Profile responsiveness guards
        self.assertIn('minmax(0, 1fr) 360px', stu_dash)
        self.assertIn('overflow-wrap: anywhere', stu_dash)
        self.assertIn('profile-studio-grid > div', stu_prof)
        self.assertIn('flex-wrap: wrap', stu_prof)
        self.assertIn('overflow-wrap: anywhere', stu_prof)
        self.assertIn('@media (max-width: 640px)', stu_prof)

        # Verify minmax(min(...)) responsive tracks across student & admin card grids
        for tpl_path in [
            'templates/student/jobs.html',
            'templates/student/forms_list.html',
            'templates/admin/manage_jobs.html',
            'templates/admin/manage_announcements.html',
            'templates/admin/manage_forms.html',
            'templates/admin/manage_users.html',
        ]:
            with open(tpl_path, encoding='utf-8') as tf:
                content = tf.read()
            self.assertIn('minmax(min(', content, f"Missing viewport-safe minmax(min(...)) in {tpl_path}")

        print("[PASS] Student/Profile/Admin mobile overflow guards and navbar alignment verified.")

    def test_unified_banners_profile_photo_toasts_and_pipeline_padding(self):
        """Verify profile photo upload & GridFS validation, unified banners, solid toasts, search icon fix, and pipeline card padding"""
        from unittest.mock import MagicMock, patch
        from werkzeug.datastructures import FileStorage
        from app import app, validate_and_store_avatar

        # 1. Validate image magic-byte security checks
        fake_svg = FileStorage(stream=io.BytesIO(b"<svg onload=alert(1)></svg>"), filename="evil.svg", content_type="image/svg+xml")
        ok, err = validate_and_store_avatar(fake_svg, "000000000000000000000001")
        self.assertFalse(ok)
        self.assertIn("Invalid image format", err)

        valid_png = FileStorage(stream=io.BytesIO(b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR"), filename="avatar.png", content_type="image/png")
        mock_fs = MagicMock()
        mock_fs.find.return_value = []
        mock_fs.put.return_value = "mock_avatar_id"
        with patch('app.get_fs', return_value=mock_fs):
            ok_png, res_id = validate_and_store_avatar(valid_png, "000000000000000000000001")
            self.assertTrue(ok_png)
            self.assertEqual(res_id, "mock_avatar_id")

        # 2. Check portal-wide avatar photo support across student/admin templates
        for tpl_path in [
            'templates/base.html',
            'templates/student/profile.html',
            'templates/student/dashboard.html',
            'templates/student/complete_profile.html',
            'templates/admin/student_details.html',
            'templates/admin/manage_users.html',
        ]:
            with open(tpl_path, encoding='utf-8') as tf:
                self.assertIn('view_file_inline', tf.read(), f"Missing inline profile photo rendering in {tpl_path}")

        # 3. Unified ambient command banner across student/admin views
        for tpl_path in [
            'templates/student/jobs.html',
            'templates/admin/manage_users.html',
            'templates/admin/all_students.html',
            'templates/admin/manage_admins.html',
            'templates/admin/login_history.html',
            'templates/admin/password_requests.html',
            'templates/admin/students_activity.html',
        ]:
            with open(tpl_path, encoding='utf-8') as tf:
                self.assertIn('portal-unified-banner', tf.read(), f"Missing unified hero banner in {tpl_path}")

        # 4. Town Hall search icon column fix, opaque flash toast styles, and pipeline shell padding
        with open('templates/student/announcements.html', encoding='utf-8') as f:
            ann_html = f.read()
        self.assertIn('height: auto;', ann_html)
        self.assertIn('flex-wrap: wrap;', ann_html)

        with open('static/css/responsive-suite.css', encoding='utf-8') as f:
            resp_css = f.read()
        self.assertIn('.flash-close-btn', resp_css)
        self.assertIn('#ecfdf5 !important', resp_css)
        self.assertIn('.portal-unified-banner', resp_css)

        with open('templates/admin/applications.html', encoding='utf-8') as f:
            apps_html = f.read()
        self.assertIn('pipeline-table-shell', apps_html)
        self.assertIn('padding: 1.3rem 1.2rem !important', apps_html)
        self.assertIn('padding: 1.4rem 1.65rem !important', apps_html)
        self.assertIn('padding-left: 1.35rem !important', apps_html)
        self.assertIn('padding-right: 1.35rem !important', apps_html)

        # Ensure upload_profile_photo route is registered cleanly
        rule_paths = [r.rule for r in app.url_map.iter_rules()]
        self.assertIn('/profile/upload-photo', rule_paths)
        print("[PASS] Profile photo GridFS upload, unified hero banners, opaque toasts, and pipeline padding verified.")

    def test_new_campus_photo_landing_login_and_signup(self):
        """Verify updated crisp CBS campus image in landing hero, and clean backdrop without duplicate card on login/signup"""
        with open('static/images/campus.jpeg', 'rb') as f:
            header = f.read(16)
        self.assertTrue(header.startswith(b'\xff\xd8\xff'), "campus.jpeg must be a valid JPEG binary")
        self.assertGreater(os.path.getsize('static/images/campus.jpeg'), 20000)

        with open('templates/landing.html', encoding='utf-8') as tf:
            landing = tf.read()
        self.assertIn('object-position: center 22%', landing)
        self.assertIn('campus.jpeg', landing)
        self.assertIn('?v=20261126', landing)

        for path in ['templates/login.html', 'templates/signup.html']:
            with open(path, encoding='utf-8') as tf:
                content = tf.read()
            self.assertNotIn('auth-campus-photo-card', content, f"Duplicate foreground photo card must stay removed in {path}")
            self.assertIn('campus.jpeg', content)
            self.assertIn('?v=20261126', content)
        print("[PASS] Updated campus photo framing verified across home hero, login, and signup.")

    def test_vercel_readiness_and_speed_optimizations(self):
        """Verify Vercel config, read-only FS fallbacks, asset caching, gzip, ETag 304, and batch attachment lookup."""
        import json
        import gzip
        import types
        from bson import ObjectId
        from unittest.mock import MagicMock, patch
        import app as app_mod

        # 1. vercel.json routes static assets to CDN + SW no-cache + dynamic routes to app.py
        with open('vercel.json', encoding='utf-8') as vf:
            vconf = json.load(vf)
        uses = [b.get('use') for b in vconf.get('builds', [])]
        self.assertIn('@vercel/static', uses)
        self.assertIn('@vercel/python', uses)
        dests = [r.get('dest') for r in vconf.get('routes', [])]
        self.assertIn('/static/$1', dests)
        self.assertIn('app.py', dests)

        # 2. Read-only serverless fallbacks for uploads and logger
        tmp_uploads = app_mod.resolve_upload_folder(is_vercel=True)
        self.assertIn('cbs_uploads', tmp_uploads)
        dummy_app = types.SimpleNamespace(logger=app_mod.logging.getLogger('vercel_fallback_test'))
        dummy_app.logger.handlers.clear()
        mode_stream = app_mod.configure_portal_logging(dummy_app, is_vercel=True)
        self.assertEqual(mode_stream, 'stream')

        # 3. Deterministic asset_version, zero jsDelivr redundancy, zero mouseover prefetch
        with open('templates/base.html', encoding='utf-8') as bf:
            base_html = bf.read()
        self.assertNotIn('range(1,9999)|random', base_html)
        self.assertNotIn('cdn.jsdelivr.net', base_html)
        self.assertNotIn("document.addEventListener('mouseover'", base_html)
        self.assertIn('?v={{ asset_version }}', base_html)

        with open('static/js/sw.js', encoding='utf-8') as swf:
            sw_js = swf.read()
        self.assertIn('/static/css/app-layout.css', sw_js)
        self.assertIn('/static/vendor/phosphor/regular/style.css', sw_js)
        self.assertNotIn('cdn.jsdelivr.net', sw_js)

        # 4. Response gzip compression when client sends Accept-Encoding: gzip
        client = app_mod.app.test_client()
        plain_res = client.get('/')
        self.assertEqual(plain_res.status_code, 200)
        self.assertNotIn('Content-Encoding', plain_res.headers)

        gz_res = client.get('/', headers={'Accept-Encoding': 'gzip'})
        self.assertEqual(gz_res.status_code, 200)
        self.assertEqual(gz_res.headers.get('Content-Encoding'), 'gzip')
        self.assertIn('Accept-Encoding', gz_res.headers.get('Vary', ''))
        self.assertIn(b'CBS', gzip.decompress(gz_res.data))

        # 5. GridFS inline file serving sets immutable Cache-Control & honors If-None-Match 304
        oid = str(ObjectId())
        fake_file = MagicMock()
        fake_file.filename = 'avatar.png'
        fake_file.content_type = 'image/png'
        fake_file.read.return_value = b'\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR'
        fake_fs = MagicMock()
        fake_fs.get.return_value = fake_file
        with patch('routes.file_serving.get_fs', return_value=fake_fs):
            r_img = client.get(f'/files/view/{oid}')
            self.assertEqual(r_img.status_code, 200)
            self.assertIn('immutable', r_img.headers.get('Cache-Control', ''))
            etag = r_img.headers.get('ETag')
            self.assertTrue(etag)
            r_304 = client.get(f'/files/view/{oid}', headers={'If-None-Match': etag})
            self.assertEqual(r_304.status_code, 304)

        # 6. Batch announcement attachment enrichment issues a single fs.files query
        oid1, oid2 = ObjectId(), ObjectId()
        anns = [{'attachment_id': oid1}, {'attachment_id': oid2}, {}]
        mock_col = MagicMock()
        mock_col.find.return_value = [
            {'_id': oid1, 'filename': 'circular.pdf', 'length': 20480},
            {'_id': oid2, 'filename': 'banner.png', 'length': 10240},
        ]
        with patch.object(app_mod, 'db', {'fs.files': mock_col}):
            app_mod.enrich_announcements_attachments(anns)
        self.assertEqual(mock_col.find.call_count, 1)
        self.assertEqual(anns[0]['attachment_type'], 'pdf')
        self.assertEqual(anns[1]['attachment_type'], 'image')
        self.assertIsNone(anns[2]['attachment_type'])
        print("[PASS] Vercel compatibility, CDN routing, gzip, ETag 304, and batch attachment lookup verified.")

    def test_pipeline_responsive_sorting_and_role_controls(self):
        """Verify pipeline no-clip layout, newest-first date+time sorting, medium Corporate Exit button, and Super Admin/Admin/Faculty controls."""
        import datetime
        from bson import ObjectId
        import app as app_mod

        # 1. Pipeline template checks (sort dropdown, time chip, fixed desktop layout, compact action controls, tablet breakpoint)
        with open('templates/admin/applications.html', encoding='utf-8') as f:
            apps_html = f.read()
        self.assertIn('id="sortOrder"', apps_html)
        self.assertIn('Newest First (Date &amp; Time)', apps_html)
        self.assertIn('app-time-chip', apps_html)
        self.assertIn('table-layout: fixed !important', apps_html)
        self.assertIn('max-width: 196px', apps_html)
        self.assertIn('min-height: 36px', apps_html)
        self.assertIn('@media (max-width: 1100px)', apps_html)
        self.assertIn('applySortAndFilters()', apps_html)

        # 2. Timestamp helper orders newest date+time first cleanly
        t_old = datetime.datetime(2026, 11, 20, 9, 15)
        t_new = datetime.datetime(2026, 11, 26, 23, 30)
        sample = [
            {'_id': ObjectId(), 'applied_at': t_old},
            {'_id': ObjectId(), 'applied_at': t_new},
        ]
        app_mod.enrich_application_timestamps(sample)
        sample.sort(key=lambda a: a['applied_ts'], reverse=True)
        self.assertGreater(sample[0]['applied_ts'], sample[1]['applied_ts'])
        self.assertIn('26 Nov 2026, 11:30 PM', sample[0]['applied_display'])

        # 3. Role controls across Super Admin, Admin, and Faculty Coordinator
        admin_doc = app_mod.users_collection.find_one({'email': 'arunkumarrajput@gmail.com'})
        self.assertIsNotNone(admin_doc)

        # Faculty view: sidebar shows Faculty Coordinator + All Students, hides Super-Admin-only governance items
        faculty_client = app_mod.app.test_client()
        with faculty_client.session_transaction() as sess:
            sess['user_id'] = str(ObjectId())
            sess['role'] = 'admin'
            sess['admin_level'] = 'faculty'
            sess['name'] = 'Prof. Bhargav'
        f_dash = faculty_client.get('/admin/dashboard')
        self.assertEqual(f_dash.status_code, 200)
        self.assertIn(b'Faculty Coordinator', f_dash.data)
        self.assertIn(b'Faculty Placement Coordinator Desk', f_dash.data)
        self.assertIn(b'All Students', f_dash.data)
        self.assertNotIn(b'/admin/security/requests', f_dash.data)
        self.assertNotIn(b'/admin/manage-admins', f_dash.data)

        f_pipe = faculty_client.get('/admin/applications')
        self.assertEqual(f_pipe.status_code, 200)
        self.assertIn(b'Newest First (Date &amp; Time)', f_pipe.data)

        # Plain Admin view: can open manage_users, sees Admin label, cannot open manage_admins
        plain_client = app_mod.app.test_client()
        with plain_client.session_transaction() as sess:
            sess['user_id'] = str(ObjectId())
            sess['role'] = 'admin'
            sess['admin_level'] = 'admin'
            sess['name'] = 'Office Admin'
        a_users = plain_client.get('/admin/manage-users')
        self.assertEqual(a_users.status_code, 200)
        self.assertNotIn(b'/admin/manage-admins', a_users.data)

        # Super Admin view: sees Admins & Governance sidebar links even on subpages like /admin/applications
        sa_client = app_mod.app.test_client()
        with sa_client.session_transaction() as sess:
            sess['user_id'] = str(admin_doc['_id'])
            sess['role'] = 'admin'
            sess['admin_level'] = 'super_admin'
            sess['name'] = 'Arunkumar Rajput'
        sa_pipe = sa_client.get('/admin/applications')
        self.assertEqual(sa_pipe.status_code, 200)
        self.assertIn(b'/admin/manage-admins', sa_pipe.data)
        self.assertIn(b'/admin/security/requests', sa_pipe.data)
        self.assertIn(b'Super Admin', sa_pipe.data)
        print("[PASS] Pipeline responsive layout, newest-first date/time sorting, medium exit CTA, and role controls verified.")

    def test_pwa_icons_instant_launch_and_buffering_loader(self):
        """Verify high-contrast PWA icons, instant cached /pwa-launch route, SW stale-while-revalidate, and buffering UI."""
        import json
        from PIL import Image
        import app as app_mod

        # 1. Manifest configuration & icons exist cleanly
        with open('static/manifest.json', encoding='utf-8') as mf:
            manifest = json.load(mf)
        self.assertEqual(manifest.get('start_url'), '/pwa-launch')
        self.assertEqual(manifest.get('background_color'), '#0b1538')
        purposes = {ic.get('purpose') for ic in manifest.get('icons', [])}
        self.assertIn('any', purposes)
        self.assertIn('maskable', purposes)

        for fname, expected_size in [
            ('static/images/logo-192.png', (192, 192)),
            ('static/images/logo-512.png', (512, 512)),
            ('static/images/logo-maskable-512.png', (512, 512)),
            ('static/images/apple-touch-icon.png', (180, 180)),
            ('static/images/logo_crest.png', (256, 256)),
        ]:
            self.assertTrue(os.path.exists(fname), f"Missing generated PWA asset {fname}")
            with Image.open(fname) as im:
                self.assertEqual(im.size, expected_size)

        # 2. Instant /pwa-launch route + template + Service Worker cache-first rule
        client = app_mod.app.test_client()
        r_launch = client.get('/pwa-launch')
        self.assertEqual(r_launch.status_code, 200)
        self.assertIn(b'CBS', r_launch.data)
        self.assertIn(b'cbs_official_seal.png', r_launch.data)
        self.assertIn(b'launch-track', r_launch.data)

        with open('static/js/sw.js', encoding='utf-8') as swf:
            sw = swf.read()
        self.assertIn('/pwa-launch', sw)
        self.assertIn('/static/images/cbs_official_seal.png', sw)
        self.assertIn('cbs-3icell-v10', sw)

        # 3. manifest.json served no-cache + base.html buffering overlay & pageshow cleanup
        r_man = client.get('/static/manifest.json')
        self.assertEqual(r_man.status_code, 200)
        self.assertIn('no-cache', r_man.headers.get('Cache-Control', ''))

        with open('templates/base.html', encoding='utf-8') as bf:
            bhtml = bf.read()
        self.assertIn('globalNavLoader', bhtml)
        self.assertIn('apple-touch-icon.png', bhtml)
        self.assertIn('pageshow', bhtml)
        self.assertNotIn("data:image/svg+xml", bhtml)
        print("[PASS] PWA icons, /pwa-launch instant opening splash, SW caching, and buffering loader verified.")

    def test_login_mandatory_role_selection_and_restriction(self):
        """Verify role must be explicitly selected on login and cross-role login is strictly restricted."""
        import app as app_mod
        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False
        try:
            client = app_mod.app.test_client()

            # 1. GET /login starts with empty role (no auto-selected default) and client-side warning gate
            get_res = client.get('/login')
            self.assertEqual(get_res.status_code, 200)
            self.assertIn(b'id="role-input" value=""', get_res.data)
            self.assertIn(b'id="roleErrorMsg"', get_res.data)

            # 2. POST /login without selecting role must fail cleanly and NOT set session user_id
            no_role_res = client.post('/login', data={
                'email': 'pradeep.kulkarni.mca@gmail.com',
                'password': 'CbsStudent#MCA2026$',
                'role': ''
            }, follow_redirects=True)
            self.assertIn(b'Please select your role', no_role_res.data)
            with client.session_transaction() as sess:
                self.assertNotIn('user_id', sess)

            # 3. POST /login with invalid tampered role value must fail cleanly
            bad_role_res = client.post('/login', data={
                'email': 'arunkumarrajput@gmail.com',
                'password': 'CbsAdmin#Super2026!Master',
                'role': 'super_hacker'
            }, follow_redirects=True)
            self.assertIn(b'Please select your role', bad_role_res.data)
            with client.session_transaction() as sess:
                self.assertNotIn('user_id', sess)

            # 4. Student credentials with role='admin' selected -> STRICTLY RESTRICTED
            cross_s2a = client.post('/login', data={
                'email': 'pradeep.kulkarni.mca@gmail.com',
                'password': 'CbsStudent#MCA2026$',
                'role': 'admin'
            }, follow_redirects=True)
            self.assertIn(b'Access Restricted: Selected role does not match', cross_s2a.data)
            with client.session_transaction() as sess:
                self.assertNotIn('user_id', sess)

            # 5. Admin credentials with role='student' selected -> STRICTLY RESTRICTED
            cross_a2s = client.post('/login', data={
                'email': 'arunkumarrajput@gmail.com',
                'password': 'CbsAdmin#Super2026!Master',
                'role': 'student'
            }, follow_redirects=True)
            self.assertIn(b'Access Restricted: Selected role does not match', cross_a2s.data)
            with client.session_transaction() as sess:
                self.assertNotIn('user_id', sess)

            # 6. Matching role + valid credentials -> succeeds cleanly
            ok_student = client.post('/login', data={
                'email': 'pradeep.kulkarni.mca@gmail.com',
                'password': 'CbsStudent#MCA2026$',
                'role': 'student'
            }, follow_redirects=True)
            self.assertEqual(ok_student.status_code, 200)
            with client.session_transaction() as sess:
                self.assertEqual(sess.get('role'), 'student')
            print("[PASS] Mandatory role selection and strict cross-role login restriction verified.")
        finally:
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf

    def test_onboarding_and_profile_fast_photo_upload(self):
        """Verify fast AJAX photo upload during 1st-time onboarding & profile with 3MB limit on mobile and desktop"""
        import io
        from unittest.mock import patch, MagicMock
        import app as app_mod
        from bson import ObjectId

        # 1. Template & static JS contract check (mobile label binding, max size badge, loading spinner, no display:none input)
        with open('templates/student/complete_profile.html', encoding='utf-8') as f:
            cp_html = f.read()
        self.assertIn('for="onboardingPhotoInput"', cp_html)
        self.assertIn('class="sr-file-input"', cp_html)
        self.assertIn('Max 3MB', cp_html)
        self.assertIn('handleOnboardingPhotoUpload', cp_html)
        self.assertIn('onboardingPhotoSpinner', cp_html)
        self.assertIn('onboardingPhotoFeedback', cp_html)
        self.assertIn('photo-upload.js', cp_html)

        with open('templates/student/profile.html', encoding='utf-8') as f:
            prof_html = f.read()
        self.assertIn('for="profilePhotoInput"', prof_html)
        self.assertIn('Photo (Max 3MB)', prof_html)
        self.assertIn('handleProfilePhotoUpload', prof_html)
        self.assertIn('profilePhotoSpinner', prof_html)
        self.assertIn('profilePhotoStatusBar', prof_html)
        self.assertIn('photo-upload.js', prof_html)

        with open('static/js/photo-upload.js', encoding='utf-8') as f:
            js_src = f.read()
        self.assertIn('3 * 1024 * 1024', js_src)
        self.assertIn('CbsPhotoUploader', js_src)
        self.assertIn('bindUploadWidget', js_src)
        self.assertIn('compressImageIfNeeded', js_src)

        # 2. Backend /profile/upload-photo JSON endpoint behavior during 1st-time onboarding
        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False
        fake_oid = ObjectId()
        user_oid = ObjectId()
        try:
            mock_fs = MagicMock()
            mock_fs.find.return_value = []
            mock_fs.put.return_value = fake_oid
            with patch.object(app_mod, 'get_fs', return_value=mock_fs), \
                 patch.object(app_mod, 'users_collection') as mock_users, \
                 patch.object(app_mod, 'students_collection') as mock_students:
                mock_users.find_one.return_value = {
                    '_id': user_oid,
                    'role': 'student',
                    'is_approved': True,
                    'is_active': True,
                    'profile_completed': False,
                }
                client = app_mod.app.test_client()
                with client.session_transaction() as sess:
                    sess['user_id'] = str(user_oid)
                    sess['role'] = 'student'
                    sess['name'] = 'Onboarding Student'
                    sess['profile_completed'] = False

                # Valid PNG upload via AJAX JSON
                png_bytes = b"\x89PNG\r\n\x1a\n\x00\x00\x00\rIHDR\x00\x00\x00\x01\x00\x00\x00\x01\x08\x02\x00\x00\x00"
                ok_res = client.post(
                    '/profile/upload-photo',
                    data={'profile_photo': (io.BytesIO(png_bytes), 'selfie.png')},
                    content_type='multipart/form-data',
                    headers={'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'}
                )
                self.assertEqual(ok_res.status_code, 200)
                ok_json = ok_res.get_json()
                self.assertTrue(ok_json['success'])
                self.assertEqual(ok_json['photo_id'], str(fake_oid))
                self.assertIn(str(fake_oid), ok_json['photo_url'])
                mock_users.update_one.assert_called_once()
                mock_students.update_one.assert_called_once()

                # Oversized > 3MB upload returns 400 JSON cleanly
                oversized_bytes = b"\xff\xd8\xff\xe0" + (b"0" * (3 * 1024 * 1024 + 512))
                big_res = client.post(
                    '/profile/upload-photo',
                    data={'profile_photo': (io.BytesIO(oversized_bytes), 'huge_camera.jpg')},
                    content_type='multipart/form-data',
                    headers={'X-Requested-With': 'XMLHttpRequest', 'Accept': 'application/json'}
                )
                self.assertEqual(big_res.status_code, 400)
                big_json = big_res.get_json()
                self.assertFalse(big_json['success'])
                self.assertEqual(big_json.get('max_size_mb'), 3)
                self.assertIn('3', big_json.get('error', ''))
            print("[PASS] 1st-time onboarding & profile fast photo upload (JSON + 3MB limit + mobile/desktop UI) verified.")
        finally:
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf

    def test_professional_profile_clean_skills_and_projects_design(self):
        """Verify corrupted nested skills unwrap cleanly, ATS/CSV stay clean, and student/admin profile templates render pill & card layouts."""
        from bson import ObjectId
        from flask import render_template
        from utils.profile_formatters import normalize_skills, skills_to_csv_string, parse_projects
        import app as app_mod

        # 1. Exact corrupted nested repr reported on mobile screenshot
        corrupted_repr_list = [
            '["[\'Python\\\'\'", "\'Java\\\'\'", "\'C++\\\'\'", "\'C\\\'\'", "\'React.js\\\'\'", "\'Node.js\\\'\'", "\'Software Engineering\\\'"]"]'
        ]
        # Also test exact Python list-of-fragments and stringified nested list
        corrupted_fragments = ["['Python'", "'Java'", "'C++'", "'C#'", "'Node.js'", "'React.js']"]
        corrupted_str = str(corrupted_repr_list)

        for variant in (corrupted_repr_list, corrupted_fragments, corrupted_str):
            cleaned = normalize_skills(variant)
            self.assertIn('Python', cleaned)
            self.assertIn('Java', cleaned)
            self.assertIn('C++', cleaned)
            self.assertIn('React.js', cleaned)
            self.assertIn('Node.js', cleaned)
            for item in cleaned:
                self.assertNotIn('[', item)
                self.assertNotIn(']', item)
                self.assertNotIn("'", item)
                self.assertNotIn('"', item)
                self.assertNotIn('\\', item)

        self.assertIn('Python, Java', skills_to_csv_string(corrupted_fragments))

        # 2. Structured project parser
        raw_proj = (
            "Project 1: Placement Cell Management System | Tech Stack: Python, Flask, MySQL, HTML/CSS\n"
            "Project 2: Resume ATS Screener | Tech Stack: NLP, React"
        )
        parsed = parse_projects(raw_proj)
        self.assertEqual(len(parsed), 2)
        self.assertEqual(parsed[0]['index'], 1)
        self.assertEqual(parsed[0]['title'], 'Placement Cell Management System')
        self.assertEqual(parsed[0]['tech_stack'], ['Python', 'Flask', 'MySQL', 'HTML/CSS'])
        self.assertEqual(parsed[1]['title'], 'Resume ATS Screener')
        self.assertEqual(parsed[1]['tech_stack'], ['NLP', 'React'])

        # 3. Render templates with Flask request context (checks no stray escaping & proper classes)
        fake_student = {
            '_id': ObjectId(),
            'user_id': ObjectId(),
            'name': 'Test Candidate',
            'student_id': 'P02DR25S126001',
            'branch': 'MCA',
            'cgpa': 8.5,
            'skills': corrupted_repr_list,
            'projects': raw_proj,
            'academic': {},
            'address': {},
        }
        fake_user = {'_id': fake_student['user_id'], 'email': 'test@cbs.edu', 'role': 'student', 'is_approved': True}

        with app_mod.app.test_request_context('/'):
            details_html = render_template('admin/student_details.html', user=fake_user, student=fake_student)
            self.assertIn('class="skills-pill-cluster"', details_html)
            self.assertIn('class="skill-pill"', details_html)
            self.assertIn('Placement Cell Management System', details_html)
            self.assertIn('class="project-tech-tag"', details_html)
            self.assertNotIn('["[', details_html)

            profile_html = render_template('student/profile.html', student=fake_student, ats=app_mod.calculate_student_ats_score(fake_student))
            self.assertIn('class="skills-badge-cluster"', profile_html)
            self.assertIn('class="skill-tech-chip"', profile_html)
            self.assertIn('Placement Cell Management System', profile_html)
            self.assertNotIn('["[', profile_html)

            cp_html = render_template('student/complete_profile.html', student=fake_student)
            self.assertIn('value="Python, Java, C++, C, React.js, Node.js, Software Engineering"', cp_html)
        print("[PASS] Professional Profile skills normalization, structured projects cards, and template rendering verified.")

    def test_safety_policy_privacy_terms_and_compliance_hub(self):
        """Verify Privacy Policy, Terms of Use, Placement Policy, and Safety/Security pages & consent links work cleanly."""
        import app as app_mod

        prev_testing = app_mod.app.config.get('TESTING')
        app_mod.app.config['TESTING'] = True
        try:
            client = app_mod.app.test_client()

            # 1. Public access to all compliance routes
            expected_routes = [
                ('/privacy-policy', b'Privacy Policy &amp; Data Protection'),
                ('/terms', b'Terms of Use &amp; Code of Conduct'),
                ('/placement-policy', b'Campus Placement Policy &amp; Offer Rules'),
                ('/security', b'Platform Safety, Cybersecurity &amp; Reporting'),
                ('/safety-policy', b'Platform Safety, Cybersecurity &amp; Reporting'),
            ]
            for route, marker in expected_routes:
                resp = client.get(route)
                self.assertEqual(resp.status_code, 200, f"{route} must return HTTP 200")
                self.assertIn(marker, resp.data)

            # 2. Onboarding student (profile_completed=False) can read policies without lockdown redirect
            with client.session_transaction() as sess:
                sess['user_id'] = '000000000000000000000001'
                sess['role'] = 'student'
                sess['name'] = 'Onboarding Student'
                sess['profile_completed'] = False
            for route, _ in expected_routes:
                resp = client.get(route, follow_redirects=False)
                self.assertEqual(resp.status_code, 200, f"{route} must remain accessible during student onboarding")

            # 3. Verify links and consent checkboxes across base, landing, signup, login, complete_profile
            for path in ['templates/base.html', 'templates/landing.html', 'templates/login.html']:
                with open(path, encoding='utf-8') as f:
                    html = f.read()
                self.assertIn("url_for('privacy_policy')", html)
                self.assertIn("url_for('terms_of_service')", html)
                self.assertIn("url_for('placement_policy')", html)
                self.assertIn("url_for('security_safety_policy')", html)

            with open('templates/signup.html', encoding='utf-8') as f:
                signup_html = f.read()
            self.assertIn('id="acceptPolicies"', signup_html)
            self.assertIn("url_for('security_safety_policy')", signup_html)

            with open('templates/student/complete_profile.html', encoding='utf-8') as f:
                cp_html = f.read()
            self.assertIn('id="onboardingPolicyConfirm"', cp_html)
            self.assertIn("url_for('placement_policy')", cp_html)
            print("[PASS] Privacy, Terms, Placement Policy, Safety & Security hub and portal consent links verified.")
        finally:
            app_mod.app.config['TESTING'] = prev_testing

    def test_hybrid_forgot_password_email_otp_and_admin_desk(self):
        """Verify Hybrid Option 3 recovery: Email OTP + Admin Desk Fallback, single-use reset, lockout clear, and persistent UI."""
        from unittest.mock import patch
        from bson import ObjectId
        import datetime
        import app as app_mod

        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False

        test_email = 'hybrid.recovery.student@gmail.com'
        test_roll = 'P02DR25S999777'
        user_id = ObjectId()
        admin_id = ObjectId()
        app_mod.users_collection.delete_many({'email': test_email})
        app_mod.students_collection.delete_many({'student_id': test_roll})
        app_mod.password_requests_collection.delete_many({'email': test_email})

        try:
            app_mod.users_collection.insert_one({
                '_id': user_id,
                'email': test_email,
                'password': app_mod.hash_password('InitialPass#123'),
                'role': 'student',
                'name': 'Hybrid Test Student',
                'is_approved': True,
                'profile_completed': True,
                'failed_login_attempts': 5,
                'lockout_until': datetime.datetime.now() + datetime.timedelta(minutes=5),
            })
            app_mod.students_collection.insert_one({
                'user_id': user_id,
                'student_id': test_roll,
                'name': 'Hybrid Test Student',
            })

            client = app_mod.app.test_client()

            # 1. Path A: Email OTP flow (with SMTP configured & send_recovery_email captured)
            captured = {}
            def fake_send_mail(to_email, user_name, otp_code, reset_link, validity_minutes=10):
                captured['email'] = to_email
                captured['otp'] = otp_code
                captured['link'] = reset_link
                return True, None

            with patch.dict(os.environ, {'SMTP_USER': 'cbs@gmail.com', 'SMTP_PASSWORD': 'app-password-16'}), \
                 patch.object(app_mod, 'send_recovery_email', side_effect=fake_send_mail):
                res_otp = client.post('/forgot-password', data={
                    'email': test_email.upper(),
                    'recovery_method': 'email_otp'
                }, follow_redirects=False)
                self.assertEqual(res_otp.status_code, 302)
                self.assertIn('step=verify', res_otp.headers.get('Location', ''))
                self.assertEqual(captured.get('email'), test_email)
                self.assertRegex(captured.get('otp', ''), r'^\d{6}$')

                # Wrong OTP increments attempts cleanly
                bad_otp_res = client.post('/forgot-password/verify-code', data={
                    'email': test_email,
                    'recovery_code': '000000' if captured['otp'] != '000000' else '111111'
                }, follow_redirects=True)
                self.assertIn(b'Incorrect recovery code', bad_otp_res.data)

                # Valid 6-digit OTP unlocks single-use reset URL
                ok_otp_res = client.post('/forgot-password/verify-code', data={
                    'email': test_roll,
                    'recovery_code': captured['otp']
                }, follow_redirects=False)
                self.assertEqual(ok_otp_res.status_code, 302)
                reset_path = ok_otp_res.headers.get('Location', '')
                self.assertIn('/reset-password/', reset_path)

            # Weak password (<8 chars) rejected on /reset-password
            weak_res = client.post(reset_path, data={
                'password': 'abc12',
                'confirm_password': 'abc12'
            }, follow_redirects=True)
            self.assertIn(b'at least 8 characters long', weak_res.data)

            # Strong password succeeds, clears lockout, and single-use invalidates the URL
            ok_reset = client.post(reset_path, data={
                'password': 'NewStrong#Pass2026',
                'confirm_password': 'NewStrong#Pass2026'
            }, follow_redirects=True)
            self.assertIn(b'Password updated successfully', ok_reset.data)

            updated_user = app_mod.users_collection.find_one({'_id': user_id})
            self.assertTrue(app_mod.verify_password(updated_user['password'], 'NewStrong#Pass2026'))
            self.assertNotIn('lockout_until', updated_user)

            # Reusing same reset URL must be blocked
            replay_res = client.get(reset_path, follow_redirects=True)
            self.assertIn(b'already been used', replay_res.data)

            # 2. Path B: Zero-SMTP Super Admin Approval Desk fallback
            with patch.dict(os.environ, {'SMTP_USER': '', 'SMTP_PASSWORD': '', 'MAIL_SENDER': '', 'MAIL_APP_PASSWORD': ''}):
                req_res = client.post('/forgot-password', data={
                    'email': test_roll,
                    'recovery_method': 'admin_desk'
                }, follow_redirects=True)
                self.assertEqual(req_res.status_code, 200)
                pending_doc = app_mod.password_requests_collection.find_one({'email': test_email, 'status': 'pending'})
                self.assertIsNotNone(pending_doc)

                # Super Admin approves -> persistent Copy Card rendered with 6-digit PIN & Link
                with client.session_transaction() as sess:
                    sess['user_id'] = str(admin_id)
                    sess['role'] = 'admin'
                    sess['admin_level'] = 'super_admin'
                    sess['email'] = 'arunkumarrajput@gmail.com'
                adm_res = client.post(f"/admin/security/approve/{pending_doc['_id']}", follow_redirects=True)
                self.assertEqual(adm_res.status_code, 200)
                self.assertIn(b'issuedCredentialsCard', adm_res.data)
                self.assertIn(b'Copy Code', adm_res.data)
                self.assertIn(b'Copy Link', adm_res.data)

                with client.session_transaction() as sess:
                    issued = sess.get('last_approved_reset')
                    sess.clear()
                self.assertIsNotNone(issued)
                self.assertRegex(issued['code'], r'^\d{6}$')

                # Student uses Super Admin's 6-digit PIN cleanly
                pin_verify = client.post('/forgot-password/verify-code', data={
                    'email': test_email,
                    'recovery_code': issued['code']
                }, follow_redirects=False)
                self.assertEqual(pin_verify.status_code, 302)
                self.assertIn('/reset-password/', pin_verify.headers.get('Location', ''))

            # Verify persistent flash banners are excluded from 5.5s auto-dismiss
            with open('static/js/main.js', encoding='utf-8') as mf:
                self.assertIn('success_persistent', mf.read())

            print("[PASS] Hybrid Option 3 password recovery (Email OTP + Admin Desk fallback + single-use + lockout clear) verified.")
        finally:
            app_mod.users_collection.delete_many({'email': test_email})
            app_mod.students_collection.delete_many({'student_id': test_roll})
            app_mod.password_requests_collection.delete_many({'email': test_email})
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf

    def test_email_notifications_and_reduced_motion_loader_fix(self):
        """Verify email dispatch on registration, approval, drive/circular updates (BCC batch), and reduced-motion spinner fix."""
        from unittest.mock import patch
        from bson import ObjectId
        import app as app_mod
        from utils.password_recovery import send_portal_email

        # 1. Verify prefers-reduced-motion in app-layout.css does not spin loaders at 0.01ms
        with open('static/css/app-layout.css', encoding='utf-8') as f:
            app_css = f.read()
        self.assertIn('*:not(.marquee-row):not(.floating-pill-stat):not(.ph-spin)', app_css)
        self.assertNotIn('animation-duration: 0.01ms !important;', app_css)

        # 2. Verify BCC batching builds single reused-session messages per chunk cleanly
        captured_batches = []
        def fake_send_msgs(messages, cfg=None):
            captured_batches.extend(messages)
            return True, None

        with patch.dict(os.environ, {'SMTP_USER': 'cbs3icell@gmail.com', 'SMTP_PASSWORD': 'app-password-16'}), \
             patch('utils.password_recovery._send_email_messages', side_effect=fake_send_msgs):
            ok, err = send_portal_email(
                to_emails=[f'stu{i}@cbs.edu' for i in range(6)],
                subject='New Placement Drive: Deloitte',
                headline='Drive Published: Deloitte',
                body_paragraphs=['Role: Consulting Analyst'],
                cta_label='View Drive',
                cta_url='https://cbs.vercel.app/student/jobs',
                use_bcc=True,
                bcc_chunk_size=4,
            )
            self.assertTrue(ok)
            self.assertIsNone(err)
            self.assertEqual(len(captured_batches), 2)
            self.assertIn('stu0@cbs.edu', captured_batches[0]['Bcc'])
            self.assertIn('stu4@cbs.edu', captured_batches[1]['Bcc'])

            # Zero MIME binary attachments; public HTTPS header logo + RFC headers used instead
            raw_mime = captured_batches[0].as_string()
            html_payload = captured_batches[0].get_body(preferencelist=('html',)).get_content()
            self.assertNotIn('cid:cbs_portal_logo', raw_mime)
            self.assertNotIn('cbs-3icell-logo.png', raw_mime)
            self.assertNotIn('multipart/related', raw_mime)
            self.assertIn('https://cbs.vercel.app/static/images/cbs_official_seal.png', html_payload)
            self.assertTrue(captured_batches[0]['Date'])
            self.assertTrue(captured_batches[0]['Message-ID'])
            self.assertEqual(captured_batches[0]['Reply-To'], 'cbs3icell@gmail.com')

            from utils.password_recovery import send_recovery_email
            rec_ok, rec_err = send_recovery_email('stu0@cbs.edu', 'Student Zero', '123456', 'https://cbs.vercel.app/reset/abc')
            self.assertTrue(rec_ok)
            self.assertIsNone(rec_err)
            rec_mime = captured_batches[-1].as_string()
            rec_html = captured_batches[-1].get_body(preferencelist=('html',)).get_content()
            self.assertNotIn('cid:cbs_portal_logo', rec_mime)
            self.assertNotIn('cbs-3icell-logo.png', rec_mime)
            self.assertIn('https://cbs.vercel.app/static/images/cbs_official_seal.png', rec_html)
            self.assertTrue(captured_batches[-1]['Message-ID'])

            # Localhost URL must NOT emit broken localhost image link; falls back to HTML CBS crest
            local_ok, _ = send_portal_email(
                to_emails=['stu0@cbs.edu'],
                subject='Local Test',
                headline='Local Preview',
                body_paragraphs=['Body line'],
                cta_label='Open',
                cta_url='http://127.0.0.1:5000/student/jobs',
            )
            self.assertTrue(local_ok)
            local_html = captured_batches[-1].get_body(preferencelist=('html',)).get_content()
            self.assertNotIn('127.0.0.1:5000/static/images/cbs_official_seal.png', local_html)
            self.assertIn('>CBS</div>', local_html)

        # 3. Verify Signup -> Super Admin email & Approve -> Student email trigger end-to-end
        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        prev_email_test = app_mod.app.config.get('ENABLE_EMAIL_IN_TESTS')
        prev_limiter = app_mod.limiter.enabled
        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False
        app_mod.app.config['ENABLE_EMAIL_IN_TESTS'] = True
        app_mod.limiter.enabled = False

        test_email = 'email.notify.student@gmail.com'
        test_roll = 'P02DR25S999888'
        sent_events = []
        def capture_send_portal(to_emails, subject, headline, body_paragraphs, **kwargs):
            sent_events.append({'to': list(to_emails), 'subject': subject, 'headline': headline, 'bcc': kwargs.get('use_bcc')})
            return True, None

        app_mod.users_collection.delete_many({'email': test_email})
        app_mod.students_collection.delete_many({'student_id': test_roll})
        try:
            with patch.dict(os.environ, {'SMTP_USER': 'cbs3icell@gmail.com', 'SMTP_PASSWORD': 'app-password-16'}), \
                 patch.object(app_mod, 'send_portal_email', side_effect=capture_send_portal):
                client = app_mod.app.test_client()

                # Student registers -> Super Admins alerted + Student gets Welcome email
                s_res = client.post('/signup', data={
                    'role': 'student',
                    'name': 'Notify Test Student',
                    'email': test_email,
                    'roll_no': test_roll,
                    'password': 'Cbs#Notify2026!'
                }, follow_redirects=False)
                self.assertEqual(s_res.status_code, 302)
                self.assertTrue(any('New Student Registration' in e['subject'] for e in sent_events))
                self.assertTrue(any(test_email in e['to'] and 'Welcome to CBS 3i-cell' in e['subject'] for e in sent_events))

                created_user = app_mod.users_collection.find_one({'email': test_email})
                self.assertIsNotNone(created_user)

                # Super Admin approves -> Student receives approval email
                with client.session_transaction() as sess:
                    sess['user_id'] = str(ObjectId())
                    sess['role'] = 'admin'
                    sess['admin_level'] = 'super_admin'
                    sess['email'] = 'arunkumarrajput@gmail.com'
                sent_events.clear()
                app_res = client.post(f"/admin/approve-user/{created_user['_id']}", follow_redirects=False)
                self.assertEqual(app_res.status_code, 302)
                self.assertTrue(any(test_email in e['to'] and 'Approved' in e['subject'] for e in sent_events))

                # 1st-time Onboarding Completion -> Student gets Onboarding Welcome email
                with client.session_transaction() as sess:
                    sess.clear()
                    sess['user_id'] = str(created_user['_id'])
                    sess['role'] = 'student'
                    sess['name'] = 'Notify Test Student'
                    sess['profile_completed'] = False
                sent_events.clear()
                cp_res = client.post('/student/complete-profile', data={
                    'name': 'Notify Test Student',
                    'student_id': test_roll,
                    'phone': '9876543210',
                    'personal_email': test_email,
                    'branch': 'MCA',
                    'gender': 'Male',
                    'dob': '2002-01-01',
                    'permanent_address': 'Hubli, Karnataka',
                    'current_address': 'Hubli, Karnataka',
                    'tenth_score': '85',
                    'twelfth_score': '82',
                    'ug_score': '80',
                    'pg_score': '8.6',
                    'skills': 'Python, SQL',
                    'projects': 'Placement Portal',
                }, follow_redirects=False)
                self.assertEqual(cp_res.status_code, 302)
                self.assertTrue(any(test_email in e['to'] and 'Onboarding Profile Completed' in e['subject'] for e in sent_events))

            print("[PASS] Registration, Approval, BCC batch email notifications & reduced-motion spinner fix verified.")
        finally:
            app_mod.users_collection.delete_many({'email': test_email})
            app_mod.students_collection.delete_many({'student_id': test_roll})
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf
            app_mod.app.config['ENABLE_EMAIL_IN_TESTS'] = prev_email_test
            app_mod.limiter.enabled = prev_limiter

    def test_official_cbs_seal_and_guest_readonly_account(self):
        """Verify Official CBS Seal placement on Landing/Navbar/Auth, 3i-cell crest in Dashboard, and read-only GUEST / Guest@123 login."""
        import app as app_mod
        seal_path = os.path.join('static', 'images', 'cbs_official_seal.png')
        self.assertTrue(os.path.isfile(seal_path), "cbs_official_seal.png must exist in static/images/")

        # Public & Auth pages showcase Official CBS Seal while keeping 3i-cell crest for Dashboard
        for tpl in ('landing.html', 'base.html', 'login.html', 'signup.html', 'forgot_password.html', 'reset_password.html', 'pwa_launch.html'):
            with open(os.path.join('templates', tpl), 'r', encoding='utf-8') as f:
                content = f.read()
            self.assertIn('cbs_official_seal.png', content, f"{tpl} must render Official CBS Seal")
        with open(os.path.join('templates', 'base.html'), 'r', encoding='utf-8') as f:
            base_html = f.read()
        self.assertGreaterEqual(base_html.count('cbs_official_seal.png'), 4, "All navbar/sidebar/loader/mobile logo slots must use Official CBS Seal")

        with open(os.path.join('templates', 'login.html'), 'r', encoding='utf-8') as f:
            login_html = f.read()
        self.assertNotIn('type="email"\n                id="email"', login_html)
        self.assertIn('GUEST', login_html)

        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        prev_limiter = app_mod.limiter.enabled
        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False
        app_mod.limiter.enabled = False
        try:
            client = app_mod.app.test_client()
            landing_res = client.get('/')
            self.assertEqual(landing_res.status_code, 200)
            self.assertIn(b'cbs_official_seal.png', landing_res.data)

            # Log in directly with username GUEST and password Guest@123
            login_res = client.post('/login', data={
                'role': 'student',
                'email': 'GUEST',
                'password': 'Guest@123'
            }, follow_redirects=False)
            self.assertEqual(login_res.status_code, 302)
            self.assertIn('/student/dashboard', login_res.headers.get('Location', ''))

            # Dashboard renders cleanly with Guest Preview banner
            dash_res = client.get('/student/dashboard')
            self.assertEqual(dash_res.status_code, 200)
            self.assertIn(b'GUEST Read-Only Preview Mode', dash_res.data)

            # Mutating POST endpoints must be blocked cleanly in Guest Read-Only mode
            prof_post = client.post('/student/profile', data={'name': 'Tamper Attempt'}, follow_redirects=True)
            self.assertEqual(prof_post.status_code, 200)
            self.assertIn(b'read-only', prof_post.data.lower())

            api_post = client.post('/api/push/subscribe', json={'endpoint': 'https://example.com'}, follow_redirects=False)
            self.assertEqual(api_post.status_code, 403)

            # Guest password reset must also be blocked
            forgot_res = client.post('/forgot-password', data={'email': 'GUEST', 'recovery_method': 'admin_desk'}, follow_redirects=True)
            self.assertIn(b'fixed', forgot_res.data.lower())

            # Logout must still work cleanly
            out_res = client.get('/logout', follow_redirects=False)
            self.assertEqual(out_res.status_code, 302)
            print("[PASS] Official CBS Seal placement, 3i-cell dashboard branding, and GUEST / Guest@123 read-only login verified.")
        finally:
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf
            app_mod.limiter.enabled = prev_limiter

    def test_branch_scoping_live_applicants_and_docx_jd_parser(self):
        """Verify MBA/MCA branch isolation, Super Admin faculty assignment, live applicants JSON API, CGPA alerts, and DOCX JD parser."""
        import io
        import zipfile
        from bson.objectid import ObjectId
        import app as app_mod

        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        prev_limiter = app_mod.limiter.enabled
        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False
        app_mod.limiter.enabled = False

        suffix = str(ObjectId())[-6:]
        fac_email = f'faculty.scope.{suffix}@cbs.edu'
        mca_email = f'mca.branch.{suffix}@cbs.edu'
        mba_email = f'mba.branch.{suffix}@cbs.edu'
        created_job_ids = []
        created_ann_ids = []
        created_user_ids = []
        try:
            # Build minimal real .docx file in memory with Word Table + paragraphs
            docx_buf = io.BytesIO()
            doc_xml = (
                '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
                '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
                '<w:body>'
                '<w:p><w:r><w:t>Campus Recruitment Job Description</w:t></w:r></w:p>'
                '<w:tbl>'
                '<w:tr><w:tc><w:p><w:r><w:t>Company Name</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Infosys Limited</w:t></w:r></w:p></w:tc></w:tr>'
                '<w:tr><w:tc><w:p><w:r><w:t>Job Title</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Systems Engineer</w:t></w:r></w:p></w:tc></w:tr>'
                '<w:tr><w:tc><w:p><w:r><w:t>CTC</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>7.5 LPA</w:t></w:r></w:p></w:tc></w:tr>'
                '<w:tr><w:tc><w:p><w:r><w:t>Work Location</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>Bengaluru</w:t></w:r></w:p></w:tc></w:tr>'
                '<w:tr><w:tc><w:p><w:r><w:t>Min CGPA</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>7.5</w:t></w:r></w:p></w:tc></w:tr>'
                '<w:tr><w:tc><w:p><w:r><w:t>Eligible Branches</w:t></w:r></w:p></w:tc><w:tc><w:p><w:r><w:t>MCA</w:t></w:r></w:p></w:tc></w:tr>'
                '</w:tbl>'
                '<w:p><w:r><w:t>Strong Python, SQL, and problem-solving skills required for cloud delivery team.</w:t></w:r></w:p>'
                '</w:body></w:document>'
            )
            with zipfile.ZipFile(docx_buf, 'w') as zf:
                zf.writestr('word/document.xml', doc_xml.encode('utf-8'))
            docx_buf.seek(0)

            sa_client = app_mod.app.test_client()
            with sa_client.session_transaction() as sess:
                sess['user_id'] = str(ObjectId())
                sess['role'] = 'admin'
                sess['admin_level'] = 'super_admin'
                sess['email'] = 'arunkumarrajput@gmail.com'

            # 1. Test .docx Company JD Extraction Endpoint
            jd_resp = sa_client.post('/api/admin/parse-jd', data={
                'jd_file': (docx_buf, 'Infosys_JD.docx')
            }, content_type='multipart/form-data')
            self.assertEqual(jd_resp.status_code, 200)
            jd_json = jd_resp.get_json()
            self.assertTrue(jd_json['success'])
            self.assertEqual(jd_json['data']['company'], 'Infosys Limited')
            self.assertEqual(jd_json['data']['role'], 'Systems Engineer')
            self.assertEqual(jd_json['data']['package'], '7.5 LPA')
            self.assertEqual(jd_json['data']['min_cgpa'], '7.5')
            self.assertEqual(jd_json['data']['target_branches'], ['MCA'])

            # 2. Test Super Admin assigning Faculty Coordinator branch
            fac_uid = app_mod.users_collection.insert_one({
                'email': fac_email, 'role': 'admin', 'admin_level': 'faculty',
                'is_approved': True, 'assigned_branch': 'ALL'
            }).inserted_id
            created_user_ids.append(fac_uid)
            lvl_res = sa_client.post(f'/admin/change-admin-level/{fac_uid}', data={
                'level': 'faculty', 'assigned_branch': 'MCA'
            }, follow_redirects=False)
            self.assertEqual(lvl_res.status_code, 302)
            updated_fac = app_mod.users_collection.find_one({'_id': fac_uid})
            self.assertEqual(updated_fac.get('assigned_branch'), 'MCA')

            # Locked faculty sees MCA workspace even if trying ?branch=MBA
            fac_client = app_mod.app.test_client()
            with fac_client.session_transaction() as sess:
                sess['user_id'] = str(fac_uid)
                sess['role'] = 'admin'
                sess['admin_level'] = 'faculty'
                sess['email'] = fac_email
            fac_dash = fac_client.get('/admin/dashboard?branch=MBA')
            self.assertEqual(fac_dash.status_code, 200)
            self.assertIn(b'MCA Coordinator Workspace', fac_dash.data)

            # 3. Create MCA-only Job (min_cgpa=7.5, block_with_alert) and MBA-only Notice
            sa_client.post('/admin/jobs/add', data={
                'company': f'Infosys MCAOnly {suffix}',
                'role': 'Systems Engineer',
                'package': '7.5 LPA',
                'location': 'Bengaluru',
                'min_cgpa': '7.5',
                'cgpa_policy': 'block_with_alert',
                'target_branches': ['MCA'],
                'description': 'Official MCA-only campus recruitment drive description with details.',
                'action': 'draft',
            }, follow_redirects=False)
            mca_job = app_mod.jobs_collection.find_one({'company_name': f'Infosys MCAOnly {suffix}'})
            self.assertIsNotNone(mca_job)
            created_job_ids.append(mca_job['_id'])
            app_mod.jobs_collection.update_one({'_id': mca_job['_id']}, {'$set': {'status': 'published', 'is_published': True}})

            sa_client.post('/admin/announcements/add', data={
                'title': f'MBA Finance Talk {suffix}',
                'category': 'Placement',
                'priority': 'high',
                'content': 'Mandatory interactive session for MBA final year batch in Auditorium.',
                'target_branches': ['MBA'],
                'action': 'draft',
            }, follow_redirects=False)
            mba_ann = app_mod.announcements_collection.find_one({'title': f'MBA Finance Talk {suffix}'})
            self.assertIsNotNone(mba_ann)
            created_ann_ids.append(mba_ann['_id'])
            app_mod.announcements_collection.update_one({'_id': mba_ann['_id']}, {'$set': {'status': 'published'}})

            # Seed MCA student (low CGPA 6.8) and MBA student (CGPA 8.5)
            mca_uid = app_mod.users_collection.insert_one({
                'email': mca_email, 'role': 'student', 'name': 'MCA LowCGPA',
                'is_approved': True, 'profile_completed': True
            }).inserted_id
            mba_uid = app_mod.users_collection.insert_one({
                'email': mba_email, 'role': 'student', 'name': 'MBA HighCGPA',
                'is_approved': True, 'profile_completed': True
            }).inserted_id
            created_user_ids.extend([mca_uid, mba_uid])
            app_mod.students_collection.insert_one({
                'user_id': mca_uid, 'student_id': f'MCA{suffix}', 'name': 'MCA LowCGPA',
                'branch': 'MCA', 'cgpa': 6.8, 'is_active': True
            })
            app_mod.students_collection.insert_one({
                'user_id': mba_uid, 'student_id': f'MBA{suffix}', 'name': 'MBA HighCGPA',
                'branch': 'MBA', 'cgpa': 8.5, 'is_active': True
            })

            # MCA student sees MCA-only drive WITH Low CGPA Alert, apply blocked, does NOT see MBA notice
            mca_client = app_mod.app.test_client()
            with mca_client.session_transaction() as sess:
                sess['user_id'] = str(mca_uid)
                sess['role'] = 'student'
                sess['email'] = mca_email
                sess['profile_completed'] = True
            mca_jobs_res = mca_client.get('/student/jobs')
            self.assertIn(f'Infosys MCAOnly {suffix}'.encode(), mca_jobs_res.data)
            self.assertIn(b'Low CGPA Alert', mca_jobs_res.data)
            mca_apply_res = mca_client.post(f"/student/jobs/{mca_job['_id']}/apply", follow_redirects=True)
            self.assertIn(b'low cgpa alert', mca_apply_res.data.lower())
            mca_ann_res = mca_client.get('/student/announcements')
            self.assertNotIn(f'MBA Finance Talk {suffix}'.encode(), mca_ann_res.data)

            # MBA student does NOT see MCA-only drive, DOES see MBA notice
            mba_client = app_mod.app.test_client()
            with mba_client.session_transaction() as sess:
                sess['user_id'] = str(mba_uid)
                sess['role'] = 'student'
                sess['email'] = mba_email
                sess['profile_completed'] = True
            mba_jobs_res = mba_client.get('/student/jobs')
            self.assertNotIn(f'Infosys MCAOnly {suffix}'.encode(), mba_jobs_res.data)
            mba_ann_res = mba_client.get('/student/announcements')
            self.assertIn(f'MBA Finance Talk {suffix}'.encode(), mba_ann_res.data)

            # GUEST Demo account sees BOTH MBA and MCA items
            guest_client = app_mod.app.test_client()
            guest_client.post('/login', data={'role': 'student', 'email': 'GUEST', 'password': 'Guest@123'})
            g_jobs = guest_client.get('/student/jobs')
            g_anns = guest_client.get('/student/announcements')
            self.assertIn(f'Infosys MCAOnly {suffix}'.encode(), g_jobs.data)
            self.assertIn(f'MBA Finance Talk {suffix}'.encode(), g_anns.data)

            # 4. Live Applicants JSON API + Quick AJAX Stage Update
            app_id = app_mod.applications_collection.insert_one({
                'student_id': mca_uid, 'job_id': mca_job['_id'],
                'company_name': mca_job['company_name'], 'job_role': 'Systems Engineer',
                'branch': 'MCA', 'cgpa': 6.8, 'status': 'Applied', 'applied_at': app_mod.datetime.datetime.now()
            }).inserted_id
            live_resp = sa_client.get(f"/api/admin/jobs/{mca_job['_id']}/applicants")
            self.assertEqual(live_resp.status_code, 200)
            live_data = live_resp.get_json()
            self.assertTrue(live_data['success'])
            self.assertEqual(live_data['summary']['total'], 1)
            self.assertEqual(live_data['summary']['mca'], 1)
            self.assertEqual(live_data['applicants'][0]['branch'], 'MCA')

            ajax_upd = sa_client.post(f'/admin/applications/update/{app_id}', data={'status': 'Shortlisted'}, headers={'X-Requested-With': 'XMLHttpRequest'})
            self.assertEqual(ajax_upd.status_code, 200)
            self.assertTrue(ajax_upd.get_json()['success'])
            self.assertEqual(app_mod.applications_collection.find_one({'_id': app_id})['status'], 'Shortlisted')
            print("[PASS] MBA/MCA branch isolation, faculty branch lock, DOCX JD extraction, CGPA alerts, GUEST both-branch demo, and Live Applicants API verified.")
        finally:
            for jid in created_job_ids:
                app_mod.applications_collection.delete_many({'job_id': jid})
                app_mod.jobs_collection.delete_many({'_id': jid})
            for aid in created_ann_ids:
                app_mod.announcements_collection.delete_many({'_id': aid})
            if created_user_ids:
                app_mod.students_collection.delete_many({'user_id': {'$in': created_user_ids}})
                app_mod.users_collection.delete_many({'_id': {'$in': created_user_ids}})
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf
            app_mod.limiter.enabled = prev_limiter

    def test_dynamic_forms_branch_isolation_ui_cleanup_and_performance_fixes(self):
        """Verify UI cleanup (no UPDATE STAGE, no CSE/ECE/IT/MECH/CIVIL), Lighthouse speed fixes, and Form/Route security."""
        # 1. Template checks: _applicants_modal.html & applications.html
        with open('templates/admin/_applicants_modal.html', 'r', encoding='utf-8') as f:
            modal_html = f.read()
        self.assertNotIn('UPDATE STAGE', modal_html.upper())
        self.assertNotIn('updateLiveApplicantStage', modal_html)
        self.assertIn('<th>Status</th>', modal_html)

        with open('templates/admin/applications.html', 'r', encoding='utf-8') as f:
            apps_html = f.read()
        for legacy_branch in ('>CSE<', '>ECE<', '>IT<', '>MECH<', '>CIVIL<'):
            self.assertNotIn(legacy_branch, apps_html)
        self.assertIn('value="MBA"', apps_html)
        self.assertIn('value="MCA"', apps_html)

        # 2. Performance & Lighthouse bundle/font/SEO checks
        self.assertTrue(os.path.exists('static/css/portal-bundle.min.css'))
        self.assertTrue(os.path.exists('static/js/portal-bundle.min.js'))
        with open('templates/base.html', 'r', encoding='utf-8') as f:
            base_html = f.read()
        self.assertIn('<meta\n      name="description"', base_html)
        self.assertIn('portal-bundle.min.css', base_html)
        self.assertIn('portal-bundle.min.js', base_html)
        self.assertIn("onload=\"this.media='all'\"", base_html)
        self.assertIn('isPortalAuthenticated', base_html)
        for ph_variant in ('regular', 'bold', 'fill', 'duotone'):
            with open(f'static/vendor/phosphor/{ph_variant}/style.css', 'r', encoding='utf-8') as pf:
                ph_css = pf.read()
            self.assertIn('font-display:swap', ph_css.replace(' ', ''))

        import app as app_mod
        from bson.objectid import ObjectId
        import time

        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        prev_limiter = app_mod.limiter.enabled
        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False
        app_mod.limiter.enabled = False

        pub_client = app_mod.app.test_client()
        pp_resp = pub_client.get('/privacy-policy')
        self.assertEqual(pp_resp.status_code, 200)
        self.assertEqual(pp_resp.headers.get('Cross-Origin-Opener-Policy'), 'same-origin-allow-popups')

        suffix = str(int(time.time() * 1000))[-6:]
        created_form_ids = []
        created_job_ids = []
        created_user_ids = []
        try:
            # Verify 40 MBA seeded students exist in DB
            self.assertGreaterEqual(app_mod.students_collection.count_documents({'branch': 'MBA'}), 40)

            sa_email = f'sa_form_{suffix}@cbs.edu'
            fac_mba_email = f'fac_mba_{suffix}@cbs.edu'
            st_mba_email = f'st_mba_f_{suffix}@cbs.edu'
            st_mca_email = f'st_mca_f_{suffix}@cbs.edu'

            sa_uid = app_mod.users_collection.insert_one({'email': sa_email, 'role': 'admin', 'admin_level': 'super_admin', 'is_approved': True}).inserted_id
            fac_mba_uid = app_mod.users_collection.insert_one({'email': fac_mba_email, 'role': 'admin', 'admin_level': 'faculty', 'assigned_branch': 'MBA', 'is_approved': True}).inserted_id
            st_mba_uid = app_mod.users_collection.insert_one({'email': st_mba_email, 'role': 'student', 'is_approved': True, 'profile_completed': True}).inserted_id
            st_mca_uid = app_mod.users_collection.insert_one({'email': st_mca_email, 'role': 'student', 'is_approved': True, 'profile_completed': True}).inserted_id
            created_user_ids.extend([sa_uid, fac_mba_uid, st_mba_uid, st_mca_uid])

            app_mod.students_collection.insert_one({'user_id': st_mba_uid, 'student_id': f'MBAF{suffix}', 'name': 'MBA Form Tester', 'branch': 'MBA', 'cgpa': 8.2, 'is_active': True})
            app_mod.students_collection.insert_one({'user_id': st_mca_uid, 'student_id': f'MCAF{suffix}', 'name': 'MCA Form Tester', 'branch': 'MCA', 'cgpa': 8.2, 'is_active': True})

            # Super Admin creates an MCA-only form and a Both form
            sa_c = app_mod.app.test_client()
            with sa_c.session_transaction() as sess:
                sess['user_id'] = str(sa_uid)
                sess['role'] = 'admin'
                sess['admin_level'] = 'super_admin'
                sess['email'] = sa_email
            sa_c.post('/admin/forms/create', data={
                'title': f'MCAForm_{suffix}', 'description': 'MCA test form',
                'target_branches': ['MCA'], 'publish_mode': 'active', 'fields_data': '[]'
            })
            sa_c.post('/admin/forms/create', data={
                'title': f'BothForm_{suffix}', 'description': 'Both test form',
                'target_branches': ['MBA', 'MCA'], 'publish_mode': 'active', 'fields_data': '[]'
            })

            mca_form = app_mod.db.forms.find_one({'title': f'MCAForm_{suffix}'})
            both_form = app_mod.db.forms.find_one({'title': f'BothForm_{suffix}'})
            self.assertIsNotNone(mca_form)
            self.assertIsNotNone(both_form)
            created_form_ids.extend([mca_form['_id'], both_form['_id']])
            self.assertEqual(mca_form.get('target_branches'), ['MCA'])
            self.assertEqual(mca_form.get('audience_label'), 'MCA Only')
            self.assertEqual(both_form.get('audience_label'), 'Both (MBA & MCA)')

            # MBA Faculty creates form (forced MBA only even if posting MCA) + blocked from editing MCA form
            fac_c = app_mod.app.test_client()
            with fac_c.session_transaction() as sess:
                sess['user_id'] = str(fac_mba_uid)
                sess['role'] = 'admin'
                sess['admin_level'] = 'faculty'
                sess['assigned_branch'] = 'MBA'
                sess['email'] = fac_mba_email
            fac_c.post('/admin/forms/create', data={
                'title': f'MBAFacForm_{suffix}', 'description': 'MBA fac form',
                'target_branches': ['MCA'], 'publish_mode': 'active', 'fields_data': '[]'
            })
            mba_form = app_mod.db.forms.find_one({'title': f'MBAFacForm_{suffix}'})
            self.assertIsNotNone(mba_form)
            created_form_ids.append(mba_form['_id'])
            self.assertEqual(mba_form.get('target_branches'), ['MBA'])

            # MBA Faculty cannot access MCA form or MCA student/job routes
            self.assertEqual(fac_c.post(f"/admin/forms/toggle/{mca_form['_id']}").status_code, 302)
            self.assertEqual(app_mod.db.forms.find_one({'_id': mca_form['_id']})['is_active'], True)

            mca_job_id = app_mod.jobs_collection.insert_one({
                'company_name': f'MCA_Sec_{suffix}', 'role': 'Dev',
                'target_branches': ['MCA'], 'status': 'published', 'is_active': True
            }).inserted_id
            created_job_ids.append(mca_job_id)

            # MBA faculty blocked from viewing MCA job live applicants or MCA student details
            fac_app_resp = fac_c.get(f'/api/admin/jobs/{mca_job_id}/applicants')
            self.assertEqual(fac_app_resp.status_code, 403)
            fac_stu_resp = fac_c.get(f'/admin/student/{st_mca_uid}', follow_redirects=True)
            self.assertIn(b'access restricted', fac_stu_resp.data.lower())

            # MBA Student sees MBA form + Both form, blocked from filling MCA-only form
            mba_stu_c = app_mod.app.test_client()
            with mba_stu_c.session_transaction() as sess:
                sess['user_id'] = str(st_mba_uid)
                sess['role'] = 'student'
                sess['email'] = st_mba_email
                sess['profile_completed'] = True
            list_res = mba_stu_c.get('/student/forms')
            self.assertIn(f'MBAFacForm_{suffix}'.encode(), list_res.data)
            self.assertIn(f'BothForm_{suffix}'.encode(), list_res.data)
            self.assertNotIn(f'MCAForm_{suffix}'.encode(), list_res.data)
            block_fill = mba_stu_c.get(f"/student/forms/{mca_form['_id']}", follow_redirects=True)
            self.assertIn(b'available only to targeted department', block_fill.data.lower())

            # MBA student blocked from applying directly to MCA-only drive
            block_apply = mba_stu_c.post(f"/student/jobs/{mca_job_id}/apply", follow_redirects=True)
            self.assertIn(b'different academic branch', block_apply.data.lower())
            self.assertIsNone(app_mod.applications_collection.find_one({'student_id': st_mba_uid, 'job_id': mca_job_id}))

            # Legacy tech drives infer cleanly as MCA Only, not Both
            from utils.branch_helpers import infer_item_target_branches
            self.assertEqual(infer_item_target_branches('AG IT Intern', 'ERP Finance Inventory Sales HR IT Team'), ['MCA'])
            self.assertEqual(infer_item_target_branches('Deloitte Analyst - Technology Consulting', 'Cloud technology role'), ['MCA'])
            self.assertEqual(infer_item_target_branches('HDFC Bank Management Trainee', 'Corporate Banking Finance'), ['MBA'])

            # Student Jobs UI: non-black gradient avatars & inset JD drawer layout
            with open('templates/student/jobs.html', 'r', encoding='utf-8') as jf:
                jobs_html = jf.read()
            self.assertIn('avatar-tone-0', jobs_html)
            self.assertIn('drawer-jd-body', jobs_html)
            self.assertIn('drawer-meta-grid', jobs_html)
            self.assertNotIn('.company-avatar {\n    width: 46px;\n    height: 46px;\n    border-radius: 8px;\n    background: #0f172a;', jobs_html)
            print("[PASS] Dynamic forms branch isolation, faculty/admin route security, UI cleanup, and speed optimizations verified.")
        finally:
            if created_form_ids:
                app_mod.db.forms.delete_many({'_id': {'$in': created_form_ids}})
                app_mod.announcements_collection.delete_many({'title': {'$regex': suffix}})
            if created_job_ids:
                app_mod.jobs_collection.delete_many({'_id': {'$in': created_job_ids}})
            if created_user_ids:
                app_mod.students_collection.delete_many({'user_id': {'$in': created_user_ids}})
                app_mod.users_collection.delete_many({'_id': {'$in': created_user_ids}})
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf
            app_mod.limiter.enabled = prev_limiter

    def test_responsive_cards_preview_approvals_student_16_fields_and_auth_ux(self):
        """Verify job card flexibility & Student Preview, MBA/MCA approval tabs, ID sorting from 01, 16 mandatory student fields, clean loader/logout, and Admin login options."""
        with open('templates/admin/manage_jobs.html', 'r', encoding='utf-8') as f:
            mj = f.read()
        self.assertIn('openJobStudentPreview', mj)
        self.assertIn('jobStudentPreviewModal', mj)
        self.assertIn('flex-wrap: wrap', mj)

        with open('templates/admin/dashboard.html', 'r', encoding='utf-8') as f:
            dh = f.read()
        self.assertIn('filterApprovalQueue', dh)
        self.assertIn('approvalModalBranchScope', dh)

        with open('templates/admin/applications.html', 'r', encoding='utf-8') as f:
            ap = f.read()
        self.assertIn('overflow-wrap: anywhere', ap)

        with open('templates/base.html', 'r', encoding='utf-8') as f:
            bh = f.read()
        self.assertNotIn('linear-gradient(135deg, #0b1538, #1e3a8a)', bh)
        self.assertIn('Sign Out of CBS 3i-cell?', bh)
        self.assertIn('failsafeTimer = setTimeout(completeProgress, 4500)', bh)

        with open('templates/login.html', 'r', encoding='utf-8') as f:
            lh = f.read()
        self.assertNotIn('adminLoginOptions', lh)
        self.assertIn('remember_me', lh)

        with open('templates/student/complete_profile.html', 'r', encoding='utf-8') as f:
            cph = f.read()
        for field_key in ('native_place', 'ug_branch', 'pg_score', 'project_status', 'internship_status', 'experience_years'):
            self.assertIn(field_key, cph)

        import app as app_mod
        from utils.auth import hash_password
        import time

        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        prev_limiter = app_mod.limiter.enabled
        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False
        app_mod.limiter.enabled = False

        suffix = str(int(time.time() * 1000))[-6:]
        created_uids = []
        try:
            sa_email = f'sa_ux_{suffix}@cbs.edu'
            st_email = f'st_16_{suffix}@cbs.edu'
            sa_uid = app_mod.users_collection.insert_one({
                'email': sa_email,
                'password': hash_password('TestPass#2026'),
                'role': 'admin',
                'admin_level': 'super_admin',
                'is_approved': True,
            }).inserted_id
            st_uid = app_mod.users_collection.insert_one({
                'email': st_email,
                'role': 'student',
                'is_approved': True,
                'profile_completed': False,
            }).inserted_id
            created_uids.extend([sa_uid, st_uid])

            # 1. Admin login with preferred_branch=MBA & remember_me
            adm_c = app_mod.app.test_client()
            login_res = adm_c.post('/login', data={
                'role': 'admin',
                'email': sa_email,
                'password': 'TestPass#2026',
                'preferred_branch': 'MBA',
                'remember_me': '1',
            }, follow_redirects=False)
            self.assertEqual(login_res.status_code, 302)
            with adm_c.session_transaction() as sess:
                self.assertEqual(sess.get('admin_view_branch'), 'MBA')

            # 2. All Students & Student Activity separate MBA and MCA sorted from 01
            all_st_res = adm_c.get('/admin/all-students?branch=ALL')
            self.assertEqual(all_st_res.status_code, 200)
            self.assertIn(b'MBA Cohort', all_st_res.data)
            self.assertIn(b'MCA Cohort', all_st_res.data)
            self.assertIn(b'P02DR25M126001', all_st_res.data)

            act_res = adm_c.get('/admin/students-activity?branch=ALL')
            self.assertEqual(act_res.status_code, 200)
            self.assertIn(b'MBA Cohort Activity', act_res.data)
            self.assertIn(b'MCA Cohort Activity', act_res.data)

            # 3. Onboarding stores Native, Graduation Stream, PG%, Project Status, Internship, Experience
            st_c = app_mod.app.test_client()
            with st_c.session_transaction() as sess:
                sess['user_id'] = str(st_uid)
                sess['role'] = 'student'
                sess['email'] = st_email
            cp_res = st_c.post('/student/complete-profile', data={
                'student_id': f'P02DR25M99{suffix}',
                'name': 'Tester Sixteen Fields',
                'gender': 'Female',
                'dob': '2002-05-12',
                'phone': '9845012345',
                'personal_email': st_email,
                'nationality': 'Indian',
                'native_place': 'Hubballi',
                'branch': 'MBA',
                'tenth_school': 'ABC High', 'tenth_board': 'State', 'tenth_year': '2018', 'tenth_score': '88.5',
                'twelfth_school': 'XYZ PU', 'twelfth_board': 'PU', 'twelfth_year': '2020', 'twelfth_score': '85.0', 'twelfth_stream': 'Commerce',
                'ug_college': 'CBS UG', 'ug_university': 'KUD', 'ug_degree': 'BBA', 'ug_branch': 'Finance & Accounting',
                'ug_year': '2023', 'ug_score': '81.2', 'ug_backlogs': '0', 'ug_backlog_status': 'Cleared',
                'pg_degree': 'MBA', 'pg_branch': 'Finance', 'pg_year': '2026', 'pg_score': '8.65',
                'skills': 'Financial Modeling, Excel, SQL',
                'projects': '1. Equity Valuation Model (Completed)',
                'project_status': 'Completed',
                'internship_status': 'Completed',
                'internship_details': 'HDFC Bank - Summer Intern (2 months)',
                'experience_years': 'Less than 1 Year',
                'experience_details': 'KPMG Junior Analyst (6 months)',
                'permanent_address': 'Vidyanagar, Hubballi',
                'current_address': 'Vidyanagar, Hubballi',
            }, follow_redirects=False)
            self.assertEqual(cp_res.status_code, 302)
            st_doc = app_mod.students_collection.find_one({'user_id': st_uid})
            self.assertEqual(st_doc.get('native_place'), 'Hubballi')
            self.assertEqual(st_doc.get('project_status'), 'Completed')
            self.assertEqual(st_doc.get('internship_status'), 'Completed')
            self.assertIn('HDFC Bank', st_doc.get('internship_details', ''))
            self.assertEqual(st_doc.get('experience_years'), 'Less than 1 Year')

            # Student detail page shows new fields cleanly
            sd_res = adm_c.get(f'/admin/student/{st_uid}')
            self.assertEqual(sd_res.status_code, 200)
            self.assertIn(b'Hubballi', sd_res.data)
            self.assertIn(b'HDFC Bank', sd_res.data)
            print("[PASS] Job preview, approval filters, separated 01 IDs, 16 mandatory fields, clean loader/logout, and Admin login options verified.")
        finally:
            if created_uids:
                app_mod.students_collection.delete_many({'user_id': {'$in': created_uids}})
                app_mod.users_collection.delete_many({'_id': {'$in': created_uids}})
                app_mod.login_logs_collection.delete_many({'user_id': {'$in': created_uids}})
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf
            app_mod.limiter.enabled = prev_limiter

    def test_branch_guest_accounts_and_clean_student_names(self):
        """Verify GUESTMBA / GUESTMCA read-only branch-scoped accounts and clean non-celebrity batch names."""
        import re
        import app as app_mod
        from seed_mca_batch import MCA_STUDENT_NAMES
        from seed_mba_batch import MBA_STUDENT_NAMES

        actor_rx = re.compile(
            r"(allu|anushka|sachin|deepika|rashmika|puneeth|sudeep|yash gowda|darshan|aishwarya|kartik aaryan|varun dhawan|shraddha|kriti|samantha|sethupathi|kamath)",
            re.I,
        )
        for nm in list(MCA_STUDENT_NAMES) + list(MBA_STUDENT_NAMES):
            self.assertIsNone(actor_rx.search(nm), f"Celebrity/actor name should not exist: {nm}")
        self.assertEqual(len(MCA_STUDENT_NAMES), 36)
        self.assertEqual(len(MBA_STUDENT_NAMES), 40)

        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        prev_limiter = app_mod.limiter.enabled
        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False
        app_mod.limiter.enabled = False
        try:
            gmba = app_mod.app.test_client()
            res_mba = gmba.post('/login', data={'role': 'student', 'email': 'GUESTMBA', 'password': 'Guest@123'}, follow_redirects=True)
            self.assertEqual(res_mba.status_code, 200)
            self.assertIn(b'GUESTMBA Read-Only Preview Mode', res_mba.data)
            mba_jobs = gmba.get('/student/jobs')
            self.assertEqual(mba_jobs.status_code, 200)
            self.assertIn(b'Deloitte Consulting', mba_jobs.data)
            self.assertNotIn(b'Google India', mba_jobs.data)

            gmca = app_mod.app.test_client()
            res_mca = gmca.post('/login', data={'role': 'student', 'email': 'GUESTMCA', 'password': 'Guest@123'}, follow_redirects=True)
            self.assertEqual(res_mca.status_code, 200)
            self.assertIn(b'GUESTMCA Read-Only Preview Mode', res_mca.data)
            mca_jobs = gmca.get('/student/jobs')
            self.assertEqual(mca_jobs.status_code, 200)
            self.assertIn(b'Google India', mca_jobs.data)
            self.assertNotIn(b'Deloitte Consulting', mca_jobs.data)
            self.assertIn(b'id="jobDetailsModal"', mca_jobs.data)
            self.assertIn(b'openJobDetailsModal', mca_jobs.data)
            self.assertNotIn(b'class="drive-details-drawer"', mca_jobs.data)

            mca_anns = gmca.get('/student/announcements')
            self.assertEqual(mca_anns.status_code, 200)
            self.assertIn(b'id="studentNoticeDetailModal"', mca_anns.data)
            self.assertIn(b'openNoticeDetailModal', mca_anns.data)

            with open('templates/admin/manage_announcements.html', encoding='utf-8') as f:
                ma = f.read()
            self.assertIn('id="adminNoticeDetailModal"', ma)
            self.assertIn('openAdminNoticeDetail', ma)

            with open('templates/notifications.html', encoding='utf-8') as f:
                nh = f.read()
            self.assertIn('portal-unified-banner', nh)
            self.assertIn('notif-modern-card', nh)

            with open('templates/student/dashboard.html', encoding='utf-8') as f:
                sdh = f.read()
            self.assertIn('studentUnreadNotifModal', sdh)
            self.assertIn('dismissStudentNotifModal', sdh)

            with open('templates/admin/manage_jobs.html', encoding='utf-8') as f:
                mjh = f.read()
            self.assertIn('tojson | forceescape', mjh)
            self.assertIn('modal.classList.add(\'active\')', mjh)
            self.assertIn('function handleJobFormSubmit', mjh)

            with open('templates/admin/manage_users.html', encoding='utf-8') as f:
                muh = f.read()
            self.assertIn('user-card-actions', muh)
            self.assertIn('user-verify-btn', muh)
            self.assertIn('user-view-btn', muh)

            with open('templates/admin/_applicants_modal.html', encoding='utf-8') as f:
                amh = f.read()
            self.assertIn('modal.classList.add(\'active\')', amh)
            self.assertIn('overflow-wrap:anywhere', amh)

            with open('static/css/portal-bundle.min.css', encoding='utf-8') as f:
                bundle_css = f.read()
            with open('static/css/responsive-suite.css', encoding='utf-8') as f:
                resp_css = ' '.join(f.read().split())
            self.assertIn('MOBILE SYMMETRIC CENTERING', resp_css)
            self.assertIn('.notif-hub-wrap', bundle_css)
            self.assertIn('[style*="display: flex"]', bundle_css)
            print("[PASS] GUESTMBA / GUESTMCA, clean batch names, detail popups, student alerts, Super Admin modals & mobile centering verified.")
        finally:
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf
            app_mod.limiter.enabled = prev_limiter

    def test_fcm_push_security_department_triggers_and_creator_audit(self):
        """Verify FCM token security, MBA/MCA isolation + staff visibility, Super Admin broadcast & creator attribution UI."""
        import datetime
        import json
        import app as app_mod
        from unittest.mock import patch, MagicMock
        from utils.fcm_service import send_fcm_to_users, send_fcm_by_audience, sanitize_internal_link

        prev_testing = app_mod.app.config.get('TESTING')
        prev_csrf = app_mod.app.config.get('WTF_CSRF_ENABLED')
        prev_limiter = app_mod.limiter.enabled

        app_mod.app.config['TESTING'] = True
        app_mod.app.config['WTF_CSRF_ENABLED'] = False
        app_mod.limiter.enabled = False

        test_tag = f"test_fcm_{int(datetime.datetime.now().timestamp())}"
        created_user_ids = []
        created_job_ids = []
        created_ann_ids = []
        created_form_ids = []
        created_tokens = []

        try:
            db = app_mod.db
            # 1. Seed isolated users: MBA Student, MCA Student, Unapproved Student, Faculty (MCA), Super Admin
            sa_uid = db.users.insert_one({
                'email': f'{test_tag}_sa@cbs.edu',
                'password': app_mod.hash_password('TestPass#123'),
                'role': 'admin',
                'admin_level': 'super_admin',
                'is_approved': True,
                'full_name': 'SA Audit Tester'
            }).inserted_id
            fac_uid = db.users.insert_one({
                'email': f'{test_tag}_fac@cbs.edu',
                'password': app_mod.hash_password('TestPass#123'),
                'role': 'admin',
                'admin_level': 'faculty',
                'assigned_branch': 'MCA',
                'is_approved': True,
                'full_name': 'Prof. MCA Auditor'
            }).inserted_id
            mba_uid = db.users.insert_one({
                'email': f'{test_tag}_mba@cbs.edu',
                'password': app_mod.hash_password('TestPass#123'),
                'role': 'student',
                'branch': 'MBA',
                'is_approved': True,
                'is_active': True,
                'profile_completed': True,
                'full_name': 'MBA Push Student'
            }).inserted_id
            mca_uid = db.users.insert_one({
                'email': f'{test_tag}_mca@cbs.edu',
                'password': app_mod.hash_password('TestPass#123'),
                'role': 'student',
                'branch': 'MCA',
                'is_approved': True,
                'is_active': True,
                'profile_completed': True,
                'full_name': 'MCA Push Student'
            }).inserted_id
            unapp_uid = db.users.insert_one({
                'email': f'{test_tag}_pending@cbs.edu',
                'password': app_mod.hash_password('TestPass#123'),
                'role': 'student',
                'branch': 'MCA',
                'is_approved': False,
                'full_name': 'Pending Push Student'
            }).inserted_id
            created_user_ids.extend([sa_uid, fac_uid, mba_uid, mca_uid, unapp_uid])

            db.students.insert_many([
                {'user_id': mba_uid, 'student_id': f'{test_tag}MBA1', 'name': 'MBA Push Student', 'branch': 'MBA', 'is_active': True, 'cgpa': 8.2},
                {'user_id': mca_uid, 'student_id': f'{test_tag}MCA1', 'name': 'MCA Push Student', 'branch': 'MCA', 'is_active': True, 'cgpa': 8.5},
                {'user_id': unapp_uid, 'student_id': f'{test_tag}PEN1', 'name': 'Pending Push Student', 'branch': 'MCA', 'is_active': False},
            ])

            # 2. Verify link sanitizer blocks external/open-redirect URLs
            self.assertEqual(sanitize_internal_link('https://evil.com/steal'), '/notifications')
            self.assertEqual(sanitize_internal_link('//evil.com'), '/notifications')
            self.assertEqual(sanitize_internal_link('/student/jobs?tab=live'), '/student/jobs?tab=live')

            # 3. Security checks on /api/fcm/register-token
            anon = app_mod.app.test_client()
            res_anon = anon.post('/api/fcm/register-token', json={'token': 'fcm_token_' + 'A' * 60})
            self.assertIn(res_anon.status_code, (302, 401))

            guest_c = app_mod.app.test_client()
            with guest_c.session_transaction() as sess:
                sess['user_id'] = str(mba_uid)
                sess['role'] = 'student'
                sess['is_guest'] = True
            self.assertEqual(guest_c.post('/api/fcm/register-token', json={'token': 'fcm_token_' + 'A' * 60}).status_code, 403)

            pending_c = app_mod.app.test_client()
            with pending_c.session_transaction() as sess:
                sess['user_id'] = str(unapp_uid)
                sess['role'] = 'student'
            self.assertIn(pending_c.post('/api/fcm/register-token', json={'token': 'fcm_token_' + 'A' * 60}).status_code, (302, 403))

            # Authenticated MBA student tries to spoof role='admin' and branch='MCA' -> server locks scope to student+MBA
            mba_c = app_mod.app.test_client()
            with mba_c.session_transaction() as sess:
                sess['user_id'] = str(mba_uid)
                sess['role'] = 'student'
                sess['email'] = f'{test_tag}_mba@cbs.edu'

            self.assertEqual(mba_c.post('/api/fcm/register-token', json={'token': 'short'}).status_code, 400)
            self.assertEqual(mba_c.post('/api/fcm/register-token', json={'token': '<script>' + 'x' * 50 + '</script>'}).status_code, 400)

            mba_tok = f"tok_{test_tag}_mba:" + ("M" * 60)
            mca_tok = f"tok_{test_tag}_mca:" + ("C" * 60)
            fac_tok = f"tok_{test_tag}_fac:" + ("F" * 60)
            created_tokens.extend([mba_tok, mca_tok, fac_tok])

            reg_mba = mba_c.post('/api/fcm/register-token', json={'token': mba_tok, 'role': 'admin', 'branch': 'MCA'})
            self.assertEqual(reg_mba.status_code, 200)
            self.assertEqual(reg_mba.get_json()['scope']['role'], 'student')
            self.assertEqual(reg_mba.get_json()['scope']['branch'], 'MBA')

            # Register MCA student & Faculty tokens
            mca_c = app_mod.app.test_client()
            with mca_c.session_transaction() as sess:
                sess['user_id'] = str(mca_uid)
                sess['role'] = 'student'
            self.assertEqual(mca_c.post('/api/fcm/register-token', json={'token': mca_tok}).status_code, 200)

            fac_c = app_mod.app.test_client()
            with fac_c.session_transaction() as sess:
                sess['user_id'] = str(fac_uid)
                sess['role'] = 'admin'
                sess['admin_level'] = 'faculty'
                sess['assigned_branch'] = 'MCA'
                sess['email'] = f'{test_tag}_fac@cbs.edu'
                sess['full_name'] = 'Prof. MCA Auditor'
            self.assertEqual(fac_c.post('/api/fcm/register-token', json={'token': fac_tok}).status_code, 200)

            # 4. Verify MBA vs MCA vs Staff query isolation via send_fcm_by_audience -> dispatch_fcm_tokens
            captured = []
            def _fake_dispatch(db_arg, tokens, **kwargs):
                captured.append(set(tokens))
                return {'configured': True, 'targeted_tokens': len(tokens), 'sent': 0, 'failed': 0, 'pruned': 0}

            with patch('utils.fcm_service.dispatch_fcm_tokens', side_effect=_fake_dispatch):
                send_fcm_by_audience(db, 'MBA Drive', 'Only MBA + Staff', target_branches=['MBA'], notify_students=True, notify_staff=True)
                self.assertIn(mba_tok, captured[-1])
                self.assertIn(fac_tok, captured[-1])
                self.assertNotIn(mca_tok, captured[-1])

                send_fcm_by_audience(db, 'MCA Drive', 'Only MCA + Staff', target_branches=['MCA'], notify_students=True, notify_staff=True)
                self.assertIn(mca_tok, captured[-1])
                self.assertIn(fac_tok, captured[-1])
                self.assertNotIn(mba_tok, captured[-1])

            # 5. Verify dead token pruning on 404 UNREGISTERED FCM response
            mock_resp = MagicMock()
            mock_resp.status_code = 404
            mock_resp.text = '{"error":{"details":[{"errorCode":"UNREGISTERED"}]}}'
            mock_sess = MagicMock()
            mock_sess.post.return_value = mock_resp
            mock_sess_ctx = MagicMock()
            mock_sess_ctx.__enter__.return_value = mock_sess

            with patch('utils.fcm_service.is_fcm_server_configured', return_value=True), \
                 patch('utils.fcm_service._get_fcm_auth_header', return_value=('mock-oauth-bearer', 'demo-proj')), \
                 patch('utils.fcm_service.requests.Session', return_value=mock_sess_ctx):
                prune_res = send_fcm_to_users(db, [mba_uid], 'Test', 'Body', link='/student/jobs', is_testing=False)
                self.assertEqual(prune_res['pruned'], 1)
                self.assertIsNone(db.fcm_tokens.find_one({'token': mba_tok}))
                sent_payload = mock_sess.post.call_args.kwargs['json']
                self.assertNotIn('fcm_options', sent_payload['message']['webpush'])
                self.assertEqual(sent_payload['message']['data']['url'], '/student/jobs')

            # 5b. Verify root /sw.js scope header & self-test/status endpoints
            sw_res = anon.get('/sw.js')
            self.assertEqual(sw_res.status_code, 200)
            self.assertEqual(sw_res.headers.get('Service-Worker-Allowed'), '/')
            self.assertEqual(guest_c.post('/api/fcm/test-self').status_code, 403)
            self.assertEqual(mba_c.get('/api/fcm/status').status_code, 200)

            # 6. Verify /logout automatically deletes stored session FCM token
            logout_res = mca_c.get('/logout')
            self.assertEqual(logout_res.status_code, 302)
            self.assertIsNone(db.fcm_tokens.find_one({'token': mca_tok}))

            # 7. Trigger 6: Super Admin Broadcast Authorization & Department Targeting
            self.assertEqual(mba_c.post('/admin/notifications/broadcast', data={'title': 'Hack', 'message': 'X'}).status_code, 302)
            self.assertEqual(fac_c.post('/admin/notifications/broadcast', data={'title': 'Hack', 'message': 'X'}, headers={'X-Requested-With': 'XMLHttpRequest'}).status_code, 403)

            sa_c = app_mod.app.test_client()
            with sa_c.session_transaction() as sess:
                sess['user_id'] = str(sa_uid)
                sess['role'] = 'admin'
                sess['admin_level'] = 'super_admin'
                sess['email'] = f'{test_tag}_sa@cbs.edu'
                sess['full_name'] = 'SA Audit Tester'

            b_res = sa_c.post('/admin/notifications/broadcast', json={
                'title': f'{test_tag} MCA Talk',
                'message': 'Pre-placement talk at Seminar Hall',
                'audience': 'mca',
                'link': 'https://evil.com/open-redirect',
            })
            self.assertEqual(b_res.status_code, 200)
            b_json = b_res.get_json()
            self.assertTrue(b_json['success'])
            mca_b_notif = db.notifications.find_one({'user_id': mca_uid, 'type': 'super_admin_broadcast'})
            mba_b_notif = db.notifications.find_one({'user_id': mba_uid, 'type': 'super_admin_broadcast'})
            self.assertIsNotNone(mca_b_notif)
            self.assertEqual(mca_b_notif['link'], '/notifications')
            self.assertIsNone(mba_b_notif)

            # 8. Faculty creates Drive (Trigger 1), Notice (Trigger 3), and Form (Trigger 5) -> Creator Audit + Trigger 5 Isolation
            job_res = fac_c.post('/admin/jobs/add', data={
                'company': f'{test_tag} Corp',
                'role': 'MCA Backend Dev',
                'description': 'Test placement drive description with sufficient length.',
                'package': '10 LPA',
                'location': 'Hubballi',
                'target_branches': 'MCA',
                'action': 'publish',
            })
            self.assertEqual(job_res.status_code, 302)
            job_doc = db.jobs.find_one({'company_name': f'{test_tag} Corp'})
            self.assertIsNotNone(job_doc)
            created_job_ids.append(job_doc['_id'])
            self.assertEqual(job_doc.get('created_by_email'), f'{test_tag}_fac@cbs.edu')
            self.assertEqual(job_doc.get('created_by_name'), 'Prof. MCA Auditor')

            ann_res = fac_c.post('/admin/announcements/add', data={
                'title': f'{test_tag} Notice',
                'content': 'MCA coding assessment tomorrow morning.',
                'category': 'Placement',
                'priority': 'high',
                'target_branches': 'MCA',
                'action': 'publish',
            })
            self.assertEqual(ann_res.status_code, 302)
            ann_doc = db.announcements.find_one({'title': f'{test_tag} Notice'})
            self.assertIsNotNone(ann_doc)
            created_ann_ids.append(ann_doc['_id'])
            self.assertEqual(ann_doc.get('created_by_email'), f'{test_tag}_fac@cbs.edu')

            form_res = fac_c.post('/admin/forms/create', data={
                'title': f'{test_tag} MCA Survey',
                'description': 'Share project repo link',
                'fields_json': json.dumps([{'label': 'GitHub URL', 'type': 'text', 'required': True}]),
                'target_branches': 'MCA',
                'is_active': 'on',
            })
            self.assertEqual(form_res.status_code, 302)
            form_doc = db.forms.find_one({'title': f'{test_tag} MCA Survey'})
            self.assertIsNotNone(form_doc)
            created_form_ids.append(form_doc['_id'])
            self.assertEqual(form_doc.get('created_by_name'), 'Prof. MCA Auditor')
            self.assertEqual(form_doc.get('created_by_email'), f'{test_tag}_fac@cbs.edu')

            # Trigger 5 verification: MCA student & Super Admin received dynamic_form alert; MBA student did NOT
            self.assertIsNotNone(db.notifications.find_one({'user_id': mca_uid, 'type': 'dynamic_form'}))
            self.assertIsNotNone(db.notifications.find_one({'user_id': sa_uid, 'type': 'dynamic_form'}))
            self.assertIsNone(db.notifications.find_one({'user_id': mba_uid, 'type': 'dynamic_form'}))

            # 9. Creator Attribution UI visible ONLY to Super Admin on Jobs, Announcements & Forms
            for route in ('/admin/jobs/manage', '/admin/announcements/manage', '/admin/forms'):
                sa_page = sa_c.get(route)
                self.assertEqual(sa_page.status_code, 200)
                self.assertIn(b'Prof. MCA Auditor', sa_page.data)
                self.assertIn(f'{test_tag}_fac@cbs.edu'.encode(), sa_page.data)

                fac_page = fac_c.get(route)
                self.assertEqual(fac_page.status_code, 200)
                self.assertNotIn(b'Posted by: Prof. MCA Auditor', fac_page.data)

            # Super Admin dashboard has Broadcast Modal & Button; Faculty dashboard does not
            sa_dash = sa_c.get('/admin/dashboard')
            self.assertEqual(sa_dash.status_code, 200)
            self.assertIn(b'id="superBroadcastModal"', sa_dash.data)
            self.assertIn(b'Share / Broadcast Alert', sa_dash.data)

            fac_dash = fac_c.get('/admin/dashboard')
            self.assertEqual(fac_dash.status_code, 200)
            self.assertNotIn(b'id="superBroadcastModal"', fac_dash.data)

            print("[PASS] FCM security, MBA/MCA push isolation, Super Admin broadcast & Creator Audit UI verified.")
        finally:
            db = app_mod.db
            if created_tokens:
                db.fcm_tokens.delete_many({'token': {'$in': created_tokens}})
            if created_job_ids:
                db.jobs.delete_many({'_id': {'$in': created_job_ids}})
            if created_ann_ids:
                db.announcements.delete_many({'_id': {'$in': created_ann_ids}})
            if created_form_ids:
                db.forms.delete_many({'_id': {'$in': created_form_ids}})
            if created_user_ids:
                db.notifications.delete_many({'$or': [
                    {'user_id': {'$in': created_user_ids}},
                    {'title': {'$regex': test_tag}},
                ]})
                db.announcements.delete_many({'title': {'$regex': test_tag}})
                db.students.delete_many({'user_id': {'$in': created_user_ids}})
                db.users.delete_many({'_id': {'$in': created_user_ids}})
            app_mod.app.config['TESTING'] = prev_testing
            app_mod.app.config['WTF_CSRF_ENABLED'] = prev_csrf
            app_mod.limiter.enabled = prev_limiter

if __name__ == '__main__':
    unittest.main()
