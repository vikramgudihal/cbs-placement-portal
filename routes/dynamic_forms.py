from flask import Blueprint, render_template, request, redirect, url_for, flash, session, Response, current_app, jsonify, abort
from utils.db import get_db, get_fs
from utils.branch_helpers import (
    SUPPORTED_BRANCHES,
    normalize_branch_code,
    normalize_admin_assigned_branch,
    parse_target_branches,
    is_visible_to_branch,
    format_branch_audience_label,
    student_branch_query,
    target_branch_item_query,
)
from utils.creator_audit import build_creator_fields, attach_creator_metadata
from utils.fcm_service import send_fcm_by_audience
from bson.objectid import ObjectId
import datetime
import csv
import io
import json

dynamic_forms_bp = Blueprint('dynamic_forms', __name__)


def _get_form_admin_branch_ctx(db):
    """Resolve current admin/faculty active department view & lock state."""
    admin_level = session.get('admin_level')
    assigned_branch = normalize_admin_assigned_branch(session.get('assigned_branch'))
    try:
        uid = ObjectId(session.get('user_id'))
        u_doc = db.users.find_one({'_id': uid}, {'admin_level': 1, 'assigned_branch': 1})
        if u_doc:
            admin_level = u_doc.get('admin_level') or admin_level
            assigned_branch = normalize_admin_assigned_branch(u_doc.get('assigned_branch'))
            session['admin_level'] = admin_level
            session['assigned_branch'] = assigned_branch
    except Exception:
        pass

    if admin_level == 'faculty' and assigned_branch in SUPPORTED_BRANCHES:
        return {'active_branch': assigned_branch, 'assigned_branch': assigned_branch, 'locked_branch': True}

    req_branch = request.args.get('branch')
    if req_branch is not None:
        active_branch = normalize_admin_assigned_branch(req_branch)
        session['admin_view_branch'] = active_branch
    else:
        active_branch = normalize_admin_assigned_branch(session.get('admin_view_branch') or 'ALL')
    return {'active_branch': active_branch, 'assigned_branch': 'ALL', 'locked_branch': False}


def _check_form_branch_access(db, form):
    """Block branch-locked faculty coordinators from reading/mutating other branch's forms."""
    ctx = _get_form_admin_branch_ctx(db)
    if not ctx['locked_branch']:
        return True, ctx
    allowed = is_visible_to_branch(form, ctx['assigned_branch'])
    return allowed, ctx


def _dispatch_form_published_alerts(db, form_id, title, description, target_branches, audience_label, creator_name=''):
    """Trigger 5: Notify branch-matched students + all Staff (in-app & FCM) when a Dynamic Form goes live."""
    try:
        parsed_targets = parse_target_branches(target_branches)
        student_query = {'is_active': True}
        if set(parsed_targets) != set(SUPPORTED_BRANCHES):
            branch_filters = [student_branch_query(br) for br in parsed_targets]
            branch_filters = [bf for bf in branch_filters if bf]
            if len(branch_filters) == 1:
                student_query.update(branch_filters[0])
            elif len(branch_filters) > 1:
                student_query['$or'] = branch_filters

        students = list(db.students.find(student_query, {'user_id': 1, 'branch': 1}))
        now = datetime.datetime.now()
        snippet = (description or '').strip()
        snippet = (snippet[:110] + '...') if len(snippet) > 110 else (snippet or 'Complete the required placement form on your portal.')

        notes = []
        seen_uids = set()
        for st in students:
            uid = st.get('user_id')
            if not uid or str(uid) in seen_uids:
                continue
            seen_uids.add(str(uid))
            notes.append({
                'user_id': uid,
                'title': f"📋 New Form ({audience_label}): {title}",
                'message': snippet,
                'link': '/student/forms',
                'is_read': False,
                'created_at': now,
                'type': 'dynamic_form',
                'meta': {'form_id': str(form_id)},
            })

        staff_docs = list(db.users.find(
            {'role': 'admin', 'admin_level': {'$in': ['super_admin', 'admin', 'faculty']}, 'is_approved': {'$ne': False}},
            {'_id': 1}
        ))
        by_text = f" • Posted by {creator_name}" if creator_name else ""
        for su in staff_docs:
            uid = su.get('_id')
            if not uid or str(uid) in seen_uids:
                continue
            seen_uids.add(str(uid))
            notes.append({
                'user_id': uid,
                'title': f"📋 Form Active ({audience_label}): {title}",
                'message': f"Questionnaire released for {audience_label}{by_text}.",
                'link': '/admin/forms',
                'is_read': False,
                'created_at': now,
                'type': 'dynamic_form',
                'meta': {'form_id': str(form_id)},
            })

        if notes:
            db.notifications.insert_many(notes)

        send_fcm_by_audience(
            db=db,
            title=f"📋 New Form ({audience_label}): {title}",
            body=snippet,
            link='/student/forms',
            target_branches=parsed_targets,
            notify_students=True,
            notify_staff=True,
            notif_type='dynamic_form',
            tag=f"cbs-form-{form_id}",
            is_testing=bool(current_app.config.get('TESTING')),
            app_logger=current_app.logger,
        )
    except Exception as exc:
        try:
            current_app.logger.warning(f"Form alert dispatch error ({form_id}): {exc}")
        except Exception:
            pass


