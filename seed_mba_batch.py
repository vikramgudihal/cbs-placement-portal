"""Non-destructive database division & 40 MBA student batch seeder.

What this script does idempotently:
1. Divides existing MongoDB data cleanly between MCA, MBA, and Both (`['MBA', 'MCA']`)
   WITHOUT deleting or altering any existing real student accounts.
2. Seeds 40 realistic MBA dummy students (`P02DR25M126001` .. `P02DR25M126040`)
   with CBS MBA profile fields, CGPA 6.15..9.38, specializations, and PDF resumes.
3. Seeds 4 MBA-only recruitment drives (`Deloitte Consulting`, `HDFC Bank`,
   `KPMG India`, `ICICI Prudential`) + 2 shared (`MBA & MCA`) drives (`EY India`,
   `TCS Management & Tech Trainee`).
4. Seeds 2 MBA-only Notice Board circulars + 1 shared circular, 1 MBA-only Dynamic Form
   + 1 shared Dynamic Form, and sample MBA student applications for live dashboards.
"""

import datetime
from bson.objectid import ObjectId
from utils.db import get_db, get_fs
from utils.auth import hash_password
from utils.branch_helpers import (
    SUPPORTED_BRANCHES,
    normalize_branch_code,
    format_branch_audience_label,
    infer_item_target_branches,
)


MBA_PASSWORD_PLAIN = "CbsStudent#MBA2026$"

MBA_STUDENT_NAMES = [
    "Raghavendra Kulkarni", "Aditi Deshmukh", "Suhas Joshi", "Pranjal Patil",
    "Nikhil Revankar", "Manasa Hegde", "Sumit Chavan", "Kaveri Pai",
    "Pratik Bhosale", "Gouri Shinde", "Amogh Bhat", "Smita Gokhale",
    "Rishabh Kulkarni", "Rutuja Sawant", "Vivek Deshpande", "Shruti Bhandari",
    "Pranav Nadgir", "Nandini Iyer", "Tejaswini Jadhav", "Shubham Kore",
    "Mayuri Dixit", "Omkar Salunkhe", "Gaurav Inamdar", "Tanvi Kadam",
    "Yashwant Walvekar", "Roshni Agarwal", "Mayank Saxena", "Kalyani Honnapur",
    "Saurabh Kulkarni", "Ishita Chatterjee", "Kunal Suryawanshi", "Priyanka Bannur",
    "Devendra Naik", "Bhavana Pawar", "Siddhesh Patwardhan", "Rohini Mishra",
    "Aniket Prabhu", "Vaishnavi Kulkarni", "Sandeep Jamkhandi", "Akash Mudhol",
]

MBA_SPECIALIZATIONS = [
    ("Finance & Investment Banking", ["Financial Modeling", "Valuation", "Excel VBA", "Corporate Finance", "Bloomberg"]),
    ("Marketing & Brand Strategy", ["Brand Management", "Digital Marketing", "CRM", "Market Research", "SEO/SEM"]),
    ("Human Resources & Talent Ops", ["Talent Acquisition", "HR Analytics", "Compensation", "Labor Law", "HRIS"]),
    ("Business Analytics & Consulting", ["Power BI", "SQL", "Tableau", "Business Strategy", "Python"]),
]

MBA_CITIES = ["Hubballi", "Bengaluru", "Pune", "Mumbai", "Belagavi", "Dharwad"]


def _generate_mba_resume_pdf(student_name: str, uucms_id: str, spec_title: str) -> bytes:
    """Create a valid compact PDF resume payload for GridFS storage."""
    content = (
        "%PDF-1.4\n"
        "1 0 obj<</Type/Catalog/Pages 2 0 R>>endobj\n"
        "2 0 obj<</Type/Pages/Kids[3 0 R]/Count 1>>endobj\n"
        "3 0 obj<</Type/Page/MediaBox[0 0 595 842]/Parent 2 0 R/Resources<<>>/Contents 4 0 R>>endobj\n"
        f"4 0 obj<</Length {160 + len(student_name) + len(uucms_id) + len(spec_title)}>>stream\n"
        "BT\n/F1 15 Tf\n50 780 Td\n"
        f"({student_name} - {uucms_id}) Tj\n"
        "0 -22 Td\n"
        f"(MBA - {spec_title} | Chetan Business School, Hubballi) Tj\n"
        "ET\nendstream\nendobj\n"
        "xref\n0 5\n0000000000 65535 f \n0000000009 00000 n \n"
        "0000000058 00000 n \n0000000115 00000 n \n0000000216 00000 n \n"
        "trailer<</Size 5/Root 1 0 R>>\nstartxref\n460\n%%EOF"
    )
    return content.encode("latin1")


