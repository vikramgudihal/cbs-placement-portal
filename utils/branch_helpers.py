"""Branch normalization, audience visibility, and coordinator scoping helpers (MBA & MCA)."""
import re

SUPPORTED_BRANCHES = ("MBA", "MCA")

_MBA_PATTERN = re.compile(
    r"\b(m\.?b\.?a|master\s+of\s+business|finance|marketing|human\s*resources?|hr\b|b\.?com|bba|commerce|business\s+admin)\b",
    re.IGNORECASE,
)
_MCA_PATTERN = re.compile(
    r"\b(m\.?c\.?a|master\s+of\s+computer|computer\s+applications?|computer\s+science|bca|cse|it\b|software|information\s+technology)\b",
    re.IGNORECASE,
)


def normalize_branch_code(raw_branch=None, pg_degree=None, pg_branch=None, is_guest=False, student_id=None):
    """Map user/student program strings cleanly to 'MBA', 'MCA', 'ALL', or ''."""
    sid = str(student_id or "").strip().upper()
    if is_guest:
        raw_upper = str(raw_branch or "").strip().upper()
        if raw_upper == "MBA" or sid == "GUESTMBA":
            return "MBA"
        if raw_upper == "MCA" or sid == "GUESTMCA":
            return "MCA"
        return "ALL"
    for val in (raw_branch, pg_degree, pg_branch):
        txt = str(val or "").strip()
        if not txt:
            continue
        upper = txt.upper()
        if upper in ("ALL", "BOTH", "MCA / MBA", "MBA / MCA", "MBA & MCA", "MCA & MBA"):
            return "ALL"
        has_mba = bool(_MBA_PATTERN.search(txt)) or upper == "MBA"
        has_mca = bool(_MCA_PATTERN.search(txt)) or upper == "MCA"
        if has_mba and has_mca:
            return "ALL"
        if has_mca:
            return "MCA"
        if has_mba:
            return "MBA"
    sid = str(student_id or "").strip().upper()
    if sid:
        if "DR25M" in sid or sid.startswith("MBA"):
            return "MBA"
        if "DR25S" in sid or sid.startswith("MCA"):
            return "MCA"
    return ""


def infer_item_target_branches(title="", body="", category=""):
    """Classify un-tagged legacy items cleanly into ['MBA'], ['MCA'], or ['MBA', 'MCA']."""
    title_low = str(title or "").lower()
    body_low = str(body or "").lower()
    blob = f"{title_low} {body_low} {str(category or '').lower()}"

    explicit_mba = bool(re.search(r"\b(m\.?b\.?a|management\s+trainee|corporate\s+banking|deal\s+advisory|wealth|bfsi|fintech)\b", blob))
    explicit_mca = bool(re.search(r"\b(m\.?c\.?a|it\s+intern|it\s+team|software|developer|engineer|sde|cloud|devops|database|network|cyber|python|java|coding|hackathon|github|power\s+programmer|digital\s+innovator|technology\s+consulting|erp)\b", blob))

    if ("both" in title_low and ("mba" in blob or "mca" in blob)) or ("mba" in blob and "mca" in blob):
        return ["MBA", "MCA"]
    if any(k in blob for k in ("both (mba & mca)", "all students", "common campus placement", "placement policy & conduct", "annual placement consent")):
        return ["MBA", "MCA"]
    if explicit_mca and not ("mba" in title_low):
        return ["MCA"]
    if explicit_mba and not explicit_mca:
        return ["MBA"]
    if re.search(r"\b(marketing|brand\s+management|human\s*resources?|sales|finance)\b", title_low):
        return ["MBA"]
    return ["MCA"]


def normalize_admin_assigned_branch(raw_branch):
    """Normalize faculty/admin branch assignment to 'MBA', 'MCA', or 'ALL'."""
    val = str(raw_branch or "").strip().upper()
    if val in ("MBA", "MCA"):
        return val
    return "ALL"


