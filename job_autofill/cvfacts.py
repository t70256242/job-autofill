"""Structured facts from a CV: degrees and jobs with their dates.

Why this exists: application forms ask for School / Degree / End date year / Current employer as
separate fields. Small local models often fail to find these in a long CV, and the answer is
mechanical anyway – so we parse it once, deterministically, and answer those fields without the model.

Parsing is heuristic and deliberately conservative: a fact we can't read with confidence is left
out (the field then goes to the model or to you) rather than guessed.
"""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from functools import lru_cache
from typing import Any

MONTHS = ["january", "february", "march", "april", "may", "june", "july", "august", "september",
          "october", "november", "december"]
_MON = r"(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*\.?"
_DATE = rf"(?:19|20)\d\d-(?:0?[1-9]|1[0-2])(?!\d)|(?:{_MON}\s+)?(?:19|20)\d\d|(?:0?[1-9]|1[0-2])[/.](?:19|20)\d\d"
_PRESENT = r"present|current|now|ongoing|to date|today|expected\s+(?:{m}\s+)?(?:19|20)\d\d".format(m=_MON)
RANGE_RE = re.compile(rf"(?P<start>{_DATE})\s*(?:[–—-]|to|until)\s*(?P<end>{_DATE}|{_PRESENT})", re.I)
SINGLE_YEAR_RE = re.compile(rf"(?:expected|graduat\w*|class of)?\s*(?P<end>{_DATE})", re.I)

HEADER_RE = re.compile(
    r"^\s*(?P<h>(?:work |professional |employment |relevant )?(?:experience|employment(?: history)?|work history|"
    r"career history)|education(?: (?:and|&) (?:training|qualifications))?|academic (?:background|qualifications)|"
    r"qualifications|skills|technical skills|key skills|projects|certifications?|summary|profile|"
    r"personal statement|languages|interests|awards|publications|references|volunteering)\s*:?\s*$", re.I)

# degree words → level. Order matters: more specific first.
LEVELS = [
    ("phd", r"\b(ph\.?\s?d|d\.?phil|doctor(?:ate)? of philosophy)\b"),
    ("md", r"\b(m\.?d\.?|doctor of medicine|mbbs|mb\s?chb)\b"),
    ("jd", r"\b(j\.?d\.?|juris doctor)\b"),
    ("mba", r"\bm\.?b\.?a\b|master of business administration"),
    ("master", r"\b(m\.?sc|m\.?s\.?|m\.?a\.?|m\.?eng|m\.?res|m\.?phil|m\.?ed|ll\.?m|m\.?b\.?a|mst|master'?s?|"
               r"postgraduate|pg\s?dip)\b"),
    ("bachelor", r"\b(b\.?sc|b\.?s\.?|b\.?a\.?|b\.?eng|b\.?tech|b\.?ed|ll\.?b|bachelor'?s?|undergraduate|"
                 r"hons|honours)\b"),
    ("associate", r"\b(associate'?s? degree|a\.?a\.?s?|foundation degree|hnd|hnc)\b"),
    ("high_school", r"\b(a[- ]levels?|gcses?|high school|secondary school|baccalaureate|ib diploma|"
                    r"waec|ssce|leaving cert)"),
    ("diploma", r"\b(diploma|certificate|certification)\b"),
]
# what application forms call each level, best first (used as fallbacks when matching options)
LEVEL_OPTIONS = {
    "phd": ["Doctor of Philosophy (Ph.D.)", "Doctorate", "PhD", "Doctoral degree"],
    "md": ["Doctor of Medicine (M.D.)", "MD", "Doctorate"],
    "jd": ["Juris Doctor (J.D.)", "JD"],
    "mba": ["Master of Business Administration (M.B.A.)", "MBA", "Master's Degree", "Masters", "Postgraduate"],
    "master": ["Master's Degree", "Master of Science", "Masters", "Master's", "Postgraduate degree",
               "Postgraduate"],
    "bachelor": ["Bachelor's Degree", "Bachelor of Science", "Bachelors", "Bachelor's", "Undergraduate degree",
                 "Undergraduate"],
    "associate": ["Associate's Degree", "Associate degree", "Foundation degree"],
    "high_school": ["High School", "Secondary school", "A-Levels"],
    "diploma": ["Diploma", "Certificate", "Other"],
}
INSTITUTION_RE = re.compile(r"\b(universit\w*|college|institute|school|academy|polytechnic|conservatoire|"
                            r"ecole|école|hochschule|universidad|universidade|università)\b", re.I)