def _resolve_student_branch(db):
    """Return 'ALL' for GUEST demo account or canonical 'MBA'/'MCA' for students."""
    if session.get('is_guest'):
        return 'ALL'
    try:
        uid = ObjectId(session.get('user_id'))
        usr = db.users.find_one({'_id': uid}, {'is_guest': 1})
        if usr and usr.get('is_guest'):
            return 'ALL'
        st = db.students.find_one({'user_id': uid}, {'branch': 1, 'academic': 1, 'is_guest': 1})
        if st and st.get('is_guest'):
            return 'ALL'
        if st:
            acad = st.get('academic') if isinstance(st.get('academic'), dict) else {}
            pg = acad.get('pg') if isinstance(acad.get('pg'), dict) else {}
            return normalize_branch_code(st.get('branch'), pg_degree=pg.get('degree'), pg_branch=pg.get('branch'))
    except Exception:
        pass
    return ''

@dynamic_forms_bp.route('/admin/forms/upload-image', methods=['POST'])
def upload_form_image():
    """AJAX helper for uploading images directly in the form builder (header banner or question image)"""
    if session.get('role') not in ['admin', 'faculty']:
        return jsonify({'error': 'Unauthorized'}), 403
        
    file = request.files.get('image') or request.files.get('file')
    if not file or not file.filename:
        return jsonify({'error': 'No image file uploaded'}), 400
        
    try:
        fs = get_fs()
        file_id = fs.put(file, filename=file.filename, content_type=file.content_type)
        return jsonify({
            'success': True,
            'file_id': str(file_id),
            'filename': file.filename,
            'url': url_for('file_serving.view_file_inline', file_id=str(file_id))
        })
    except Exception as e:
        return jsonify({'error': str(e)}), 500

@dynamic_forms_bp.route('/admin/forms/create', methods=['GET', 'POST'])
def create_form():
    if session.get('role') not in ['admin', 'faculty']:
        return redirect(url_for('login'))

    db = get_db()
    branch_ctx = _get_form_admin_branch_ctx(db)

    if request.method == 'POST':
        title = request.form.get('title', '').strip() or 'Untitled Form'
        description = request.form.get('description', '').strip()
        header_image_id = request.form.get('header_image_id', '').strip()

        if branch_ctx['locked_branch']:
            target_branches = [branch_ctx['assigned_branch']]
        else:
            target_branches = parse_target_branches(request.form.getlist('target_branches'), fallback_branch='ALL')
        audience_label = format_branch_audience_label(target_branches)
        publish_mode = (request.form.get('publish_mode') or 'active').strip().lower()
        is_active = publish_mode != 'draft'

        # Check if header image uploaded directly via file input
        if 'header_image_file' in request.files:
            h_file = request.files['header_image_file']
            if h_file and h_file.filename:
                fs = get_fs()
                header_image_id = str(fs.put(h_file, filename=h_file.filename, content_type=h_file.content_type))

        fields_json = request.form.get('fields_data')
        try:
            fields = json.loads(fields_json) if fields_json else []
        except Exception:
            flash("Invalid form data structure", "error")
            return redirect(url_for('dynamic_forms.create_form'))

        creator_meta = build_creator_fields(db, session.get('user_id'), session)
        form_data = {
            'title': title,
            'description': description,
            'header_image_id': header_image_id if header_image_id else None,
            'fields': fields,
            'target_branches': target_branches,
            'audience_label': audience_label,
            'branch_explicit': True,
            **creator_meta,
            'created_at': datetime.datetime.utcnow(),
            'is_active': is_active
        }

        ins_res = db.forms.insert_one(form_data)

        if is_active:
            announcement = {
                'title': f"New Form ({audience_label}): {title}",
                'content': f"A new questionnaire '{title}' ({audience_label}) has been released. Please complete it at your earliest convenience.\n{description[:120]}...",
                **creator_meta,
                'created_at': datetime.datetime.utcnow(),
                'category': 'Placement',
                'status': 'published',
                'target_branches': target_branches,
                'target_all_students': (set(target_branches) == set(SUPPORTED_BRANCHES)),
                'is_public': True
            }
            db.announcements.insert_one(announcement)
            _dispatch_form_published_alerts(
                db=db,
                form_id=ins_res.inserted_id,
                title=title,
                description=description,
                target_branches=target_branches,
                audience_label=audience_label,
                creator_name=creator_meta.get('created_by_name') or creator_meta.get('created_by_email') or '',
            )

        state_word = f"published for {audience_label}" if is_active else f"saved as Draft ({audience_label})"
        flash(f"Form created and {state_word}!", "success")
        return redirect(url_for('dynamic_forms.manage_forms'))

    return render_template('admin/create_form.html', branch_ctx=branch_ctx, active_branch=branch_ctx['active_branch'])