def parse_target_branches(raw_values=None, fallback_branch="ALL"):
    """Parse target_branches form input into normalized ['MBA'], ['MCA'], or ['MBA', 'MCA']."""
    if isinstance(raw_values, str):
        items = [x.strip() for x in raw_values.split(",") if x.strip()]
    else:
        items = [str(x or "").strip() for x in (raw_values or []) if str(x or "").strip()]

    upper_items = {x.upper() for x in items}
    if "ALL" in upper_items or "BOTH" in upper_items or ("MBA" in upper_items and "MCA" in upper_items):
        return ["MBA", "MCA"]

    selected = [b for b in SUPPORTED_BRANCHES if b in upper_items]
    if selected:
        return selected

    fb = normalize_admin_assigned_branch(fallback_branch)
    if fb in SUPPORTED_BRANCHES:
        return [fb]
    return ["MBA", "MCA"]


def is_visible_to_branch(doc, viewer_branch):
    """Check whether a Job, Notice Board, or Form item is visible to a student/viewer branch."""
    if not doc:
        return False
    norm_viewer = normalize_branch_code(viewer_branch) or str(viewer_branch or "").strip().upper()
    if norm_viewer in ("", "ALL"):
        return True

    raw_targets = doc.get("target_branches")
    if not raw_targets:
        inferred = infer_item_target_branches(
            f"{doc.get('company_name', '')} {doc.get('role', '')} {doc.get('title', '')}",
            f"{doc.get('description', '')} {doc.get('content', '')}",
            doc.get("category", ""),
        )
        return norm_viewer in inferred

    targets = {str(b or "").strip().upper() for b in raw_targets if str(b or "").strip()}
    if not targets:
        return norm_viewer in infer_item_target_branches(
            f"{doc.get('company_name', '')} {doc.get('role', '')} {doc.get('title', '')}",
            f"{doc.get('description', '')} {doc.get('content', '')}",
            doc.get("category", ""),
        )
    if "ALL" in targets:
        return True
    return norm_viewer in targets


def format_branch_audience_label(target_branches):
    """Human-friendly short audience badge text for Jobs and Notice Board cards."""
    parsed = parse_target_branches(target_branches)
    if set(parsed) == {"MBA", "MCA"}:
        return "Both (MBA & MCA)"
    return f"{parsed[0]} Only" if parsed else "Both (MBA & MCA)"


def student_branch_query(branch_filter):
    """Build a MongoDB filter matching MBA or MCA students (including legacy free-text profiles)."""
    norm = normalize_admin_assigned_branch(branch_filter)
    if norm == "MBA":
        regex = r"(?:m\.?b\.?a|finance|marketing|human\s*resource|\bhr\b|commerce|b\.?com|bba)"
        return {
            "$or": [
                {"branch": {"$regex": regex, "$options": "i"}},
                {"academic.pg.degree": {"$regex": r"^MBA$", "$options": "i"}},
                {"academic.pg.branch": {"$regex": regex, "$options": "i"}},
            ]
        }
    if norm == "MCA":
        regex = r"(?:m\.?c\.?a|computer\s+application|computer\s+science|bca|software)"
        return {
            "$or": [
                {"branch": {"$regex": regex, "$options": "i"}},
                {"academic.pg.degree": {"$regex": r"^MCA$", "$options": "i"}},
                {"academic.pg.branch": {"$regex": regex, "$options": "i"}},
            ]
        }
    return {}


def target_branch_item_query(branch_filter):
    """Build MongoDB filter for Jobs or Notices belonging to MBA or MCA."""
    norm = normalize_admin_assigned_branch(branch_filter)
    if norm not in SUPPORTED_BRANCHES:
        return {}
    return {
        "$or": [
            {"target_branches": norm},
            {"target_branches": "ALL"},
            {"target_branches": {"$exists": False}},
            {"target_branches": []},
        ]
    }
