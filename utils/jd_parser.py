"""Company Job Description (.docx / .pdf) Extractor for 1-Click Job Form Autofill."""
import datetime
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from PyPDF2 import PdfReader

MAX_JD_FILE_SIZE = 6 * 1024 * 1024  # 6 MB ceiling

_KNOWN_LOCATIONS = [
    "Bengaluru", "Bangalore", "Hyderabad", "Pune", "Mumbai", "Chennai",
    "Hubballi", "Hubli", "Dharwad", "Belagavi", "Belgaum", "Mysuru", "Mysore",
    "Gurugram", "Gurgaon", "Noida", "Delhi", "Kolkata", "Ahmedabad",
    "Kochi", "Pan India", "Remote", "Hybrid", "Work From Home",
]

_MONTHS_DATE_PATTERNS = [
    (r"\b(\d{4})-(\d{1,2})-(\d{1,2})\b", "%Y-%m-%d"),
    (r"\b(\d{1,2})[/-](\d{1,2})[/-](\d{4})\b", "%d-%m-%Y"),
    (r"\b(\d{1,2}\s+(?:Jan|Feb|Mar|Apr|May|Jun|Jul|Aug|Sep|Oct|Nov|Dec)[a-z]*\s+\d{4})\b", "%d %b %Y"),
]


def _extract_text_from_docx_bytes(raw_bytes):
    """Extract ordered paragraphs and table key-value rows from a .docx binary safely."""
    lines = []
    with zipfile.ZipFile(io.BytesIO(raw_bytes)) as zf:
        if "word/document.xml" not in zf.namelist():
            raise ValueError("Invalid Word (.docx) document structure.")
        xml_data = zf.read("word/document.xml")

    root = ET.fromstring(xml_data)
    ns = {"w": "http://schemas.openxmlformats.org/wordprocessingml/2006/main"}
    body = root.find("w:body", ns)
    if body is None:
        return ""

    for child in body:
        tag = child.tag.rsplit("}", 1)[-1]
        if tag == "p":
            txt = "".join(t.text or "" for t in child.findall(".//w:t", ns)).strip()
            if txt:
                lines.append(txt)
        elif tag == "tbl":
            for row in child.findall(".//w:tr", ns):
                cells = []
                for tc in row.findall("./w:tc", ns):
                    cell_parts = []
                    for p in tc.findall(".//w:p", ns):
                        ptxt = "".join(t.text or "" for t in p.findall(".//w:t", ns)).strip()
                        if ptxt:
                            cell_parts.append(ptxt)
                    cell_val = " / ".join(cell_parts).strip()
                    if cell_val:
                        cells.append(cell_val)
                if len(cells) >= 2:
                    lines.append(f"{cells[0]}: {' | '.join(cells[1:])}")
                elif len(cells) == 1:
                    lines.append(cells[0])

    return "\n".join(lines)


def _extract_text_from_pdf_bytes(raw_bytes):
    """Extract clean lines from a .pdf Job Description."""
    reader = PdfReader(io.BytesIO(raw_bytes))
    chunks = []
    for page in reader.pages[:12]:
        txt = page.extract_text() or ""
        if txt.strip():
            chunks.append(txt)
    return "\n".join(chunks)


def _first_labeled_value(lines, labels):
    """Find first line starting with any given label followed by ':' or '-'."""
    label_group = "|".join(re.escape(lbl) for lbl in labels)
    pat = re.compile(rf"^(?:{label_group})\s*[:\-–]\s*(.+)$", re.IGNORECASE)
    for idx, line in enumerate(lines):
        m = pat.match(line.strip())
        if m:
            val = m.group(1).strip(" :-–|\t")
            if val:
                return val
            if idx + 1 < len(lines) and len(lines[idx + 1].strip()) <= 80:
                return lines[idx + 1].strip()
    return ""


def _parse_iso_date(raw_text):
    """Convert common JD date formats cleanly to YYYY-MM-DD."""
    if not raw_text:
        return ""
    clean = re.sub(r"(\d+)(?:st|nd|rd|th)\b", r"\1", raw_text, flags=re.IGNORECASE)
    clean = clean.replace(",", " ")
    for pat, _ in _MONTHS_DATE_PATTERNS:
        m = re.search(pat, clean, re.IGNORECASE)
        if not m:
            continue
        matched = m.group(0)
        norm = matched.replace("/", "-")
        for fmt in ("%Y-%m-%d", "%d-%m-%Y", "%d %b %Y", "%d %B %Y"):
            try:
                return datetime.datetime.strptime(norm, fmt).strftime("%Y-%m-%d")
            except ValueError:
                continue
    return ""