@dynamic_forms_bp.route('/admin/forms')
def manage_forms():
    if session.get('role') not in ['admin', 'faculty']:
        return redirect(url_for('login'))

    db = get_db()
    branch_ctx = _get_form_admin_branch_ctx(db)
    active_branch = branch_ctx['active_branch']
    form_filter = target_branch_item_query(active_branch)
    forms = list(db.forms.find(form_filter).sort('created_at', -1))
    if session.get('admin_level') == 'super_admin':
        attach_creator_metadata(db, forms)
    for f in forms:
        f['target_branches'] = parse_target_branches(f.get('target_branches'))
        f['audience_label'] = format_branch_audience_label(f['target_branches'])
    return render_template('admin/manage_forms.html', forms=forms, branch_ctx=branch_ctx, active_branch=active_branch)


@dynamic_forms_bp.route('/admin/forms/toggle/<form_id>', methods=['POST'])
def toggle_form(form_id):
    if session.get('role') not in ['admin', 'faculty']:
        return redirect(url_for('login'))

    db = get_db()
    form = db.forms.find_one({'_id': ObjectId(form_id)})
    if form:
        allowed, _ = _check_form_branch_access(db, form)
        if not allowed:
            flash("Access Restricted: You can only manage forms assigned to your branch.", "error")
            return redirect(url_for('dynamic_forms.manage_forms'))
        new_status = not form.get('is_active', True)
        db.forms.update_one({'_id': ObjectId(form_id)}, {'$set': {'is_active': new_status}})
        if new_status:
            t_branches = parse_target_branches(form.get('target_branches'))
            _dispatch_form_published_alerts(
                db=db,
                form_id=form_id,
                title=form.get('title', 'Placement Form'),
                description=form.get('description', ''),
                target_branches=t_branches,
                audience_label=format_branch_audience_label(t_branches),
            )
        flash(f"Form {'activated' if new_status else 'deactivated'} successfully", "success")

    return redirect(url_for('dynamic_forms.manage_forms'))


@dynamic_forms_bp.route('/student/forms')
def list_student_forms():
    if 'user_id' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))

    db = get_db()
    student_branch = _resolve_student_branch(db)
    all_forms = list(db.forms.find().sort('created_at', -1))
    forms = []
    for f in all_forms:
        if is_visible_to_branch(f, student_branch):
            f['target_branches'] = parse_target_branches(f.get('target_branches'))
            f['audience_label'] = format_branch_audience_label(f['target_branches'])
            forms.append(f)

    # Check which ones the student has already submitted
    submitted_ids = [
        resp['form_id'] for resp in db.form_responses.find(
            {'student_id': session.get('user_id')},
            {'form_id': 1}
        )
    ]

    # Get student's submitted form responses for display
    my_responses = list(db.form_responses.find(
        {'student_id': session.get('user_id')}
    ).sort('submitted_at', -1))

    return render_template('student/forms_list.html', forms=forms, submitted_ids=submitted_ids, my_responses=my_responses, student_branch=student_branch)


