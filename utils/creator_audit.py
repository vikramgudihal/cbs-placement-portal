"""Creator metadata helpers for Super Admin accountability views."""

from bson.objectid import ObjectId


_ROLE_LABELS = {
    'super_admin': 'Super Admin',
    'admin': 'Admin',
    'faculty': 'Faculty',
}


def build_creator_fields(db, user_id_val, session_obj=None):
    """Build normalized creator name, email, id, and role fields from verified DB/session."""
    sess = session_obj or {}
    email = (sess.get('email') or '').strip()
    name = (sess.get('name') or sess.get('full_name') or '').strip()
    author_role = (sess.get('admin_level') or sess.get('role') or '').strip()

    uid_oid = None
    if user_id_val:
        try:
            uid_oid = user_id_val if isinstance(user_id_val, ObjectId) else ObjectId(str(user_id_val))
        except Exception:
            uid_oid = None

    if uid_oid is not None and db is not None:
        try:
            user_doc = db.users.find_one(
                {'_id': uid_oid},
                {'name': 1, 'full_name': 1, 'email': 1, 'admin_level': 1, 'role': 1}
            )
            if user_doc:
                email = (user_doc.get('email') or email).strip()
                name = (user_doc.get('full_name') or user_doc.get('name') or name).strip()
                author_role = (user_doc.get('admin_level') or user_doc.get('role') or author_role).strip()
        except Exception:
            pass

    if not name and email:
        name = email.split('@', 1)[0].replace('.', ' ').replace('_', ' ').title()

    return {
        'created_by': email or (str(uid_oid) if uid_oid else ''),
        'created_by_email': email,
        'created_by_name': name or 'Placement Office',
        'created_by_id': uid_oid,
        'author_role': author_role,
    }


def attach_creator_metadata(db, items):
    """Attach creator_name, creator_email, and creator_role_label in one batch query."""
    if not items:
        return items

    oid_set = set()
    email_set = set()
    for it in items:
        cid = it.get('created_by_id')
        if cid:
            try:
                oid_set.add(cid if isinstance(cid, ObjectId) else ObjectId(str(cid)))
            except Exception:
                pass
        c_raw = it.get('created_by')
        if c_raw and isinstance(c_raw, str):
            c_clean = c_raw.strip()
            if '@' in c_clean:
                email_set.add(c_clean.lower())
            else:
                try:
                    oid_set.add(ObjectId(c_clean))
                except Exception:
                    pass
        c_em = it.get('created_by_email')
        if c_em and '@' in str(c_em):
            email_set.add(str(c_em).strip().lower())

    by_id = {}
    by_email = {}
    if db is not None and (oid_set or email_set):
        try:
            or_clauses = []
            if oid_set:
                or_clauses.append({'_id': {'$in': list(oid_set)}})
            if email_set:
                or_clauses.append({'email': {'$in': list(email_set)}})
            query = {'$or': or_clauses} if len(or_clauses) > 1 else or_clauses[0]
            for u in db.users.find(query, {'name': 1, 'full_name': 1, 'email': 1, 'admin_level': 1, 'role': 1}):
                by_id[str(u['_id'])] = u
                if u.get('email'):
                    by_email[u['email'].strip().lower()] = u
        except Exception:
            pass

    for it in items:
        user_doc = None
        if it.get('created_by_id'):
            user_doc = by_id.get(str(it.get('created_by_id')))
        if not user_doc and it.get('created_by'):
            raw_c = str(it.get('created_by')).strip()
            user_doc = by_email.get(raw_c.lower()) if '@' in raw_c else by_id.get(raw_c)
        if not user_doc and it.get('created_by_email'):
            user_doc = by_email.get(str(it.get('created_by_email')).strip().lower())

        raw_email = (
            (user_doc.get('email') if user_doc else None)
            or it.get('created_by_email')
            or (it.get('created_by') if '@' in str(it.get('created_by') or '') else '')
            or ''
        ).strip()

        raw_name = (
            (user_doc.get('full_name') or user_doc.get('name') if user_doc else None)
            or it.get('created_by_name')
            or ''
        ).strip()
        if not raw_name and raw_email:
            raw_name = raw_email.split('@', 1)[0].replace('.', ' ').replace('_', ' ').title()
        if not raw_name:
            raw_name = 'Placement Office'

        raw_role = (
            (user_doc.get('admin_level') or user_doc.get('role') if user_doc else None)
            or it.get('author_role')
            or ''
        ).strip().lower()
        role_label = _ROLE_LABELS.get(raw_role, 'Staff' if raw_email else 'Portal System')

        it['creator_name'] = raw_name
        it['creator_email'] = raw_email or 'No email recorded'
        it['creator_role_label'] = role_label

    return items