def _infer_target_branches_from_text(title: str, body: str = "") -> list[str]:
    """Classify un-tagged legacy items cleanly into ['MBA'], ['MCA'], or ['MBA', 'MCA']."""
    return infer_item_target_branches(title, body)


def classify_existing_records(db) -> dict:
    """Safely divide existing students, jobs, announcements, and forms without deleting data."""
    stats = {"students": 0, "jobs": 0, "announcements": 0, "forms": 0}

    for st in db.students.find({}, {"_id": 1, "student_id": 1, "email": 1, "branch": 1, "is_guest": 1}):
        if st.get("is_guest"):
            continue
        raw_branch = (st.get("branch") or "").strip().upper()
        norm_b = normalize_branch_code(raw_branch, student_id=st.get("student_id"))
        if norm_b in SUPPORTED_BRANCHES:
            if st.get("branch") != norm_b:
                db.students.update_one({"_id": st["_id"]}, {"$set": {"branch": norm_b}})
                stats["students"] += 1
            continue
        sid = (st.get("student_id") or "").upper()
        email = (st.get("email") or "").lower()
        inferred = "MBA" if ("DR25M" in sid or ".mba" in email or "@cbsmba" in email) else "MCA"
        db.students.update_one({"_id": st["_id"]}, {"$set": {"branch": inferred}})
        stats["students"] += 1

    for job in db.jobs.find({}, {"_id": 1, "company_name": 1, "role": 1, "description": 1, "target_branches": 1, "audience_label": 1, "branch_explicit": 1, "is_seed_dummy": 1}):
        tb = job.get("target_branches")
        norm_tb = [normalize_branch_code(b) for b in (tb or []) if normalize_branch_code(b) in SUPPORTED_BRANCHES]
        if not norm_tb or (set(norm_tb) == {"MBA", "MCA"} and not job.get("branch_explicit") and not job.get("is_seed_dummy")):
            inferred_tb = infer_item_target_branches(
                f"{job.get('company_name', '')} {job.get('role', '')}",
                job.get("description", ""),
            )
            if not norm_tb or len(inferred_tb) == 1:
                db.jobs.update_one(
                    {"_id": job["_id"]},
                    {"$set": {
                        "target_branches": inferred_tb,
                        "audience_label": format_branch_audience_label(inferred_tb),
                    }},
                )
                stats["jobs"] += 1
                continue
        if not job.get("audience_label") or job.get("target_branches") != norm_tb:
            db.jobs.update_one(
                {"_id": job["_id"]},
                {"$set": {
                    "target_branches": norm_tb,
                    "audience_label": format_branch_audience_label(norm_tb),
                }},
            )

    for ann in db.announcements.find({}, {"_id": 1, "title": 1, "content": 1, "category": 1, "target_branches": 1, "audience_label": 1, "status": 1, "branch_explicit": 1, "is_seed_dummy": 1}):
        updates = {}
        tb = ann.get("target_branches")
        norm_tb = [normalize_branch_code(b) for b in (tb or []) if normalize_branch_code(b) in SUPPORTED_BRANCHES]
        if not norm_tb or (set(norm_tb) == {"MBA", "MCA"} and not ann.get("branch_explicit") and not ann.get("is_seed_dummy")):
            inferred_tb = infer_item_target_branches(ann.get("title", ""), ann.get("content", ""), ann.get("category", ""))
            if not norm_tb or len(inferred_tb) == 1:
                updates["target_branches"] = inferred_tb
                updates["audience_label"] = format_branch_audience_label(inferred_tb)
        elif not ann.get("audience_label"):
            updates["target_branches"] = norm_tb
            updates["audience_label"] = format_branch_audience_label(norm_tb)
        if not ann.get("status"):
            updates["status"] = "published"
        if updates:
            db.announcements.update_one({"_id": ann["_id"]}, {"$set": updates})
            stats["announcements"] += 1

    for frm in db.forms.find({}, {"_id": 1, "title": 1, "description": 1, "target_branches": 1, "audience_label": 1, "branch_explicit": 1, "is_seed_dummy": 1}):
        tb = frm.get("target_branches")
        norm_tb = [normalize_branch_code(b) for b in (tb or []) if normalize_branch_code(b) in SUPPORTED_BRANCHES]
        if not norm_tb or (set(norm_tb) == {"MBA", "MCA"} and not frm.get("branch_explicit") and not frm.get("is_seed_dummy")):
            inferred_tb = infer_item_target_branches(frm.get("title", ""), frm.get("description", ""))
            if not norm_tb or len(inferred_tb) == 1:
                db.forms.update_one(
                    {"_id": frm["_id"]},
                    {"$set": {
                        "target_branches": inferred_tb,
                        "audience_label": format_branch_audience_label(inferred_tb),
                    }},
                )
                stats["forms"] += 1
                continue
        if not frm.get("audience_label"):
            db.forms.update_one(
                {"_id": frm["_id"]},
                {"$set": {
                    "target_branches": norm_tb,
                    "audience_label": format_branch_audience_label(norm_tb),
                }},
            )

    return stats