@dynamic_forms_bp.route('/student/forms/<form_id>', methods=['GET', 'POST'])
def fill_form(form_id):
    if 'user_id' not in session or session.get('role') != 'student':
        return redirect(url_for('login'))

    db = get_db()
    form = db.forms.find_one({'_id': ObjectId(form_id)})

    if not form or not form.get('is_active'):
        flash("Form not found or inactive", "error")
        return redirect(url_for('dynamic_forms.list_student_forms'))

    student_branch = _resolve_student_branch(db)
    if not is_visible_to_branch(form, student_branch):
        flash("Access Restricted: This form is available only to targeted department(s).", "warning")
        return redirect(url_for('dynamic_forms.list_student_forms'))
        
    # Check if already submitted
    existing = db.form_responses.find_one({
        'form_id': ObjectId(form_id), 
        'student_id': session.get('user_id')
    })
    if existing:
        flash("You have already submitted this form.", "info")
        return redirect(url_for('dynamic_forms.list_student_forms'))

    if request.method == 'POST':
        answers = {}
        fs = get_fs()
        
        for field in form.get('fields', []):
            label = field.get('label')
            field_type = field.get('type')
            
            if field_type in ['file', 'image']:
                if label in request.files:
                    file = request.files[label]
                    if file and file.filename:
                        # Upload to GridFS
                        file_id = fs.put(file, filename=file.filename, content_type=file.content_type)
                        answers[label] = str(file_id) # Store ID reference
                    else:
                        answers[label] = ''
                else:
                    answers[label] = ''
            elif field_type == 'checkbox':
                checked_vals = request.form.getlist(label)
                answers[label] = ', '.join(checked_vals) if checked_vals else ''
            else:
                answers[label] = request.form.get(label, '')
                
        response_data = {
            'form_id': ObjectId(form_id),
            'student_id': session.get('user_id'),
            'student_name': session.get('name', 'Unknown'), # Cache name for easier export
            'answers': answers,
            'submitted_at': datetime.datetime.utcnow()
        }
        
        db.form_responses.insert_one(response_data)
        flash("Form submitted successfully!", "success")
        return redirect(url_for('dynamic_forms.list_student_forms'))
        
    return render_template('student/fill_form.html', form=form)

@dynamic_forms_bp.route('/admin/forms/<form_id>/export')
def export_form_responses(form_id):
    if session.get('role') not in ['admin', 'faculty']:
        return redirect(url_for('login'))

    db = get_db()
    form = db.forms.find_one({'_id': ObjectId(form_id)})
    if not form:
        abort(404)
    allowed, _ = _check_form_branch_access(db, form)
    if not allowed:
        flash("Access Restricted: You can only export responses for forms assigned to your branch.", "error")
        return redirect(url_for('dynamic_forms.manage_forms'))
        
    responses = list(db.form_responses.find({'form_id': ObjectId(form_id)}))
    
    # Generate CSV
    si = io.StringIO()
    cw = csv.writer(si)
    
    # Header: Student Name, Submission Date, [Field Labels...]
    field_labels = [f['label'] for f in form.get('fields', [])]
    header = ['Student Name', 'Submitted At'] + field_labels
    cw.writerow(header)
    
    for resp in responses:
        row = [
            resp.get('student_name', 'N/A'),
            resp.get('submitted_at', '').strftime('%Y-%m-%d %H:%M') if isinstance(resp.get('submitted_at'), datetime.datetime) else str(resp.get('submitted_at', ''))
        ]
        
        answers = resp.get('answers', {})
        for label in field_labels:
            val = answers.get(label, '')
            row.append(val)
            
        cw.writerow(row)
        
    output = si.getvalue()
    return Response(
        output,
        mimetype="text/csv",
        headers={"Content-disposition": f"attachment; filename={form['title']}_responses.csv"}
    )

@dynamic_forms_bp.route('/admin/forms/delete/<form_id>', methods=['POST'])
def delete_form(form_id):
    if session.get('role') not in ['admin', 'faculty']:
        return redirect(url_for('login'))

    db = get_db()
    form = db.forms.find_one({'_id': ObjectId(form_id)})
    if form:
        allowed, _ = _check_form_branch_access(db, form)
        if not allowed:
            flash("Access Restricted: You can only delete forms assigned to your branch.", "error")
            return redirect(url_for('dynamic_forms.manage_forms'))
    db.forms.delete_one({'_id': ObjectId(form_id)})
    db.form_responses.delete_many({'form_id': ObjectId(form_id)})

    flash("Form and all its responses deleted successfully.", "success")
    return redirect(url_for('dynamic_forms.manage_forms'))