def parse_company_jd_bytes(raw_bytes, filename):
    """
    Parse structured recruitment fields from a company JD (.docx or .pdf).
    Returns dict with company, role, package, location, employment_type,
    min_cgpa, drive_date, expires_at, target_branches, and description.
    """
    if not raw_bytes:
        raise ValueError("Uploaded JD file is empty.")
    if len(raw_bytes) > MAX_JD_FILE_SIZE:
        raise ValueError("JD file exceeds maximum 6 MB limit.")

    fname = (filename or "").lower()
    if fname.endswith(".docx"):
        if not raw_bytes.startswith(b"PK"):
            raise ValueError("Invalid Word (.docx) file signature.")
        text = _extract_text_from_docx_bytes(raw_bytes)
    elif fname.endswith(".pdf"):
        if not raw_bytes.startswith(b"%PDF-"):
            raise ValueError("Invalid PDF file signature.")
        text = _extract_text_from_pdf_bytes(raw_bytes)
    else:
        raise ValueError("Unsupported file format. Please upload a Word (.docx) or PDF (.pdf) Job Description.")

    lines = [re.sub(r"\s+", " ", ln).strip() for ln in text.splitlines() if ln.strip()]
    if not lines:
        raise ValueError("Could not extract readable text from the uploaded JD file.")

    joined = "\n".join(lines)

    company = _first_labeled_value(lines, [
        "Company Name", "Organization", "Organisation", "Employer", "Recruiter", "Company", "Client Name"
    ])
    if not company:
        for ln in lines[:5]:
            if 2 <= len(ln) <= 60 and not re.search(r"job description|campus drive|curriculum|eligibility", ln, re.I):
                company = ln.split("|")[0].strip()
                break

    role = _first_labeled_value(lines, [
        "Job Title", "Role Title", "Job Role", "Position", "Designation", "Role", "Profile", "Opening For"
    ])
    if not role:
        role_m = re.search(
            r"\b(?:Software\s+(?:Engineer|Developer)|Full\s+Stack\s+Developer|Data\s+Analyst|"
            r"Business\s+Analyst|Management\s+Trainee|Financial\s+Analyst|HR\s+(?:Executive|Generalist)|"
            r"Marketing\s+Executive|Cloud\s+Support\s+Associate|Graduate\s+Engineer\s+Trainee|Associate\s+Consultant)\b",
            joined,
            re.IGNORECASE,
        )
        if role_m:
            role = role_m.group(0).strip()

    package = _first_labeled_value(lines, [
        "CTC", "Package", "Annual CTC", "Salary", "Compensation", "Remuneration", "Stipend", "Pay Package"
    ])
    if not package:
        pkg_m = re.search(
            r"(?:(?:₹|INR|Rs\.?)\s*[\d,.]+(?:\s*[-–to]+\s*[\d,.]+)?\s*(?:LPA|Lakhs?|PA|/month|pm)\b|"
            r"\b\d+(?:\.\d+)?(?:\s*[-–to]+\s*\d+(?:\.\d+)?)?\s*LPA\b)",
            joined,
            re.IGNORECASE,
        )
        if pkg_m:
            package = pkg_m.group(0).strip()

    location = _first_labeled_value(lines, [
        "Work Location", "Job Location", "Location", "Posting Location", "Base Location", "City"
    ])
    if not location:
        found_locs = [loc for loc in _KNOWN_LOCATIONS if re.search(rf"\b{re.escape(loc)}\b", joined, re.IGNORECASE)]
        if found_locs:
            location = ", ".join(dict.fromkeys(found_locs[:3]))

    emp_raw = _first_labeled_value(lines, ["Employment Type", "Job Type", "Engagement Type", "Work Type"]) or joined
    employment_type = "Full-time"
    if re.search(r"\binternship\b|\bintern\b", emp_raw, re.IGNORECASE) and not re.search(r"full[-\s]?time", emp_raw, re.IGNORECASE):
        employment_type = "Internship"
    elif re.search(r"\bcontract\b|\bfreelance\b", emp_raw, re.IGNORECASE):
        employment_type = "Contract"

    min_cgpa = ""
    cgpa_labeled = _first_labeled_value(lines, [
        "Min CGPA", "Minimum CGPA", "CGPA", "Academic Criteria", "Eligibility", "Cut-off", "Cutoff"
    ])
    cgpa_src = cgpa_labeled or joined
    cgpa_m = re.search(r"(\d(?:\.\d{1,2})?)\s*(?:/\s*10)?\s*CGPA|\bCGPA\s*(?:of|>=|:|-)?\s*(\d(?:\.\d{1,2})?)", cgpa_src, re.IGNORECASE)
    if cgpa_m:
        min_cgpa = cgpa_m.group(1) or cgpa_m.group(2)
    elif cgpa_labeled:
        direct_m = re.search(r"(?:>=|>|above|min(?:imum)?\s*)?\b(\d(?:\.\d{1,2})?)\b", cgpa_labeled, re.IGNORECASE)
        if direct_m and "%" not in cgpa_labeled:
            try:
                val = float(direct_m.group(1))
                if 0 < val <= 10:
                    min_cgpa = direct_m.group(1)
            except ValueError:
                pass
    if not min_cgpa:
        pct_m = re.search(r"(\d{2}(?:\.\d+)?)\s*%", cgpa_src)
        if pct_m:
            try:
                pct_val = float(pct_m.group(1))
                if 40 <= pct_val <= 100:
                    min_cgpa = str(round(pct_val / 10.0, 1))
            except ValueError:
                pass

    elig_text = _first_labeled_value(lines, [
        "Eligible Branches", "Eligible Courses", "Streams", "Education", "Qualification", "Degree", "Target Batch", "Eligibility"
    ]) or joined
    has_mba = bool(re.search(r"\bMBA\b|Master\s+of\s+Business|Finance|Marketing|HR\b", elig_text, re.IGNORECASE))
    has_mca = bool(re.search(r"\bMCA\b|Master\s+of\s+Computer|Computer\s+Applications?", elig_text, re.IGNORECASE))
    if has_mba and not has_mca:
        target_branches = ["MBA"]
    elif has_mca and not has_mba:
        target_branches = ["MCA"]
    else:
        target_branches = ["MBA", "MCA"]

    drive_date = _parse_iso_date(_first_labeled_value(lines, ["Drive Date", "Interview Date", "Campus Date", "Date of Drive"]))
    expires_at = _parse_iso_date(_first_labeled_value(lines, ["Last Date", "Deadline", "Expiry Date", "Apply Before", "Closing Date"]))

    description = "\n".join(lines)[:3200]

    return {
        "company": company[:120],
        "role": role[:140],
        "package": package[:80],
        "location": location[:120],
        "employment_type": employment_type,
        "min_cgpa": min_cgpa,
        "drive_date": drive_date,
        "expires_at": expires_at,
        "target_branches": target_branches,
        "description": description,
    }