COMPANY_HINT_RE = re.compile(r"\b(ltd|limited|inc|llc|plc|gmbh|corp|corporation|company|co\.|group|solutions|"
                             r"consult\w*|technologies|systems|labs?|agency|bank|partners|services|clients?|"
                             r"freelance|self-employed)\b", re.I)
SEP_RE = re.compile(r"\s+[·|•–—]\s+|\s+-\s+|\s+at\s+|\s*,\s+(?=[A-Z])")


@dataclass
class Education:
    degree: str = ""            # "MSc Computer Science"
    level: str = ""             # master / bachelor / phd ...
    field: str = ""             # "Computer Science"
    institution: str = ""       # "University of Hertfordshire"
    start_year: str = ""
    start_month: str = ""       # "September" ('' when the CV only has years)
    end_year: str = ""
    end_month: str = ""
    current: bool = False
    raw: str = ""

    def level_options(self) -> list[str]:
        return LEVEL_OPTIONS.get(self.level, [])

    def describe(self) -> str:
        when = "–".join(x for x in (self.start_year, self.end_year) if x)
        return f"{self.degree or self.level} at {self.institution}" + (f" ({when})" if when else "")


@dataclass
class Job:
    title: str = ""
    company: str = ""
    start: str = ""             # YYYY-MM or YYYY
    end: str = ""               # YYYY-MM / YYYY, '' = present
    current: bool = False
    raw: str = ""


@dataclass
class CVFacts:
    education: list[Education] = field(default_factory=list)
    jobs: list[Job] = field(default_factory=list)
    sections: dict[str, str] = field(default_factory=dict)

    # most recent first
    def degrees(self) -> list[Education]:
        return sorted(self.education, key=lambda e: (e.current, e.end_year or "0", _rank(e.level)), reverse=True)

    def latest_job(self) -> Job | None:
        js = sorted(self.jobs, key=lambda j: (j.current, j.end or "9999" if j.current else j.end, j.start),
                    reverse=True)
        return js[0] if js else None

    def current_job(self) -> Job | None:
        j = self.latest_job()
        return j if j and j.current else None

    def summary_lines(self) -> list[str]:
        out = [f"Education: {e.describe()}" for e in self.degrees()]
        for j in sorted(self.jobs, key=lambda j: j.start, reverse=True):
            out.append(f"Job: {j.title} at {j.company} ({j.start} – {'present' if j.current else j.end})")
        return out


def _rank(level: str) -> int:
    order = ["high_school", "diploma", "associate", "bachelor", "master", "mba", "jd", "md", "phd"]
    return order.index(level) if level in order else 0


# ------------------------------------------------------------------ dates
def _month_year(s: str) -> tuple[str, str]:
    """'Apr 2021' → ('April', '2021'); '2021' → ('', '2021'); '04/2021' → ('April', '2021')."""
    s = s.strip().lower()
    m = re.match(r"((?:19|20)\d\d)-(\d{1,2})\b", s)          # 2024-09
    if m and 1 <= int(m.group(2)) <= 12:
        return MONTHS[int(m.group(2)) - 1].capitalize(), m.group(1)
    m = re.match(r"(\d{1,2})[/.](\d{4})", s)
    if m:
        return MONTHS[int(m.group(1)) - 1].capitalize(), m.group(2)
    y = re.search(r"(19|20)\d\d", s)
    year = y.group(0) if y else ""
    mon = ""
    mm = re.match(r"([a-z]{3})", s)
    if mm:
        for full in MONTHS:
            if full.startswith(mm.group(1)):
                mon = full.capitalize()
                break
    return mon, year