@dynamic_forms_bp.route('/admin/forms/edit/<form_id>', methods=['GET', 'POST'])
def edit_form(form_id):
    if session.get('role') not in ['admin', 'faculty']:
        return redirect(url_for('login'))

    db = get_db()
    form = db.forms.find_one({'_id': ObjectId(form_id)})
    if not form:
        flash("Form not found", "error")
        return redirect(url_for('dynamic_forms.manage_forms'))

    allowed, branch_ctx = _check_form_branch_access(db, form)
    if not allowed:
        flash("Access Restricted: You can only edit forms assigned to your branch.", "error")
        return redirect(url_for('dynamic_forms.manage_forms'))

    form['target_branches'] = parse_target_branches(form.get('target_branches'))

    if request.method == 'POST':
        title = request.form.get('title', '').strip() or 'Untitled Form'
        description = request.form.get('description', '').strip()
        header_image_id = request.form.get('header_image_id', '').strip() or form.get('header_image_id')

        if branch_ctx['locked_branch']:
            target_branches = [branch_ctx['assigned_branch']]
        elif request.form.getlist('target_branches'):
            target_branches = parse_target_branches(request.form.getlist('target_branches'), fallback_branch='ALL')
        else:
            target_branches = form['target_branches']

        publish_mode = (request.form.get('publish_mode') or ('active' if form.get('is_active', True) else 'draft')).strip().lower()
        is_active = publish_mode != 'draft'

        if 'header_image_file' in request.files:
            h_file = request.files['header_image_file']
            if h_file and h_file.filename:
                fs = get_fs()
                header_image_id = str(fs.put(h_file, filename=h_file.filename, content_type=h_file.content_type))

        fields_json = request.form.get('fields_data')
        try:
            fields = json.loads(fields_json) if fields_json else []
        except Exception:
            flash("Invalid form data structure", "error")
            return redirect(url_for('dynamic_forms.edit_form', form_id=form_id))

        update_data = {
            'title': title,
            'description': description,
            'header_image_id': header_image_id if header_image_id else None,
            'fields': fields,
            'target_branches': target_branches,
            'audience_label': format_branch_audience_label(target_branches),
            'branch_explicit': True,
            'is_active': is_active,
            'updated_at': datetime.datetime.utcnow()
        }

        db.forms.update_one({'_id': ObjectId(form_id)}, {'$set': update_data})
        flash("Form updated successfully!", "success")
        return redirect(url_for('dynamic_forms.manage_forms'))

    return render_template('admin/edit_form.html', form=form, branch_ctx=branch_ctx, active_branch=branch_ctx['active_branch'])

@dynamic_forms_bp.route('/admin/forms/<form_id>/responses')
def view_form_responses(form_id):
    if session.get('role') not in ['admin', 'faculty']:
        return redirect(url_for('login'))

    db = get_db()
    form = db.forms.find_one({'_id': ObjectId(form_id)})
    if not form:
        flash("Form not found", "error")
        return redirect(url_for('dynamic_forms.manage_forms'))
    allowed, _ = _check_form_branch_access(db, form)
    if not allowed:
        flash("Access Restricted: You can only view responses for forms assigned to your branch.", "error")
        return redirect(url_for('dynamic_forms.manage_forms'))
        
    responses = list(db.form_responses.find({'form_id': ObjectId(form_id)}).sort('submitted_at', -1))
    
    # Enrichment: If student_name is Unknown, try to fetch it
    student_ids = [resp['student_id'] for resp in responses if str(resp.get('student_id'))]
    if student_ids:
        s_ids = []
        for sid in student_ids:
            try:
                s_ids.append(ObjectId(sid))
            except Exception:
                pass
                
        students = list(db.students.find({'user_id': {'$in': s_ids}}))
        student_map = {str(s['user_id']): s.get('name', 'Unknown') for s in students}
        
        users = list(db.users.find({'_id': {'$in': s_ids}}))
        user_map = {str(u['_id']): u.get('full_name', '') or u.get('name', '') for u in users}

        for resp in responses:
            if resp.get('student_name') == 'Unknown' or not resp.get('student_name'):
                sid = str(resp.get('student_id'))
                name = student_map.get(sid) or user_map.get(sid) or 'Unknown'
                resp['student_name'] = name
    
    return render_template('admin/form_responses.html', form=form, responses=responses)
