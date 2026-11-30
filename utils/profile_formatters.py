"""Helpers for normalizing corrupted/nested student skills and structuring projects text."""
import ast
import json
import re


_OUTER_JUNK_RE = re.compile(r"^[\s\[\]\"'\\]+|[\s\[\]\"'\\]+$")
_ESCAPED_QUOTES_RE = re.compile(r"\\+['\"]|['\"]\\+")
_PROJECT_SPLIT_RE = re.compile(r"(?:\r?\n)+|(?=(?:\bProject\s*\d+\s*[:\.\-]|\b\d{1,2}\.\s+[A-Z]))")
_PROJECT_PREFIX_RE = re.compile(r"^(?:Project\s*\d+\s*[:\.\-]\s*|\d{1,2}\.\s+)", re.IGNORECASE)
_TECH_STACK_SPLIT_RE = re.compile(
    r"\s*(?:\|\s*)?(?:Tech\s*Stack|Technologies\s*Used|Technologies|Tools|Stack)\s*[:\-]\s*",
    re.IGNORECASE,
)


def _try_parse_sequence(text):
    """Attempt to decode a Python-repr or JSON list/string safely."""
    stripped = text.strip()
    if not stripped:
        return None
    for parser in (json.loads, ast.literal_eval):
        try:
            parsed = parser(stripped)
            if isinstance(parsed, (list, tuple, set, str)):
                return parsed
        except Exception:
            continue
    return None


def _clean_single_token(token):
    """Strip escaped quotes and outer list punctuation without mangling C++ / C# / Node.js."""
    s = str(token or "").strip()
    if not s:
        return ""
    for _ in range(4):
        parsed = _try_parse_sequence(s)
        if isinstance(parsed, str):
            s = parsed.strip()
        else:
            break
    s = s.replace("\\'", "").replace('\\"', "")
    s = _OUTER_JUNK_RE.sub("", s).strip()
    s = _ESCAPED_QUOTES_RE.sub("", s).strip()
    s = _OUTER_JUNK_RE.sub("", s).strip()
    return s


def _flatten_raw_skills(item, out, depth=0):
    """Recursively flatten lists and decode nested/corrupted list-repr strings."""
    if depth > 6 or item is None:
        return

    if isinstance(item, (list, tuple, set)):
        items = list(item)
        # Check if fragments came from .split(',') on a serialized Python/JSON list
        if len(items) > 1 and all(isinstance(x, str) for x in items):
            joined = ", ".join(x.strip() for x in items if x and x.strip())
            if joined.lstrip().startswith(("[", "'", '"')):
                parsed = _try_parse_sequence(joined)
                if isinstance(parsed, (list, tuple, set, str)) and parsed != items:
                    _flatten_raw_skills(parsed, out, depth + 1)
                    return
        for sub in items:
            _flatten_raw_skills(sub, out, depth + 1)
        return

    text = str(item).strip()
    if not text:
        return

    if (text.startswith("[") and text.endswith("]")) or (
        len(text) >= 2 and text[0] in ("'", '"') and text[-1] == text[0]
    ):
        parsed = _try_parse_sequence(text)
        if parsed is not None and parsed != text:
            _flatten_raw_skills(parsed, out, depth + 1)
            return

    # Fallback: strip brackets if text looks like a broken repr (e.g. '["[\'Python\'..."')
    if any(ch in text for ch in ("['", '["', "\\'", '\\"')):
        cleaned_text = text.replace("\\'", "'").replace('\\"', '"')
        # Re-attempt list decode after unescaping slashes
        parsed = _try_parse_sequence(cleaned_text)
        if isinstance(parsed, (list, tuple, set)) and parsed != text:
            _flatten_raw_skills(parsed, out, depth + 1)
            return

    for part in re.split(r"[,;\n]+", text):
        cleaned = _clean_single_token(part)
        if cleaned:
            out.append(cleaned)


def normalize_skills(raw_skills):
    """Return a deduplicated, clean list of technical skill names."""
    extracted = []
    _flatten_raw_skills(raw_skills, extracted)
    seen = set()
    clean_list = []
    for skill in extracted:
        norm_key = skill.casefold()
        if norm_key and norm_key not in seen:
            seen.add(norm_key)
            clean_list.append(skill)
    return clean_list


def skills_to_csv_string(raw_skills):
    """Format normalized skills cleanly for form inputs and CSV exports."""
    return ", ".join(normalize_skills(raw_skills))


def parse_projects(raw_projects):
    """Parse student project text into structured dicts for neat UI cards."""
    if not raw_projects:
        return []

    if isinstance(raw_projects, (list, tuple, set)):
        chunks = [str(p).strip() for p in raw_projects if str(p).strip()]
    else:
        text = str(raw_projects).strip()
        if not text:
            return []
        parsed = _try_parse_sequence(text)
        if isinstance(parsed, (list, tuple, set)):
            chunks = [str(p).strip() for p in parsed if str(p).strip()]
        else:
            chunks = [c.strip() for c in _PROJECT_SPLIT_RE.split(text) if c and c.strip()]

    projects = []
    for idx, chunk in enumerate(chunks, start=1):
        body = _PROJECT_PREFIX_RE.sub("", chunk).strip()
        tech_stack = []
        summary = ""
        title = body

        stack_parts = _TECH_STACK_SPLIT_RE.split(body, maxsplit=1)
        if len(stack_parts) == 2:
            title = stack_parts[0].strip(" |-:\t")
            stack_raw = stack_parts[1].strip()
            # If summary follows tech stack on a separator line/period
            if " | " in stack_raw:
                stack_seg, summary = stack_raw.split(" | ", 1)
                summary = summary.strip()
            else:
                stack_seg = stack_raw
            tech_stack = [t.strip(" .") for t in re.split(r"[,;]+", stack_seg) if t.strip(" .")]
        elif " | " in body:
            parts = [p.strip() for p in body.split(" | ") if p.strip()]
            title = parts[0]
            summary = " · ".join(parts[1:])

        projects.append({
            "index": idx,
            "title": title,
            "tech_stack": tech_stack,
            "summary": summary,
        })
    return projects
