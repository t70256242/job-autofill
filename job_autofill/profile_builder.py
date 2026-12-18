"""Draft a profile.yaml from the CV (and cover letter) in your documents folder."""
from __future__ import annotations

import copy
import datetime as _dt
import os
from pathlib import Path

import yaml

from .documents import discover, extract_text, quick_facts
from .llm import AnswerEngine, NoLLMEngine

# Everything the agent understands, blank. Legal / diversity / money answers are deliberately left
# for you – they're never guessed from a CV.
BLANK_PROFILE: dict = {
    "personal": {"first_name": None, "middle_name": None, "last_name": None, "preferred_name": None,
                 "pronouns": None, "email": None, "phone": None, "phone_country_code": None,
                 "address": {"line1": None, "line2": None, "city": None, "region": None, "postcode": None,
                             "country": None},
                 "linkedin": None, "github": None, "website": None},
    "summary": None,
    "work": {"current_title": None, "current_company": None, "years_experience": None,
             "notice_period": None, "earliest_start_date": None, "salary_expectation": None,
             "current_salary": None, "willing_to_relocate": None, "willing_to_travel": None,
             "remote_preference": None},
    "experience": [],
    "education": [],
    "skills": [],
    "languages": [],
    "certifications": [],
    "eligibility": {"authorized_to_work": None, "requires_sponsorship": None, "nationality": None,
                    "over_18": True, "driving_licence": None, "criminal_convictions": None,
                    "security_clearance": None},
    "eeo": {"gender": "Prefer not to say", "ethnicity": "Prefer not to say", "disability": "Prefer not to say",
            "veteran": "Prefer not to say", "sexual_orientation": "Prefer not to say"},
    "consents": {"accept_terms": True, "accept_privacy": True, "certify_information_accurate": True,
                 "marketing": False},
    "preferences": {"how_did_you_hear": None},
    "documents_dir": "documents",
    "documents": {},
    "answers": [],
}

_s = {"type": ["string", "null"]}
_arr = {"type": "array", "items": {"type": "string"}}
PROFILE_SCHEMA = {
    "type": "object",
    "properties": {
        "personal": {"type": "object", "properties": {
            "first_name": _s, "middle_name": _s, "last_name": _s, "email": _s, "phone": _s,
            "address": {"type": "object", "properties": {"line1": _s, "city": _s, "region": _s,
                                                         "postcode": _s, "country": _s}},
            "linkedin": _s, "github": _s, "website": _s}},
        "summary": _s,
        "work": {"type": "object", "properties": {"current_title": _s, "current_company": _s,
                                                  "years_experience": {"type": ["number", "null"]}}},
        "experience": {"type": "array", "items": {"type": "object", "properties": {
            "title": _s, "company": _s, "location": _s, "start": _s, "end": _s, "highlights": _arr}}},
        "education": {"type": "array", "items": {"type": "object", "properties": {
            "institution": _s, "degree": _s, "field": _s, "grade": _s, "graduation_year": _s}}},
        "skills": _arr, "languages": _arr, "certifications": _arr,
    },
    "required": ["personal", "summary", "work", "experience", "education", "skills"],
}

SYSTEM = """You turn a CV into structured data for a job-application assistant.
Copy facts exactly as the CV states them. Use null (or an empty list) for anything the CV doesn't say.
Never guess: no invented dates, grades, addresses or skills.
- dates as YYYY-MM (or YYYY if only the year is given); end = "present" for a current job
- experience: most recent first, 1-4 short highlights each, taken from the CV's bullet points
- years_experience: total years of professional experience, computed from the dates (today's date is given)
- summary: 2-3 sentences in the first person, built only from the CV (and cover letter if given)
- languages: spoken languages with level if stated, e.g. "Spanish (conversational)"; programming languages go in skills"""


def _merge(base: dict, extra: dict) -> dict:
    """Fill base with non-empty values from extra (extra wins over None/empty only)."""
    for k, v in (extra or {}).items():
        if k not in base:
            continue
        if isinstance(base[k], dict) and isinstance(v, dict):
            _merge(base[k], v)
        elif v not in (None, "", [], {}) and base[k] in (None, "", [], {}):
            base[k] = v
    return base