def _ym(s: str) -> str:
    mon, year = _month_year(s)
    if not year:
        return ""
    return f"{year}-{MONTHS.index(mon.lower()) + 1:02d}" if mon else year


def _is_present(s: str) -> bool:
    return bool(re.match(r"present|current|now|ongoing|to date|today", s.strip(), re.I))


# ------------------------------------------------------------------ parsing
def _sections(text: str) -> dict[str, list[str]]:
    secs: dict[str, list[str]] = {"_top": []}
    cur = "_top"
    for line in text.splitlines():
        m = HEADER_RE.match(line)
        if m and len(line.strip()) < 45:
            h = m.group("h").lower()
            cur = ("education" if re.search(r"educat|academic|qualif", h) else
                   "experience" if re.search(r"experien|employ|work|career", h) else h)
            secs.setdefault(cur, [])
            continue
        if line.strip():
            secs[cur].append(line.strip())
    return secs


def _clean(s: str) -> str:
    s = re.sub(r"\(\s*\)", "", s)              # "University of X ()" – empty location in some templates
    s = re.sub(r"\s+", " ", s)
    return s.strip(" .,;:·|–—-()")


def _level(text: str) -> str:
    for lvl, rx in LEVELS:
        if re.search(rx, text, re.I):
            return lvl
    return ""


def parse_education_text(text: str) -> Education | None:
    """One education entry from a line (or a few joined lines).

    'MSc Computer Science · University of Hertfordshire (). 2025 – 2026'
    'University of Leeds — BA (Hons) History, 2016-2019'
    """
    raw = " ".join(text.split())
    rng = RANGE_RE.search(raw)
    start = end = ""
    current = False
    if rng:
        start, end = rng.group("start"), rng.group("end")
        body = raw[:rng.start()] + " " + raw[rng.end():]
    else:
        ys = list(re.finditer(rf"\b(?:{_MON}\s+)?(?:19|20)\d\d\b", raw, re.I))
        if ys:
            end = ys[-1].group(0)
            body = raw[:ys[-1].start()] + " " + raw[ys[-1].end():]
        else:
            body = raw
    body = re.sub(r"\b(expected|graduat\w*|class of)\b", " ", body, flags=re.I)
    parts = [_clean(p) for p in SEP_RE.split(body) if _clean(p)]
    insts = [p for p in parts if INSTITUTION_RE.search(p)]
    inst = next((p for p in insts if not _level(p)), insts[0] if insts else "")
    # "University of Leeds, , 2:1" → drop what follows a comma unless it's a capitalised place ("…, London")
    inst = _clean(re.split(r",\s*(?![A-Z][a-z])", inst)[0]) if inst else inst
    degree_part = next((p for p in parts if p != inst and _level(p)), "")
    if not degree_part and inst and _level(inst):      # "BSc Physics, University of X" in one chunk
        m = INSTITUTION_RE.search(inst)
        degree_part = _clean(inst[:m.start()]) if m else ""
        if degree_part:
            inst = _clean(inst[len(degree_part):])
            inst = re.sub(r"^(of|at|from)\s+", "", inst)
    lvl = _level(degree_part or raw)
    if not (inst and lvl):
        return None
    field_ = _clean(re.sub(LEVELS_RX, " ", degree_part, flags=re.I))
    field_ = re.sub(r"^(in|of)\s+", "", field_, flags=re.I)
    if re.search(r"\bexpected\b", raw, re.I):
        current = True
    if _is_present(end) or end.lower().startswith("expected"):
        current = True
        end = re.sub(r"(?i)expected\s*", "", end) if end.lower().startswith("expected") else ""
    sm, sy = _month_year(start) if start else ("", "")
    em, ey = _month_year(end) if end else ("", "")
    return Education(degree=degree_part, level=lvl, field=field_, institution=inst, start_year=sy,
                     start_month=sm, end_year=ey, end_month=em, current=current, raw=raw)