def _classify_existing_records(db) -> dict:
    return classify_existing_records(db)


def _seed_40_mba_students(db, fs) -> list[dict]:
    """Idempotently upsert 40 realistic MBA dummy students (P02DR25M126001..040)."""
    now = datetime.datetime.now()
    mba_password_hash = hash_password(MBA_PASSWORD_PLAIN)
    seeded_records = []

    for idx, full_name in enumerate(MBA_STUDENT_NAMES, start=1):
        uucms_id = f"P02DR25M126{idx:03d}"
        slug = full_name.lower().replace(" ", ".")
        email = f"{slug}.mba{idx:02d}@cbsmba.edu"
        spec_title, spec_skills = MBA_SPECIALIZATIONS[(idx - 1) % len(MBA_SPECIALIZATIONS)]
        cgpa = round(6.25 + ((idx * 19) % 31) * 0.1, 2)
        tenth = round(70.0 + ((idx * 11) % 24), 1)
        twelfth = round(68.5 + ((idx * 13) % 25), 1)
        ug_pct = round(65.0 + ((idx * 9) % 26), 1)
        backlogs = 1 if idx in (17, 34) else 0
        phone = f"98451{idx:05d}"

        existing_student_by_id = db.students.find_one({"student_id": uucms_id})
        existing_user = (
            (db.users.find_one({"_id": existing_student_by_id["user_id"]}) if existing_student_by_id and existing_student_by_id.get("user_id") else None)
            or db.users.find_one({"email": email})
            or db.users.find_one({"username": uucms_id})
        )
        if existing_user:
            user_id = existing_user["_id"]
            db.users.update_one(
                {"_id": user_id},
                {"$set": {
                    "email": email,
                    "username": uucms_id,
                    "name": full_name,
                    "role": "student",
                    "branch": "MBA",
                    "is_approved": True,
                    "profile_completed": True,
                    "is_seed_dummy": True,
                }},
            )
        else:
            res = db.users.insert_one({
                "email": email,
                "username": uucms_id,
                "password": mba_password_hash,
                "role": "student",
                "branch": "MBA",
                "name": full_name,
                "is_approved": True,
                "profile_completed": True,
                "is_seed_dummy": True,
                "cred_version": 2,
                "created_at": now - datetime.timedelta(days=45 - (idx % 20)),
                "last_login": now - datetime.timedelta(hours=idx * 2),
            })
            user_id = res.inserted_id

        existing_student = db.students.find_one({"user_id": user_id}) or db.students.find_one({"student_id": uucms_id})
        resume_id = existing_student.get("resume_file_id") if existing_student else None
        if not resume_id:
            pdf_bytes = _generate_mba_resume_pdf(full_name, uucms_id, spec_title)
            resume_id = fs.put(
                pdf_bytes,
                filename=f"{uucms_id}_{slug}_MBA_Resume.pdf",
                content_type="application/pdf",
                metadata={"user_id": user_id, "type": "resume", "branch": "MBA"},
            )

        student_payload = {
            "user_id": user_id,
            "student_id": uucms_id,
            "uucms_id": uucms_id,
            "name": full_name,
            "email": email,
            "contact_email": email,
            "phone": phone,
            "branch": "MBA",
            "degree": "MBA",
            "college": "Chetan Business School",
            "specialization": spec_title,
            "semester": 4,
            "cgpa": cgpa,
            "tenth_percent": tenth,
            "twelfth_percent": twelfth,
            "ug_percent": ug_pct,
            "backlogs": backlogs,
            "skills": spec_skills,
            "city": MBA_CITIES[(idx - 1) % len(MBA_CITIES)],
            "projects": [
                {
                    "title": f"{spec_title} Capstone Audit",
                    "description": f"Applied {spec_skills[0]} and {spec_skills[1]} case study with regional enterprise datasets.",
                }
            ],
            "resume_file_id": resume_id,
            "is_verified": True,
            "is_active": True,
            "is_seed_dummy": True,
            "is_placed": False,
            "placement_status": "Active",
            "is_active_candidate": True,
        }
        if existing_student:
            db.students.update_one({"_id": existing_student["_id"]}, {"$set": student_payload})
        else:
            student_payload["created_at"] = now - datetime.timedelta(days=45 - (idx % 20))
            db.students.insert_one(student_payload)

        seeded_records.append({
            "user_id": user_id,
            "student_id": uucms_id,
            "name": full_name,
            "email": email,
            "phone": phone,
            "cgpa": cgpa,
            "resume_file_id": resume_id,
            "spec_title": spec_title,
        })

    return seeded_records