async def draft_profile(documents_dir: str | Path = "documents", engine: AnswerEngine | None = None,
                        profile_dir: str | Path = ".") -> tuple[dict, list[str]]:
    """Return (profile dict, notes for the user)."""
    engine = engine or NoLLMEngine()
    profile_dir = Path(profile_dir).resolve()
    docs_dir = Path(documents_dir)
    docs_dir = docs_dir if docs_dir.is_absolute() else profile_dir / docs_dir
    found = discover(docs_dir)
    notes: list[str] = []
    data = copy.deepcopy(BLANK_PROFILE)
    data["documents_dir"] = os.path.relpath(docs_dir, profile_dir)
    data["documents"] = {k: os.path.relpath(p, profile_dir) for k, p in found.items()}

    if "cv" not in found:
        notes.append(f"No CV found in {docs_dir}. Name it e.g. Your_Name_CV.pdf (PDF, DOCX or TXT).")
        return data, notes
    cv_text = extract_text(found["cv"])
    letter = ""
    if "cover_letter" in found:
        try:
            letter = extract_text(found["cover_letter"])
        except Exception as e:
            notes.append(f"Couldn't read the cover letter: {e}")

    if hasattr(engine, "set_profile"):
        # a hosted model gets the CV with the contact details found by pattern-matching blanked out
        from .profile import Profile
        engine.set_profile(Profile.from_dict({"personal": quick_facts(cv_text)}))
    if not isinstance(engine, NoLLMEngine):
        prompt = (f"Today's date: {_dt.date.today().isoformat()}\n\n## CV\n{cv_text[:20000]}"
                  + (f"\n\n## Cover letter\n{letter[:5000]}" if letter else ""))
        try:
            parsed = await engine.complete_json(SYSTEM, prompt, PROFILE_SCHEMA)
            _merge(data, parsed)
        except Exception as e:
            notes.append(f"The model couldn't parse the CV ({e}); only contact details were filled.")

    # degrees and jobs: the deterministic parser's reading wins over the model's – it copies the CV
    # exactly and can't invent dates (it leaves out what it can't read)
    from .cvfacts import parse_cv
    cvf = parse_cv(cv_text)
    if cvf.education:
        data["education"] = [{k: v for k, v in {
            "institution": e.institution, "degree": e.degree, "field": e.field,
            "start": _ymd(e.start_month, e.start_year), "end": "present" if e.current and not e.end_year
            else _ymd(e.end_month, e.end_year)}.items() if v} for e in cvf.degrees()]
    if cvf.jobs:
        by_key = {(str(x.get("title", "")).lower(), str(x.get("company", "")).lower()): x
                  for x in data.get("experience") or [] if isinstance(x, dict)}
        jobs = []
        for j in sorted(cvf.jobs, key=lambda j: (j.current, j.start), reverse=True):
            old = by_key.get((j.title.lower(), j.company.lower()), {})
            jobs.append({"title": j.title, "company": j.company, "start": j.start,
                         "end": "present" if j.current else j.end, "highlights": old.get("highlights", [])})
        data["experience"] = jobs
        cur = cvf.current_job()
        data["work"]["current_title"] = cur.title if cur else None
        data["work"]["current_company"] = cur.company if cur else None
    facts = quick_facts(cv_text)
    _merge(data["personal"], {k: v for k, v in facts.items()})
    if data["personal"].get("phone") and not data["personal"].get("phone_country_code"):
        ph = str(data["personal"]["phone"])
        if ph.startswith("+"):
            data["personal"]["phone_country_code"] = "+" + ph[1:].split()[0][:3].rstrip("(")
    if data["personal"].get("first_name") and not data["personal"].get("preferred_name"):
        data["personal"]["preferred_name"] = data["personal"]["first_name"]
    country = (data["personal"].get("address") or {}).get("country")
    if country and data["eligibility"]["authorized_to_work"] is None:
        notes.append(f"Set eligibility.authorized_to_work (e.g. {{{country}: true}}) – it's never guessed.")
    return data, notes


def _ymd(month: str, year: str) -> str:
    from .cvfacts import MONTHS
    if not year:
        return ""
    return f"{year}-{MONTHS.index(month.lower()) + 1:02d}" if month else year


HEADER = """# Drafted from your CV by `python -m job_autofill init-profile` on {date}.
# CHECK EVERYTHING before using it, then fill in what a CV can't tell me:
#   - eligibility: right to work (true/false or per country), sponsorship, nationality, driving licence
#   - work: notice_period, earliest_start_date, salary_expectation, relocation / remote preference
#   - eeo: diversity answers (currently "Prefer not to say")
#   - personal.address if your CV leaves it out
# Documents are picked up from {docs}/ automatically; paths below just pin specific files.
"""


def write_profile(data: dict, out: str | Path, force: bool = False) -> Path:
    out = Path(out)
    if out.exists() and not force:
        out = out.with_name(out.stem + ".draft" + out.suffix)
    text = HEADER.format(date=_dt.date.today().isoformat(), docs=data.get("documents_dir", "documents"))
    text += yaml.safe_dump(data, sort_keys=False, allow_unicode=True, width=110)
    out.write_text(text, encoding="utf-8")
    return out