LEVELS_RX = r"\b(ph\.?\s?d|d\.?phil|m\.?sc|m\.?s\.?|m\.?a\.?|m\.?eng|m\.?res|m\.?phil|m\.?ed|ll\.?[mb]|m\.?b\.?a|" \
            r"b\.?sc|b\.?s\.?|b\.?a\.?|b\.?eng|b\.?tech|b\.?ed|master'?s?|bachelor'?s?|degree|of science|of arts|" \
            r"of engineering|\(?hons\)?|honours|with|first class|2:1|2:2|postgraduate|undergraduate)\b"


def parse_job_line(line: str) -> Job | None:
    """'Data Scientist · Counterhouse Consultants Ltd Apr 2021 – Aug 2022' → Job."""
    rng = RANGE_RE.search(line)
    if not rng:
        return None
    head = _clean(line[:rng.start()]) or _clean(line[rng.end():])
    parts = [_clean(p) for p in SEP_RE.split(head) if _clean(p)]
    if len(parts) < 2:
        return None
    a, b = parts[0], " ".join(parts[1:])
    # whichever side looks like an organisation is the company; default "Title · Company"
    if COMPANY_HINT_RE.search(a) and not COMPANY_HINT_RE.search(b):
        a, b = b, a
    end_raw = rng.group("end")
    current = _is_present(end_raw)
    return Job(title=a, company=b, start=_ym(rng.group("start")), end="" if current else _ym(end_raw),
               current=current, raw=line.strip())


def parse_cv(text: str) -> CVFacts:
    return _parse_cached(text or "")


@lru_cache(maxsize=8)
def _parse_cached(text: str) -> CVFacts:
    secs = _sections(text)
    facts = CVFacts(sections={k: "\n".join(v) for k, v in secs.items()})
    edu_lines = secs.get("education") or []
    used = set()
    for i, line in enumerate(edu_lines):
        if i in used:
            continue
        # an entry may span up to 3 lines (degree / institution / dates)
        for span in (1, 2, 3):
            chunk = " · ".join(edu_lines[i:i + span])
            e = parse_education_text(chunk)
            if e and (e.end_year or span == 3 or i + span >= len(edu_lines)):
                facts.education.append(e)
                used.update(range(i, i + span))
                break
    for line in secs.get("experience") or []:
        j = parse_job_line(line)
        if j:
            facts.jobs.append(j)
    return facts


# ------------------------------------------------------------------ from profile.yaml
def education_from_profile(items: Any) -> list[Education]:
    """profile.yaml education entries: dicts (institution/degree/field/start/end/graduation_year) or plain strings."""
    out = []
    if isinstance(items, (str, dict)):
        items = [items]
    for it in items or []:
        if isinstance(it, str):
            # one string may hold several degrees ("MSc X · Uni A (2025 – 2026). BSc Y · Uni B (2010 – 2014).")
            chunks = [c for c in re.split(r"(?<=[.;\n])\s+(?=[A-Z])|\n+", it) if c.strip()]
            merged: list[str] = []
            for c in chunks:      # re-join pieces that don't stand alone ("B.Sc. Physics" split at "B.")
                if merged and not (_level(c) and (INSTITUTION_RE.search(c) or RANGE_RE.search(c))):
                    merged[-1] += " " + c
                else:
                    merged.append(c)
            for c in merged:
                e = parse_education_text(c)
                if e:
                    out.append(e)
        elif isinstance(it, dict):
            degree = str(it.get("degree") or "")
            fld = str(it.get("field") or it.get("subject") or "")
            e = Education(degree=(degree + (" " + fld if fld and fld.lower() not in degree.lower() else "")).strip(),
                          level=_level(degree) or _level(str(it.get("level") or "")), field=fld,
                          institution=str(it.get("institution") or it.get("school") or it.get("university") or ""))
            for key, (mk, yk) in (("start", ("start_month", "start_year")), ("end", ("end_month", "end_year"))):
                v = it.get(key)
                if v not in (None, ""):
                    if _is_present(str(v)):
                        e.current = True
                    else:
                        mon, yr = _month_year(str(v))
                        setattr(e, mk, mon), setattr(e, yk, yr)
            gy = it.get("graduation_year") or it.get("graduation")
            if gy and not e.end_year:
                e.end_month, e.end_year = _month_year(str(gy))
            if not e.field and e.degree:
                e.field = _clean(re.sub(LEVELS_RX, " ", e.degree, flags=re.I))
            if e.institution:
                out.append(e)
    return out