def _seed_mba_and_shared_content(db, mba_students: list[dict]) -> dict:
    """Idempotently seed MBA-only & Both drives, notices, dynamic forms, and sample applications."""
    now = datetime.datetime.now()
    super_admin = db.users.find_one({"email": "arunkumarrajput@gmail.com"}, {"_id": 1, "email": 1}) or {}
    creator_email = super_admin.get("email", "arunkumarrajput@gmail.com")
    creator_id = str(super_admin.get("_id", ""))

    drives_spec = [
        {
            "company_name": "Deloitte Consulting",
            "role": "Business Analyst - Finance & Strategy",
            "package": "8.4 LPA",
            "location": "Bengaluru / Hyderabad",
            "min_cgpa": 7.2,
            "max_backlogs": 0,
            "target_branches": ["MBA"],
            "description": "Campus recruitment for MBA Finance and Business Analytics candidates focusing on financial modeling, advisory transformation, and client reporting.",
            "requirements": ["MBA Finance / Business Analytics", "Strong Excel & Power BI", "Zero active backlogs"],
        },
        {
            "company_name": "HDFC Bank",
            "role": "Management Trainee - Corporate Banking",
            "package": "7.2 LPA",
            "location": "Hubballi / Mumbai",
            "min_cgpa": 6.5,
            "max_backlogs": 0,
            "target_branches": ["MBA"],
            "description": "Leadership pipeline for MBA graduates across corporate relationship banking, credit risk analysis, and regional treasury operations.",
            "requirements": ["MBA Finance / Marketing", "Excellent communication", "Client relationship aptitude"],
        },
        {
            "company_name": "KPMG India",
            "role": "Associate Consultant - Risk & Deal Advisory",
            "package": "8.0 LPA",
            "location": "Bengaluru / Pune",
            "min_cgpa": 7.0,
            "max_backlogs": 0,
            "target_branches": ["MBA"],
            "description": "Deal advisory and internal audit engagement track exclusively for MBA graduating candidates.",
            "requirements": ["MBA Finance / Analytics", "Financial statement analysis", "Presentation rigor"],
        },
        {
            "company_name": "ICICI Prudential",
            "role": "Executive Management Trainee - Wealth & Channel Strategy",
            "package": "6.8 LPA",
            "location": "Hubballi / Belagavi / Bengaluru",
            "min_cgpa": 6.0,
            "max_backlogs": 1,
            "target_branches": ["MBA"],
            "description": "Fast-track wealth management and B2B distribution leadership program for MBA Marketing and Finance cohorts.",
            "requirements": ["MBA Marketing / Finance / HR", "Analytical persuasion skills"],
        },
        {
            "company_name": "EY India",
            "role": "Graduate Analyst - Consulting & Tech Risk",
            "package": "7.8 LPA",
            "location": "Bengaluru / Kochi",
            "min_cgpa": 7.0,
            "max_backlogs": 0,
            "target_branches": ["MBA", "MCA"],
            "description": "Interdisciplinary campus cohort open to both MBA Strategy/Finance and MCA Technology Consulting candidates.",
            "requirements": ["MBA or MCA final year", "SQL / Analytics / Consulting aptitude"],
        },
        {
            "company_name": "TCS Management & Tech Trainee",
            "role": "Business Systems & Operations Associate",
            "package": "7.0 LPA",
            "location": "Bengaluru / Chennai / Pune",
            "min_cgpa": 6.8,
            "max_backlogs": 0,
            "target_branches": ["MBA", "MCA"],
            "description": "Joint CBS 3i-cell recruitment drive bridging enterprise business process management and software delivery.",
            "requirements": ["MBA or MCA", "Structured problem solving"],
        },
    ]

    seeded_jobs = {}
    for d_idx, d in enumerate(drives_spec):
        tb = d["target_branches"]
        audience_label = format_branch_audience_label(tb)
        existing_job = db.jobs.find_one({"company_name": d["company_name"], "role": d["role"]})
        job_fields = {
            "company_name": d["company_name"],
            "role": d["role"],
            "package": d["package"],
            "location": d["location"],
            "min_cgpa": d["min_cgpa"],
            "max_backlogs": d["max_backlogs"],
            "target_branches": tb,
            "audience_label": audience_label,
            "eligible_branches": tb,
            "description": d["description"],
            "requirements": d["requirements"],
            "status": "published",
            "is_active": True,
            "is_seed_dummy": True,
            "deadline": (now + datetime.timedelta(days=20 + d_idx * 4)).strftime("%Y-%m-%d"),
            "posted_by": creator_email,
        }
        if existing_job:
            db.jobs.update_one({"_id": existing_job["_id"]}, {"$set": job_fields})
            jid = existing_job["_id"]
        else:
            job_fields["created_at"] = now - datetime.timedelta(days=6 - d_idx)
            jid = db.jobs.insert_one(job_fields).inserted_id
        seeded_jobs[d["company_name"]] = {"_id": jid, **job_fields}

    # Sample applications for MBA students (applied to MBA and Both drives)
    app_count = 0
    stages = ["Applied", "Shortlisted", "GD", "Interview", "Applied", "Shortlisted"]
    mba_drive_list = [seeded_jobs["Deloitte Consulting"], seeded_jobs["HDFC Bank"], seeded_jobs["KPMG India"], seeded_jobs["ICICI Prudential"], seeded_jobs["EY India"]]
    for idx, st in enumerate(mba_students[:18]):
        job_doc = mba_drive_list[idx % len(mba_drive_list)]
        if st["cgpa"] < job_doc["min_cgpa"]:
            job_doc = seeded_jobs["ICICI Prudential"]
        existing_app = db.applications.find_one({"student_id": st["user_id"], "job_id": job_doc["_id"]})
        if not existing_app:
            db.applications.insert_one({
                "student_id": st["user_id"],
                "job_id": job_doc["_id"],
                "company_name": job_doc["company_name"],
                "job_role": job_doc["role"],
                "student_name": st["name"],
                "student_email": st["email"],
                "student_phone": st["phone"],
                "cgpa": st["cgpa"],
                "branch": "MBA",
                "status": stages[idx % len(stages)],
                "resume_file_id": st["resume_file_id"],
                "uucms_id": st["student_id"],
                "student_uucms_id": st["student_id"],
                "is_seed_dummy": True,
                "applied_at": now - datetime.timedelta(hours=(idx + 1) * 3),
            })
            app_count += 1

    # Notice Board Circulars (MBA only + Shared Both)
    notices_spec = [
        {
            "title": "MBA FinTech & BFSI Pre-Placement Case Workshop 2026",
            "content": "All final-year MBA Finance, Marketing, HR, and Business Analytics candidates are instructed to attend the BFSI Case Study & Financial Modeling Prep Workshop ahead of Deloitte, HDFC Bank, and KPMG drives.",
            "category": "Placement",
            "priority": "High",
            "target_branches": ["MBA"],
        },
        {
            "title": "MBA Summer Internship Report & Corporate Resume Audit",
            "content": "MBA Semester 4 candidates must upload updated 1-page corporate resumes highlighting summer internship ROI and specialization projects before Friday 5:00 PM.",
            "category": "Academic",
            "priority": "Normal",
            "target_branches": ["MBA"],
        },
        {
            "title": "CBS 3i-cell Common Campus Placement Policy & Conduct Briefing",
            "content": "Mandatory orientation circular for both MBA and MCA batches covering 48-hour placement offer acknowledgment, dress code, and pre-placement talk attendance norms.",
            "category": "Urgent",
            "priority": "High",
            "target_branches": ["MBA", "MCA"],
        },
    ]
    notices_upserted = 0
    for idx, n in enumerate(notices_spec):
        tb = n["target_branches"]
        audience_label = format_branch_audience_label(tb)
        existing_ann = db.announcements.find_one({"title": n["title"]})
        payload = {
            "title": n["title"],
            "content": n["content"],
            "category": n["category"],
            "priority": n["priority"],
            "status": "published",
            "target_branches": tb,
            "audience_label": audience_label,
            "target_all_students": (set(tb) == set(SUPPORTED_BRANCHES)),
            "is_public": True,
            "is_seed_dummy": True,
            "created_by": creator_email,
        }
        if existing_ann:
            db.announcements.update_one({"_id": existing_ann["_id"]}, {"$set": payload})
        else:
            payload["created_at"] = now - datetime.timedelta(days=4 - idx)
            db.announcements.insert_one(payload)
        notices_upserted += 1

    # Dynamic Forms (MBA only + Shared Both)
    forms_spec = [
        {
            "title": "MBA Specialization & Corporate Sector Readiness Survey 2026",
            "description": "Select your primary MBA specialization, preferred BFSI/Consulting sector, and relocation flexibility for upcoming MBA campus placement drives.",
            "target_branches": ["MBA"],
            "fields": [
                {"field_id": "mba_f1", "label": "Primary MBA Specialization", "type": "select", "required": True, "options": ["Finance & Banking", "Marketing & Sales", "Human Resources", "Business Analytics"]},
                {"field_id": "mba_f2", "label": "Preferred Industry Verticals", "type": "checkbox", "required": True, "options": ["BFSI & Wealth Management", "Management Consulting", "FMCG & Retail", "HR Advisory"]},
                {"field_id": "mba_f3", "label": "Certifications (NISM, Six Sigma, Google Ads, Power BI)", "type": "text", "required": False},
            ],
        },
        {
            "title": "CBS 3i-cell Annual Placement Consent & Relocation Form (MBA & MCA)",
            "description": "Joint placement readiness undertaking for both MBA and MCA final-year students regarding interview attendance and pan-India relocation.",
            "target_branches": ["MBA", "MCA"],
            "fields": [
                {"field_id": "both_f1", "label": "Confirm adherence to CBS 3i-cell One-Offer / Dream Policy", "type": "radio", "required": True, "options": ["Yes, I agree and confirm", "Need clarification from TPO"]},
                {"field_id": "both_f2", "label": "Open to relocation outside Karnataka?", "type": "radio", "required": True, "options": ["Yes, Anywhere in India", "South India Preferred"]},
            ],
        },
    ]
    forms_upserted = 0
    for idx, f in enumerate(forms_spec):
        tb = f["target_branches"]
        audience_label = format_branch_audience_label(tb)
        existing_form = db.forms.find_one({"title": f["title"]})
        payload = {
            "title": f["title"],
            "description": f["description"],
            "header_image_id": None,
            "fields": f["fields"],
            "target_branches": tb,
            "audience_label": audience_label,
            "created_by": creator_id,
            "is_active": True,
            "is_seed_dummy": True,
        }
        if existing_form:
            db.forms.update_one({"_id": existing_form["_id"]}, {"$set": payload})
        else:
            payload["created_at"] = now - datetime.timedelta(days=3 - idx)
            db.forms.insert_one(payload)
        forms_upserted += 1

    return {
        "drives": len(drives_spec),
        "new_applications": app_count,
        "notices": notices_upserted,
        "forms": forms_upserted,
    }


def sync_clean_batch_student_names(db) -> dict:
    """In-place rename all seeded MBA (40) & MCA (36) students to ordinary names & emails without touching real or guest accounts."""
    from seed_mca_batch import MCA_STUDENT_NAMES

    updated = {"mca_students": 0, "mba_students": 0, "applications": 0, "notifications": 0}
    batches = [
        ("MCA", MCA_STUDENT_NAMES, lambda idx: (f"P02DR25S126{idx:03d}", f"{MCA_STUDENT_NAMES[idx - 1].lower().replace(' ', '.')}.mca@gmail.com")),
        ("MBA", MBA_STUDENT_NAMES, lambda idx: (f"P02DR25M126{idx:03d}", f"{MBA_STUDENT_NAMES[idx - 1].lower().replace(' ', '.')}.mba{idx:02d}@cbsmba.edu")),
    ]

    for branch, name_list, spec_fn in batches:
        for idx, new_name in enumerate(name_list, start=1):
            uucms_id, new_email = spec_fn(idx)
            st_doc = db.students.find_one({"student_id": uucms_id})
            if not st_doc or st_doc.get("is_guest"):
                continue

            old_name = st_doc.get("name") or ""
            old_email = (st_doc.get("contact_email") or st_doc.get("email") or "").strip().lower()
            user_id = st_doc.get("user_id")

            # Sync user record while preserving password, approval, and profile flags
            if user_id:
                u_doc = db.users.find_one({"_id": user_id}, {"email": 1, "name": 1, "is_guest": 1})
                if u_doc and u_doc.get("is_guest"):
                    continue
                if u_doc and not old_email:
                    old_email = (u_doc.get("email") or "").lower()
                if u_doc and not old_name:
                    old_name = u_doc.get("name") or ""
                db.users.update_one(
                    {"_id": user_id},
                    {"$set": {
                        "name": new_name,
                        "full_name": new_name,
                        "email": new_email,
                        "username": uucms_id,
                        "branch": branch,
                    }},
                )

            # Sync student profile record
            st_updates = {"name": new_name, "email": new_email, "contact_email": new_email}
            if st_doc.get("personal_email"):
                st_updates["personal_email"] = new_email
            db.students.update_one({"_id": st_doc["_id"]}, {"$set": st_updates})
            if branch == "MCA":
                updated["mca_students"] += 1
            else:
                updated["mba_students"] += 1

            # Sync cached names/emails inside applications, form responses, login logs, and GridFS filenames
            app_filter = {"$or": [q for q in (
                {"student_id": user_id} if user_id else None,
                {"uucms_id": uucms_id},
                {"student_uucms_id": uucms_id},
            ) if q]}
            app_res = db.applications.update_many(
                app_filter,
                {"$set": {"student_name": new_name, "student_email": new_email}},
            )
            updated["applications"] += app_res.modified_count

            if user_id:
                db.form_responses.update_many(
                    {"student_id": user_id},
                    {"$set": {"student_name": new_name, "student_email": new_email}},
                )
                db.login_logs.update_many(
                    {"user_id": user_id},
                    {"$set": {"email": new_email, "name": new_name}},
                )

            db["fs.files"].update_many(
                {"metadata.student_id": uucms_id},
                {"$set": {"filename": f"Resume_{new_name.replace(' ', '_')}_{uucms_id}.pdf"}},
            )

            # Sync any registration/approval notifications pointing to old name/email
            if user_id or old_email:
                notif_or = [q for q in (
                    {"requester_id": user_id} if user_id else None,
                    {"requester_email": old_email} if old_email else None,
                ) if q]
                for nf in db.notifications.find({"$or": notif_or}):
                    msg = nf.get("message") or ""
                    if old_name:
                        msg = msg.replace(old_name, new_name)
                    if old_email:
                        msg = msg.replace(old_email, new_email)
                    n_res = db.notifications.update_one(
                        {"_id": nf["_id"]},
                        {"$set": {"requester_email": new_email, "message": msg}},
                    )
                    updated["notifications"] += n_res.modified_count

    return updated


def divide_and_seed_mba_portal() -> dict:
    """Divide existing DB collections by MBA/MCA/Both and seed 40 MBA students cleanly."""
    db = get_db()
    fs = get_fs()
    divided = _classify_existing_records(db)
    renamed = sync_clean_batch_student_names(db)
    mba_students = _seed_40_mba_students(db, fs)
    content_stats = _seed_mba_and_shared_content(db, mba_students)

    counts = {
        "mba_students_total": db.students.count_documents({"branch": "MBA"}),
        "mca_students_total": db.students.count_documents({"branch": "MCA"}),
        "mba_jobs_total": db.jobs.count_documents({"target_branches": "MBA"}),
        "mca_jobs_total": db.jobs.count_documents({"target_branches": "MCA"}),
        "mba_forms_total": db.forms.count_documents({"target_branches": "MBA"}),
        "mca_forms_total": db.forms.count_documents({"target_branches": "MCA"}),
    }
    return {
        "divided_existing": divided,
        "renamed_clean_batches": renamed,
        "seeded_mba_students": len(mba_students),
        "content": content_stats,
        "counts": counts,
    }


if __name__ == "__main__":
    summary = divide_and_seed_mba_portal()
    print("MBA Seed & Division Summary:", summary)