def merge_education(primary: list[Education], extra: list[Education]) -> list[Education]:
    """Profile entries win; CV entries fill gaps (same institution+level) or are added."""
    out = list(primary)
    for e in extra:
        twin = next((p for p in out if _same(p.institution, e.institution) and (p.level == e.level or not p.level)),
                    None)
        if twin is None:
            out.append(e)
            continue
        for k in ("degree", "level", "field", "start_year", "start_month", "end_year", "end_month"):
            if not getattr(twin, k) and getattr(e, k):
                setattr(twin, k, getattr(e, k))
    return out


def _same(a: str, b: str) -> bool:
    w = lambda s: set(re.sub(r"[^a-z]+", " ", s.lower()).split()) - {"of", "the", "university", "college"}  # noqa
    return bool(w(a) & w(b)) or a.lower() == b.lower()


# ------------------------------------------------------------------ relevant CV text for a question
_STOP = set("a an the and or of to in on for with your you are is was be do did have has what which when where "
            "how please select enter provide this that any if from by at as it end start date year month".split())
_SYNONYMS = {
    "school": "university college education degree", "university": "education degree college",
    "degree": "education msc bsc master bachelor university", "discipline": "education degree subject",
    "graduation": "education degree", "gpa": "grade education", "grade": "education",
    "employer": "experience company", "company": "experience", "title": "experience role",
    "experience": "experience years", "skills": "skills", "language": "languages",
    "certification": "certifications", "project": "projects",
    "qualification": "education degree msc bsc master bachelor university",
    "qualifications": "education degree msc bsc master bachelor university",
    "education": "education degree university", "studied": "education degree university",
    "study": "education degree university", "major": "education degree",
}


def relevant_chunks(text: str, queries: list[str], budget: int = 1200) -> str:
    """The CV lines most related to the questions (keeping CV order), within a character budget.
    Small models answer far better from 10 relevant lines than from the first page of a long CV."""
    lines = [ln.strip() for ln in (text or "").splitlines() if ln.strip()]
    if not lines:
        return ""
    words: set[str] = set()
    for q in queries:
        for w in re.findall(r"[a-z]{3,}", q.lower()):
            if w not in _STOP:
                words.add(w)
                words.update(_SYNONYMS.get(w, "").split())
    section = ""
    scored = []
    for i, ln in enumerate(lines):
        m = HEADER_RE.match(ln)
        if m:
            section = m.group("h").lower()
            continue
        toks = set(re.findall(r"[a-z]{3,}", (ln + " " + section).lower()))
        score = len(toks & words)
        if score:
            scored.append((score, i))
    keep = set()
    used = 0
    for score, i in sorted(scored, key=lambda s: (-s[0], s[1])):
        if used + len(lines[i]) > budget:
            continue
        keep.add(i)
        used += len(lines[i]) + 1
    return "\n".join(lines[i] for i in sorted(keep))
